"""Exercise concurrent CLI processes against isolated, disposable journals."""
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Barrier
import unittest


ROOT = Path(__file__).resolve().parents[1]
PYTHON = [sys.executable, "-B", "-X", "utf8"]
CASE = "parallel-01"
# In the designated subprocess only, exit after real SQL writes but before COMMIT.
# The executable, command parser and SQLite transaction remain the same.
INTERRUPT = ["-c", """
import os, runpy, sys
sys.path.insert(0, sys.argv.pop(1))
import ehlib.board as board
original = board.save
def crash(*args, **kwargs):
    original(*args, **kwargs)
    os._exit(73)
board.save = crash
runpy.run_path(sys.path[0] + '/eh.py', run_name='__main__')
""", ROOT]


def interrupt_first(stage):
    # Keep the real CLI, SQLite locks, filesystem writes and commits. Only
    # the child exits, without close/rollback or Python cleanup handlers.
    return ["-c", """
import os, runpy, sqlite3, sys
sys.path.insert(0, sys.argv.pop(1))
stage = sys.argv.pop(1)
import ehlib.store as store
temporary = store.NamedTemporaryFile
connect, sync, rename = sqlite3.connect, os.fsync, os.rename
def stop(point):
    if point == stage:
        os._exit(77)
class Connection(sqlite3.Connection):
    commits = 0
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        stop("empty")
    def commit(self):
        self.commits += 1
        if self.commits == 1:
            stop("schema-writing")
        super().commit()
        stop("schema" if self.commits == 1 else "published")
def fsync(fd):
    sync(fd)
    stop("fsync")
def move(src, dst):
    rename(src, dst)
    stop("marker")
def partial(*args, **kwargs):
    f = temporary(*args, **kwargs)
    f.write(store.INITIALIZED[:4])
    f.flush()
    stop("partial")
if stage == "partial":
    store.NamedTemporaryFile = partial
sqlite3.connect = lambda *a, **kw: connect(*a, factory=Connection, **kw)
os.fsync, os.rename = fsync, move
runpy.run_path(sys.path[0] + '/eh.py', run_name='__main__')
""", ROOT, stage]


def event(number):
    return dict(case=CASE, rev=1, source="parent", event=f"event-{number}",
                observed="2020-01-01T00:00:00Z",
                facts=[dict(id=f"fact-{number}", kind="observed",
                            note=f"観測値 {number}", ref=f"sample-{number}")])


INITIAL = dict(event(0), project="synthetic", target="試作", goal="欠落の検出",
               keep="原本を保持", next="合成例の照合", request_ref="criterion",
               audience=["explore", "audit", "knowledge"])


def reply(ticket, **changes):
    return {**ticket, "timing": "now", "basis": ["fact-0"], "proposal": ticket["worker"],
            "unknowns": "本番は未確認", **changes}


class ParallelCommands(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="eh-parallel-")
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.state = self.work / "並列 試験"

    def invoke(self, *args, gate=None, python=None):
        data = None
        if isinstance(args[-1], dict):
            data = json.dumps(args[-1], ensure_ascii=False)
            args = (*args[:-1], "-")
        if gate:
            gate.wait(timeout=30)
        return subprocess.run([*PYTHON, *(python or [ROOT / "eh.py"]), "--state", self.state, *args],
                              input=data, text=True, encoding="utf-8", cwd=self.work,
                              capture_output=True, timeout=40)

    def decode(self, result):
        self.assertEqual(result.returncode, 0, (result.args, result.stderr))
        return json.loads(result.stdout)

    def one(self, *args):
        return self.decode(self.invoke(*args))

    def together(self, *calls, interrupt=None):
        start = Barrier(len(calls))
        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            tasks = [pool.submit(self.invoke, *call, gate=start,
                                 python=INTERRUPT if i == interrupt else None)
                     for i, call in enumerate(calls)]
            return [task.result() for task in tasks]

    def batch(self, *calls):
        return [self.decode(p) for p in self.together(*calls)]

    def report(self):
        report = self.one("report", CASE)
        history = report["history"]
        self.assertEqual([row["seq"] for row in history], list(range(1, len(history) + 1)))
        return report, Counter(row["action"] for row in history)

    def test_first_process_exit_and_retry(self):
        for stage in ("empty", "schema-writing", "schema", "partial", "fsync", "marker", "published"):
            with self.subTest(stage=stage):
                self.state = self.work / stage
                result = self.invoke("publish", INITIAL, python=interrupt_first(stage))
                self.assertEqual(result.returncode, 77, result.stderr)
                marker = self.state / ".exchange-created"
                self.assertEqual(marker.exists(), stage in ("marker", "published"))
                if stage not in ("empty", "schema-writing"):
                    self.assertEqual(self.one("guide")["generation"], 0)
                if stage == "partial":
                    pending, = self.state.glob(".exchange-pending-*")
                    self.assertEqual(pending.stat().st_size, 4)
                if stage != "published":
                    self.assertEqual(self.invoke("report", CASE).returncode, 2)
                if stage == "fsync":
                    pending, = self.state.glob(".exchange-pending-*")
                    self.assertTrue(pending.read_bytes())
                    sent = self.batch(*[("publish", INITIAL)] * 4)
                    self.assertEqual(Counter(row["duplicate"] for row in sent), {False: 1, True: 3})
                else:
                    self.assertEqual(self.one("publish", INITIAL)["duplicate"], stage == "published")
                self.assertTrue(self.one("publish", INITIAL)["duplicate"])
                self.assertTrue(marker.is_file())
                self.assertEqual(self.report()[1], {"publish": 1})

    def test_first_publish_retries_and_same_pull(self):
        sent = self.batch(*[("publish", INITIAL)] * 8)
        self.assertEqual(Counter(item["duplicate"] for item in sent), {False: 1, True: 7})
        pulled = self.batch(*[("pull", CASE, "1", "explore", "reader")] * 6)
        self.assertTrue(all(row == pulled[0] for row in pulled))
        report, actions = self.report()
        self.assertEqual(actions, {"publish": 1, "pull": 1})
        self.assertEqual([job["request"] for job in report["jobs"]],
                         [pulled[0]["ticket"]["request"]])

    def test_observations_are_not_lost_and_conflicts_have_one_winner(self):
        self.one("publish", INITIAL)
        rows = self.batch(*[("observe", event(i)) for i in range(1, 9)])
        self.assertFalse(any(row["duplicate"] for row in rows))
        left = event(9)
        right = dict(event(10), event=left["event"])
        results = self.together(("observe", left), ("observe", right))
        self.assertCountEqual([p.returncode for p in results], [0, 2])
        winner = next(message for p, message in zip(results, (left, right)) if p.returncode == 0)
        self.assertTrue(self.one("observe", winner)["duplicate"])
        report, actions = self.report()
        self.assertEqual(actions, {"publish": 1, "observe": 9})
        facts = self.one("pull", CASE, "1", "audit", "observer")["view"]["facts"]
        self.assertCountEqual([row["id"] for row in facts],
                              [f"fact-{i}" for i in range(9)] + [winner["facts"][0]["id"]])

    def test_workers_and_failed_reply(self):
        self.one("publish", INITIAL)
        pulls = self.batch(*[("pull", CASE, "1", dept, worker) for dept, worker in
                             [("audit", "review"), ("explore", "a"), ("explore", "b"),
                              ("knowledge", "paused")]])
        tickets = [p["ticket"] for p in pulls]
        self.assertEqual(len({t["request"] for t in tickets}), 4)
        drafts = [dict(t, prior="unseen", idea="plan-" + t["worker"]) for t in tickets]
        self.batch(*[("draft", draft) for draft in drafts])
        results = self.together(*[("submit", reply(t)) for t in tickets],
                                ("submit", reply(tickets[3], basis=["missing"])), interrupt=3)
        self.assertEqual([self.decode(p)["state"] for p in results[:3]], ["offered"] * 3)
        self.assertEqual(results[3].returncode, 73, results[3].stderr)
        self.assertEqual(results[4].returncode, 2)
        report, actions = self.report()
        self.assertEqual(actions, {"publish": 1, "pull": 4, "draft": 4, "submit": 3})
        jobs = {j["worker"]: j for j in report["jobs"]}
        for t in tickets[:3]:
            self.assertEqual(jobs[t["worker"]]["reply"], reply(t))
        self.assertEqual(jobs["paused"]["state"], "drafted")
        self.assertNotIn("reply", jobs["paused"])
        self.assertEqual(self.one("submit", reply(tickets[3]))["state"], "offered")
        self.assertEqual(self.report()[1]["submit"], 4)

    def test_interruption_before_commit_rolls_back_event_and_case(self):
        self.one("publish", INITIAL)
        result = self.invoke("observe", event(1), python=INTERRUPT)
        self.assertEqual(result.returncode, 73, result.stderr)
        self.assertEqual(self.report()[1], {"publish": 1})
        self.assertFalse(self.one("observe", event(1))["duplicate"])
        self.assertEqual(self.report()[1], {"publish": 1, "observe": 1})
        with sqlite3.connect((self.state / "exchange.sqlite3").as_uri() + "?mode=ro",
                             uri=True) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE source<>'@case-history.1'").fetchone(), (2,))
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE source='@case-history.1'").fetchone(), (1,))
        db.close()


if __name__ == "__main__":
    unittest.main()
