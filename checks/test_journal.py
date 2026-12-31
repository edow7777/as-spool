"""A successful SQLite read is not proof that the last observation survived."""
from copy import deepcopy
import json
from pathlib import Path
import stat
import sys
from types import SimpleNamespace
from unittest.mock import patch
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ehlib.board import Board
from ehlib.demo import sample
from ehlib.learning import candidates, learn
from ehlib.routing import guide
from ehlib.store import HISTORY_HEAD, INITIALIZED, Scope, check_sqlite_files, transaction


class InitializationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.file = self.state / "exchange.sqlite3"
        self.marker = self.state / ".exchange-created"
        self.b = Board(self.state)

    def refused(self):
        def snapshot():
            return {p.name: p.read_bytes() for p in self.state.iterdir()}
        before = snapshot()
        with self.assertRaises(ValueError):
            guide(self.state)
        with self.assertRaises(ValueError):
            self.b.publish(sample())
        self.assertEqual(snapshot(), before)

    def test_parallel_commit_rechecks_only_disappearing_journal(self):
        self.b.publish(sample())
        journal = self.file.with_name(self.file.name + "-journal")
        single = self.file.lstat()
        zero = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=0)
        original = Path.lstat
        for second in (FileNotFoundError, single):
            reads = []
            def inspect(path):
                if path != journal:
                    return original(path)
                reads.append(path)
                if len(reads) == 1:
                    return zero
                if second is FileNotFoundError:
                    raise FileNotFoundError
                return second
            with self.subTest(second=second), patch.object(Path, "lstat", inspect):
                with transaction(self.state) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 1)
                self.assertEqual(len(reads), 2)

    def test_ambiguous_or_shared_file_is_never_accepted(self):
        zero = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=0)
        shared = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2)
        directory = self.state.lstat()
        reparse = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=0,
                                  st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        original = Path.lstat
        for suffix, replies in (("", [zero]), ("-wal", [zero]), ("-shm", [zero]),
                                ("-journal", [zero, zero, zero]), ("-journal", [zero, shared]),
                                ("-journal", [zero, reparse]), ("-journal", [shared]),
                                ("-journal", [reparse]), ("-journal", [zero, directory]),
                                ("", [directory]), ("-wal", [directory]), ("-shm", [directory])):
            name = self.file.with_name(self.file.name + suffix)
            answers = iter(replies)
            def inspect(path):
                return next(answers) if path == name else original(path)
            with self.subTest(suffix=suffix, results=replies), patch.object(Path, "lstat", inspect):
                with self.assertRaises(ValueError):
                    check_sqlite_files(self.file)
                self.assertEqual(list(answers), [])

    def test_directory_in_place_of_sidecar_blocks_connect(self):
        self.b.publish(sample())
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = self.file.with_name(self.file.name + suffix)
            sidecar.mkdir()
            with self.subTest(suffix=suffix), patch("sqlite3.connect") as connect:
                with self.assertRaises(ValueError):
                    with transaction(self.state):
                        self.fail("unexpected connection")
                connect.assert_not_called()
            sidecar.rmdir()

    def test_failed_first_command_leaves_no_witness_or_event(self):
        with self.assertRaises(ValueError):
            self.b.publish(dict(sample(), rev=2))
        self.assertFalse(self.marker.exists())
        with transaction(self.state, write=False) as con:
            for table in ("events", "cases", "requests", "lessons"):
                self.assertFalse(con.execute("SELECT 1 FROM " + table).fetchall())
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.b.publish(sample())["duplicate"])
        self.assertEqual(self.marker.read_bytes(), INITIALIZED)

    def test_missing_or_truncated_database_keeps_witness(self):
        self.b.publish(sample())
        self.file.unlink()
        self.refused()
        # Also indistinguishable from an interrupted first commit.
        self.file.touch()
        self.refused()

    def test_invalid_witness_even_with_valid_schema(self):
        self.b.publish(sample())
        for payload in (b"", INITIALIZED[:5], INITIALIZED + b"extra"):
            with self.subTest(payload=payload):
                self.marker.write_bytes(payload)
                self.refused()

    def test_unknown_neighbors_block_initialization(self):
        (self.state / "keep").write_bytes(b"unrelated")
        self.refused()
        self.file.touch()
        self.refused()

    def test_unrelated_sidecars_survive_opening_empty_database(self):
        self.file.touch()
        for suffix in ("-journal", "-wal", "-shm"):
            with self.subTest(suffix=suffix):
                sidecar = self.state / (self.file.name + suffix)
                sidecar.write_bytes(b"keep")
                self.refused()
                sidecar.unlink()


class JournalTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"
        self.b = Board(self.state, scope=Scope("demo", "parent", "sample"))
        self.packet = sample()
        self.packet["facts"].append(dict(id="review", ref="review-log", kind="observed", note="再確認"))
        self.b.publish(self.packet)
        self.ticket = self.b.pull("sample", 1, "evolution", "planner")["ticket"]
        self.b.submit(dict(**self.ticket, basis=["saved"], timing="none", proposal="記録", unknowns="未確認"))

    def db(self):
        return transaction(self.state)

    def change(self, op):
        with self.db() as con:
            row, = con.execute("SELECT data FROM cases").fetchone()
            data = json.loads(row)
            op(data)
            con.execute("UPDATE cases SET data=?", (json.dumps(data),))

    def rejected(self):
        db = self.state / "exchange.sqlite3"
        before = db.read_bytes()
        with self.assertRaises(ValueError):
            self.b.status("sample", details=True)
        with self.assertRaises(ValueError):
            self.b.inbox("evolution", "planner")
        with self.assertRaises(ValueError):
            self.b.publish(self.packet)
        self.assertEqual(before, db.read_bytes())

    def test_truncate_one_complete_entry(self):
        self.change(lambda data: data["history"].pop())
        self.rejected()

    def test_missed_history_all(self):
        self.change(lambda data: data["history"].clear())
        self.rejected()

    def test_changed_content_without_length_change(self):
        self.change(lambda data: data["history"][-1].update(action="withdraw"))
        self.rejected()

    def test_missing_checkpoint(self):
        with self.db() as con:
            con.execute("DELETE FROM events WHERE source=?", (HISTORY_HEAD,))
        self.rejected()

    def test_legacy_journal_and_older_writer(self):
        self.change(lambda data: data.pop("history_checked"))
        with self.db() as con:
            con.execute("DELETE FROM events WHERE source=?", (HISTORY_HEAD,))
        db = self.state / "exchange.sqlite3"
        before = db.read_bytes()
        self.assertEqual(len(self.b.status("sample", details=True)["history"]), 3)
        self.assertEqual(before, db.read_bytes())
        self.b.pull("sample", 1, "audit", "desk")
        def append(data):
            extra = deepcopy(data["history"][-1])
            extra["seq"] += 1
            data["history"].append(extra)
        self.change(append)
        self.assertEqual(len(self.b.status("sample", details=True)["history"]), 5)
        self.b.pull("sample", 1, "quality", "checker")
        self.change(lambda data: data["history"].pop())
        self.rejected()

    def test_duplicate_id_is_scoped_and_mismatched_retry_fails(self):
        self.assertTrue(self.b.publish(self.packet)["duplicate"])
        with self.assertRaises(ValueError):
            self.b.publish(dict(self.packet, goal="別内容"))
        for parent, name in (("parent", "next"), ("other", "sample"), ("other", "next")):
            b = Board(self.state, scope=Scope("demo", parent, name))
            self.assertFalse(b.publish(dict(self.packet, case=name))["duplicate"])

    def record(self):
        data = dict(**self.ticket, atom=dict(signal="一覧", condition="更新", check="実物を開く",
                                              counterexample="保存のみ", timing="later"),
                    evidence=dict(ref="save-log", origin="department", effect="unknown", reason="未確認"))
        learn(self.b, data)
        learn(self.b, dict(data, evidence=dict(data["evidence"], effect="no-change",
                                               change_ref="review-log", reason="影響なし")))
        self.assertTrue(learn(self.b, data)["duplicate"])
        self.assertEqual(len(candidates(self.b, True)[0]["evidence"][0]["follow_up"]), 1)
        return data

    def test_lost_supplement(self):
        data = self.record()
        with self.db() as con:
            item = json.loads(con.execute("SELECT data FROM lessons").fetchone()[0])
            item["evidence"][0]["follow_up"].pop()
            con.execute("UPDATE lessons SET data=?", (json.dumps(item),))
        with self.assertRaises(ValueError):
            candidates(self.b, True)
        with self.assertRaises(ValueError):
            learn(self.b, data)

    def test_lost_candidate(self):
        data = self.record()
        with self.db() as con:
            con.execute("DELETE FROM lessons")
        with self.assertRaises(ValueError):
            candidates(self.b)
        with self.assertRaises(ValueError):
            learn(self.b, data)
