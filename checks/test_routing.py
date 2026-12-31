"""Exercise the local CLI, stale writers, and admitted work across switches."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ehlib.board import Board
from ehlib.demo import sample
from ehlib.contracts import digest, pack, stamp
from ehlib.routing import guide, switch, SOURCE, HEAD
from ehlib.store import Scope, location, transaction


def packet(case, departments):
    item = sample()
    item.update(case=case, event=case, audience=departments)
    item["facts"] = item["facts"][:2]
    return item


class RoutingTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.state = self.root / "新規状態"
        self.board = Board(self.state)

    def test_one_department_and_same_case(self):
        scope = Scope("demo", "parent", "one")
        self.board = Board(self.state, scope=scope)
        self.assertEqual(len(guide(self.state)["routes"]), 5)
        self.assertFalse(self.state.exists())
        self.board.publish(packet("one", ["quality", "audit"]))
        request = self.board.pull("one", 1, "quality", "observer")
        result = switch(self.state, "quality", "direct", 0)
        self.assertEqual(result["existing_assignments"], 1)
        self.assertEqual(guide(self.state, scope=scope)["routes"]["quality"]["mode"], "standard")
        self.assertEqual(guide(self.state, scope=Scope("other","parent","one"))["state"], "new")
        self.assertEqual(guide(self.state)["routes"]["quality"]["mode"], "direct")
        self.assertEqual(self.board.pull("one", 1, "quality", "observer"), request)
        with self.assertRaises(ValueError):
            self.board.close("one", 1, "complete", "missing")
        self.assertFalse(switch(self.state, "quality", "direct", 1)["changed"])
        first = self.board
        self.board = Board(self.state, scope=Scope("demo", "parent", "two"))
        with self.assertRaises(ValueError):
            self.board.publish(packet("two", ["audit", "quality"]))
        self.board.publish(packet("two", ["audit"]))
        self.assertEqual(self.board.pull("two", 1, "audit", "desk")["skill"], "eh-audit")
        with self.assertRaises(ValueError):
            self.board.pull("two", 1, "quality", "worker")
        revise = dict(packet("two", ["quality", "audit"]), rev=2, event="rev2")
        with self.assertRaises(ValueError):
            self.board.publish(revise)
        switch(self.state, "quality", "standard", 1)
        self.board.publish(revise)
        self.assertEqual(self.board.pull("two", 2, "quality", "worker")["skill"], "eh-quality")
        first.close("one", 1, "stopped", "confirmed")
        with self.assertRaises(ValueError):
            guide(self.state, scope=scope)

    def test_no_silent_change_or_reserved_events(self):
        with self.assertRaises(ValueError):
            switch(self.state, "quailty", "direct", 0)
        with self.assertRaises(ValueError):
            guide(self.state, ["quality", "quality"])
        for source in (SOURCE, HEAD):
            with self.assertRaises(ValueError):
                self.board.publish(dict(sample(), source=source))
        switch(self.state, "audit", "direct", 0)
        self.assertIn("独立点検", guide(self.state)["routes"]["audit"]["instructions"])
        with self.assertRaises(ValueError):
            switch(self.state, "quality", "direct", 0)
        with sqlite3.connect(self.state / "exchange.sqlite3") as db:
            db.execute("UPDATE events SET hash='invalid' WHERE source=?", (SOURCE,))
        db.close()
        with self.assertRaises(ValueError):
            guide(self.state)
        with self.assertRaises(ValueError):
            self.board.publish(sample())

    def journal(self):
        with closing(sqlite3.connect(location(self.state))) as db:
            return list(db.iterdump())

    def legacy_switch(self, seq, mode):
        # Old builds append a transition and know nothing about HEAD.
        with transaction(self.state, create=True) as db:
            last = db.execute("SELECT hash FROM events WHERE source=? ORDER BY rowid DESC LIMIT 1",
                              (SOURCE,)).fetchone()
            event = dict(seq=seq, at=stamp(), department="quality", mode=mode)
            db.execute("INSERT INTO events VALUES(?,?,?)",
                       (SOURCE, pack(event), digest([last[0] if last else "", event])))

    def test_checkpoint_preserves_legacy_appends_and_noops(self):
        self.legacy_switch(1, "direct")
        for generation in (1, 3):
            before = self.journal()
            self.assertEqual(guide(self.state)["generation"], generation)
            self.assertFalse(switch(self.state, "quality", "direct", generation)["changed"])
            self.assertEqual(before, self.journal())
            switch(self.state, "quality", "standard", generation)
            with transaction(self.state, write=False) as db:
                marker, = db.execute("SELECT hash FROM events WHERE source=? ORDER BY rowid DESC LIMIT 1",
                                     (SOURCE,)).fetchone()
                self.assertEqual([tuple(r) for r in db.execute("SELECT id, hash FROM events WHERE source=?",
                                                               (HEAD,))], [(str(generation+1), marker)])
            if generation == 1:
                self.legacy_switch(3, "direct")
        self.assertEqual(guide(self.state)["generation"], 4)

    def test_checkpoint_rejects_missing_tail_and_bad_marker_without_writes(self):
        for damage in ("tail", "all", "marker", "duplicate"):
            with self.subTest(damage=damage):
                state = self.root / damage
                switch(state, "audit", "direct", 0)
                switch(state, "quality", "direct", 1)
                with transaction(state) as db:
                    if damage == "tail":
                        db.execute("DELETE FROM events WHERE rowid=(SELECT max(rowid) FROM events WHERE source=?)",
                                   (SOURCE,))
                    elif damage == "all":
                        db.execute("DELETE FROM events WHERE source=?", (SOURCE,))
                    elif damage == "marker":
                        db.execute("UPDATE events SET hash='invalid' WHERE source=?", (HEAD,))
                    else:
                        db.execute("INSERT INTO events VALUES(?, '1', 'invalid')", (HEAD,))
                with closing(sqlite3.connect(location(state))) as db:
                    before = list(db.iterdump())
                    with self.assertRaisesRegex(ValueError, "基準点"):
                        guide(state)
                    with self.assertRaisesRegex(ValueError, "基準点"):
                        switch(state, "knowledge", "direct", 2)
                    with self.assertRaisesRegex(ValueError, "基準点"):
                        Board(state).publish(packet("new", ["knowledge"]))
                    self.assertEqual(before, list(db.iterdump()))

    def test_checkpoint_and_transition_roll_back_together(self):
        self.board.publish(packet("one", ["quality"]))
        switch(self.state, "audit", "direct", 0)
        before = self.journal()
        with patch("ehlib.board.live", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                switch(self.state, "quality", "direct", 1)
        self.assertEqual(before, self.journal())
        self.assertEqual(guide(self.state)["generation"], 1)

    def test_first_commit_window_and_later_truncation(self):
        created, resume = Event(), Event()
        fsync = os.fsync
        def pause(handle):
            fsync(handle)
            created.set()
            self.assertTrue(resume.wait(10))
        with ThreadPoolExecutor(2) as pool, patch("os.fsync", pause):
            first = pool.submit(self.board.publish, sample())
            try:
                self.assertTrue(created.wait(10))
                file = location(self.state)
                second = pool.submit(self.board.publish, sample())
            finally:
                resume.set()
            self.assertFalse(first.result()["duplicate"])
            self.assertTrue(second.result()["duplicate"])
        # A genuinely lost/truncated DB still must not be initialized afresh.
        file.write_bytes(b"")
        with self.assertRaises(ValueError):
            self.board.publish(sample())
        self.assertEqual(file.stat().st_size, 0)

    def test_actual_launcher_concurrent_processes(self):
        source, home = ROOT, self.root
        (home / "state").mkdir()
        def run(*args, body=None, check=True, parent="fixture-parent"):
            p = subprocess.run([sys.executable, "-B", "-X", "utf8", ROOT / "eh.py", "--state", home / "state", *args],
                               env=dict(os.environ, CODEX_THREAD_ID=parent),
                               cwd=self.root, input=json.dumps(body), encoding="utf8",
                               timeout=45, capture_output=True)
            if not check:
                return p.returncode
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        initial = run("guide")
        self.assertEqual(initial["generation"], 0)
        self.assertEqual(list((home / "state").iterdir()), [])
        run("switch", "knowledge", "direct", "--expect", "0")
        moves = [("quality", "direct"), ("knowledge", "standard")]
        def send(move):
            return run("switch", *move, "--expect", "1", check=False)
        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(send, moves))
        self.assertEqual(sorted(result), [0, 2])
        current = run("guide")
        self.assertEqual(current["generation"], 2)
        for (name, mode), status in zip(moves, result):
            self.assertEqual(current["routes"][name]["mode"] == mode, status == 0)
        run("switch", *moves[result.index(2)], "--expect", "2")
        current = run("guide")
        self.assertEqual(current["generation"], 3)
        for name, route in current["routes"].items():
            prefix = ["--scope", "demo", name]
            doc = dict(packet(name, [name]), space=run(*prefix, "guide")["space"])
            if name == "quality":
                self.assertEqual(route["mode"], "direct")
                self.assertNotEqual(run(*prefix, "publish", "-", body=doc, check=False), 0)
                continue
            self.assertEqual(route["mode"], "standard")
            self.assertEqual(Path(route["instructions"]).read_bytes(),
                             (source / "departments" / name / "AGENTS.md").read_bytes())
            run(*prefix, "publish", "-", body=doc)
            self.assertEqual(run(*prefix, "pull", name, "1", name, "worker")["skill"], "eh-" + name)
        self.assertEqual(run("sample", "-", body=dict(seed="pilot", cases=[]))["selected"], [])
        # Identical local IDs and revisions, including a sibling in the same
        # parent. Every operation below is a fresh process via eh.py.
        identities = [("blue", "parent-a", "same"), ("blue", "parent-b", "same"),
                      ("red", "parent-a", "same"), ("blue", "parent-a", "sibling")]
        def scoped(i, *args, **kwargs):
            project, parent, case = identities[i]
            return run("--scope", project, case, *args, parent=parent, **kwargs)
        def open_case(i):
            project, _, case = identities[i]
            data = dict(packet(case, ["audit"]), project=project, event="first")
            data["facts"][0]["note"] = "distinct-" + str(i)
            data["space"] = scoped(i, "guide")["space"]
            receipt = scoped(i, "publish", "-", body=data)
            result = scoped(i, "pull", case, "1", "audit", "same-agent")
            self.assertEqual(result["view"]["facts"][0]["note"], "distinct-" + str(i))
            return receipt["space"], result["ticket"]
        with ThreadPoolExecutor(4) as pool:
            opened = list(pool.map(open_case, range(4)))
        self.assertEqual(len({(space, t["case"]) for space, t in opened}), 4)
        self.assertEqual(len({t["request"] for space, t in opened}), 4)
        self.assertNotEqual(run("report", "same", check=False), 0)
        self.assertNotEqual(scoped(0, "--parent", "parent-b", "guide", check=False), 0)
        self.assertNotEqual(scoped(0, "close", "sibling", "1", "stopped", "test", check=False), 0)
        space, ticket = opened[0]
        for doc in [dict(packet("same", ["audit"]), project="blue"),
                    dict(packet("same", ["audit"]), project="blue", space=space)]:
            self.assertNotEqual(scoped(1, "publish", "-", body=doc, check=False), 0)
        update = dict(case="same", rev=1, source="parent", event="late", observed=sample()["observed"],
                      space=space, facts=[dict(id="f2", note="only one", ref="r", kind="reported")])
        scoped(0, "draft", "-", body=dict(ticket, prior="unseen", idea="draft-1"))
        response = dict(ticket, timing="now", basis=["saved"], proposal="new", unknowns="pending",
                        desk=dict(ordinal=1, ref="example-1"))
        for i in (1, 2, 3):
            self.assertNotEqual(scoped(i, "observe", "-", body=update, check=False), 0)
            self.assertNotEqual(scoped(i, "submit", "-", body=response, check=False), 0)
            status = scoped(i, "report", identities[i][2])
            self.assertEqual(status["unresolved"], [opened[i][1]["request"]])
            self.assertEqual(status["jobs"][0]["state"], "pulled")
            self.assertEqual(status["desk_count"], 0)
        for _ in range(2):
            self.assertEqual(scoped(0, "submit", "-", body=response)["state"], "offered")
        status = scoped(0, "report", "same")
        self.assertEqual(status["unresolved"], [ticket["request"]])
        self.assertEqual(status["desk_count"], 1)
        self.assertEqual(sum(e["action"] == "submit" for e in status["history"]), 1)
        self.assertFalse(scoped(0, "observe", "-", body=update)["duplicate"])
        self.assertNotEqual(scoped(0, "submit", "-", body=response, check=False), 0)

        # Two unrelated cases in different projects share an output path.
        target = self.root / "common Output" / "shared.txt"
        def acquire(i, *targets, check=True):
            return scoped(i, "claim", "1", *targets, "--space", opened[i][0], check=check)
        def compete(i):
            return acquire(i, str(target), check=False)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(compete, (0, 2)))
        self.assertEqual(sorted(results), [0, 2])
        win, lose = 2 * results.index(0), 2 * results.index(2)
        lock = acquire(win, str(target))
        self.assertEqual((lock["held"], lock["added"]), (1, 0))
        self.assertNotEqual(acquire(lose, "name:drive", str(target.parent), check=False), 0)
        self.assertEqual(scoped(lose, "status", "same")["held"], 0)
        other = acquire(lose, str(target.with_name("independent")))
        self.assertEqual(other["held"], 1)
        self.assertNotEqual(other["claim_id"], lock["claim_id"])
        self.assertNotEqual(scoped(lose, "release", "1", lock["claim_id"], check=False), 0)
        for i in (win, lose):
            self.assertEqual(scoped(i, "status", "same")["held"], 1)
        self.assertEqual(scoped(win, "release", "1", str(lock["claim_id"]))["released"], 1)
        self.assertEqual(compete(lose), 0)
        self.assertEqual(acquire(win, "name:DRIVE")["added"], 1)
        self.assertNotEqual(scoped(win, "release", "1", str(lock["claim_id"]), check=False), 0)
        self.assertNotEqual(acquire(lose, "name:drive", check=False), 0)
        self.assertNotEqual(scoped(win, "close", "same", "1", "stopped", "stale", "--space", opened[win][0], check=False), 0)
        seq = scoped(win, "status", "same")["claim_id"]
        scoped(win, "release", "1", str(seq))
        self.assertNotEqual(scoped(win, "close", "same", "1", "stopped", "wrong",
                                   "--space", opened[lose][0], check=False), 0)
        scoped(win, "close", "same", "1", "stopped", "done", "--space", opened[win][0])
        self.assertEqual(acquire(lose, "name:drive")["added"], 1)
        self.assertFalse(target.parent.exists())
        self.assertNotIn(b"common Output", (home / "state/exchange.sqlite3").read_bytes())
        # An empty new installation and a lost journal are different states.
        file = home / "state" / "exchange.sqlite3"
        saved = home / "saved-for-test"
        file.rename(saved)
        for args in [("guide",), ("switch", "quality", "standard", "--expect", "0"),
                     ("--scope", "demo", "sample", "publish", "-")]:
            self.assertNotEqual(run(*args, body=dict(sample(), space=Scope("demo", "fixture-parent", "sample").space), check=False), 0)
            self.assertFalse(file.exists())
        saved.rename(file)
        self.assertEqual(run("guide"), current)


if __name__ == "__main__":
    unittest.main()
