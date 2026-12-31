"""Only use isolated notebook fixtures. No installed inbox or client configuration."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from threading import Event

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE), str(BASE / "checks")]
import test_notebook
from ehlib import care, inbox
from ehlib.inbox import handle, NotebookError


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.c = test_notebook.NotebookTests()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)
        self.root = self.c.root
        self.hit = self.lookup("旧召集語")["hits"][0]
        self.args = dict(project="alpha", id="one", revision=self.hit["revision"], resolution="甲新語",
                         request_id="trial-001", reason="合成の変更", evidence="合成の報告")

    def call(self, action="status", project="alpha", **values):
        return handle(self.root, None, dict(action=action, project=project, **values))

    def lookup(self, query):
        return inbox.tool(self.root, "ewah_lookup", dict(project="alpha", query=query))

    def send(self, **extra):
        return inbox.tool(self.root, "ewah_propose", {**self.args, **extra})

    def pending(self):
        return handle(self.root, None, dict(action="inbox"))["proposals"]

    def preview(self, number):
        return self.call("proposal_preview", proposal=number)["token"]

    def test_only_explicit_marked_root(self):
        self.assertEqual(inbox.folder(self.root), self.root / "index/.ewah-console/inbox")
        with self.assertRaises(NotebookError):
            inbox.folder(Path("catalog"))
        with self.assertRaises(NotebookError):
            inbox.folder(self.root / ".." / self.root.name)
        self.c.write(self.c.inventory, {"projects": [{"project_key": "alpha"}]})
        with self.assertRaises(NotebookError):
            self.send()
        with self.assertRaises(NotebookError):
            self.pending()
        with self.assertRaises(NotebookError):
            self.call()
        self.assertFalse((self.root / "index/.ewah-console").exists())

    def test_disappearing_rollback_journal_does_not_block_inbox(self):
        from types import SimpleNamespace
        import stat
        path = inbox.folder(self.root) / "proposals.sqlite3-journal"
        original = Path.lstat
        checks = []
        def inspect(item):
            if item == path:
                checks.append(item)
                if len(checks) == 1:
                    return SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=0)
            return original(item)
        with patch.object(Path, "lstat", inspect):
            sent = self.send()
        self.assertGreaterEqual(len(checks), 2)
        self.assertEqual([item["proposal"] for item in self.pending()], [sent["proposal"]])

    def test_recheck_blocks_replacements_before_opening_inbox(self):
        import stat
        from types import SimpleNamespace
        path = inbox.folder(self.root) / "proposals.sqlite3-journal"
        original = Path.lstat
        zero = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=0)
        linked = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2)
        junction = SimpleNamespace(st_mode=stat.S_IFDIR, st_nlink=1,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        for replacement in (self.root.lstat(), linked, junction):
            results = iter([zero, replacement])
            def inspect(item):
                return next(results) if item == path else original(item)
            with self.subTest(kind=replacement), patch.object(Path, "lstat", inspect), \
                    patch("sqlite3.connect") as connect:
                with self.assertRaises(ValueError):
                    self.send()
                connect.assert_not_called()
                self.assertEqual(list(results), [])
        self.assertEqual(self.pending(), [])

    def test_reject_linked_database_and_sidecars(self):
        folder = inbox.folder(self.root)
        folder.mkdir(parents=True)
        outside = self.root.parent / "outside"
        outside.write_bytes(b"untouched")
        for suffix in ("", "-wal", "-journal", "-shm"):
            linked = folder / ("proposals.sqlite3" + suffix)
            linked.hardlink_to(outside)
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                self.send()
            self.assertEqual(outside.read_bytes(), b"untouched")
            linked.unlink()

    def test_approval_and_restore(self):
        self.assertEqual(len(inbox.tool(self.root, "ewah_projects", {})["projects"]), 3)
        self.assertFalse(self.lookup("共有語")["hits"])
        before = self.c.snapshot()
        self.assertEqual(self.pending(), [])
        first = self.send()
        self.assertEqual(first["state"], "pending")
        a = first["proposal"]
        self.assertEqual(self.send(), dict(duplicate=True, proposal=a, state="pending"))
        item, = self.pending()
        self.assertEqual((item["before"], item["after"], item["evidence"]), ("旧召集語", "甲新語", "合成の報告"))
        token = self.preview(a)
        other = self.send(request_id="trial-002", resolution="乙新語")
        self.assertEqual(self.c.snapshot(), before)
        result = self.call("apply", token=token)
        hist, = result["history"]
        self.assertEqual((hist["proposal"], hist["evidence"], hist["checked"], hist["total"]),
                         (a, "合成の報告", 1, 2))
        self.assertEqual(self.c.hits("甲新語"), ["one"])
        self.assertEqual(self.c.hits("乙新語"), [])
        self.assertTrue(self.c.cli("check-index.py")["ok"])
        self.assertIn("合成の報告", self.c.md.read_text(encoding="utf8"))
        stale, = self.pending()
        self.assertEqual(stale["proposal"], other["proposal"])
        self.assertTrue(stale["stale"])
        with self.assertRaises(NotebookError):
            self.preview(other["proposal"])
        self.c.commit(undo=True)
        self.assertEqual(self.c.hits("旧召集語"), ["one"])
        self.assertEqual(self.c.md.read_bytes(), before[self.c.md])
        receipt = self.send()
        self.assertEqual(receipt["state"], "applied")
        self.assertFalse(receipt["current_resolution_matches"])
        with self.assertRaises(NotebookError):
            self.call("apply", token=token)
        self.assertEqual(self.c.hits("旧召集語"), ["one"])
        self.assertEqual(len(self.pending()), 1)
        for path, data in before.items():
            if path != self.c.index:
                self.assertEqual(data, path.read_bytes())

    def test_dismissal_invalidates_preview(self):
        before = self.c.snapshot()
        number = self.send()["proposal"]
        token = self.preview(number)
        with self.assertRaises(NotebookError):
            self.call("proposal_dismiss", project="beta", proposal=number)
        self.call("proposal_dismiss", proposal=number)
        self.assertEqual(self.send()["state"], "dismissed")
        self.assertEqual(self.pending(), [])
        with self.assertRaises(NotebookError):
            self.call("apply", token=token)
        self.assertEqual(before, self.c.snapshot())

    def test_original_and_evidence_conflicts(self):
        number = self.send()["proposal"]
        with self.assertRaises(NotebookError):
            self.send(evidence="再送で根拠を変更")
        token = self.preview(number)
        with self.c.md.open("a", encoding="utf8") as f:
            f.write("手動追記\n")
        self.assertTrue(self.pending()[0]["stale"])
        before = self.c.snapshot()
        with self.assertRaises(NotebookError):
            self.call("apply", token=token)
        with self.assertRaises(NotebookError):
            self.send(request_id="trial-003")
        self.assertEqual(before, self.c.snapshot())

    def test_no_cross_project_or_extended_permission(self):
        before = self.c.snapshot()
        for extra in (dict(project="beta"), dict(id="three"), dict(path="other"),
                      dict(resolution="旧召集語"), dict(reason=""), dict(evidence="<img>")):
            with self.subTest(extra=extra), self.assertRaises(NotebookError):
                self.send(**extra)
        with self.assertRaises(NotebookError):
            inbox.tool(self.root, "apply", self.args)
        self.assertEqual(self.pending(), [])
        self.assertEqual(before, self.c.snapshot())

    def set_receiving(self, enabled):
        return care.handle(self.root, None, dict(action="care_set", setting="automatic", enabled=enabled,
                                                 revision=care.status(self.root)["revision"]))

    def test_pause_preserves_receipt_and_does_not_consume_new_request(self):
        before = self.c.snapshot()
        self.set_receiving(False)
        skipped = dict(state="skipped", reason="disabled")
        self.assertEqual(self.send(), skipped)
        self.assertFalse(inbox.folder(self.root).exists())
        self.set_receiving(True)
        receipt = self.send()
        self.set_receiving(False)
        self.assertEqual(self.send(), dict(receipt, duplicate=True))
        self.assertEqual(self.send(request_id="trial-002"), skipped)
        self.assertEqual([x["proposal"] for x in self.pending()], [receipt["proposal"]])
        self.set_receiving(True)
        self.assertFalse(self.send(request_id="trial-002")["duplicate"])
        self.assertEqual(len(self.pending()), 2)
        self.assertEqual(self.c.snapshot(), before)

    def test_submission_waits_for_paused_setting_to_commit(self):
        writing, resume, submitting = Event(), Event(), Event()
        original, write_lock = care.atomic, inbox.writer

        def hold_write(*args, **kwargs):
            writing.set()
            self.assertTrue(resume.wait(5))
            return original(*args, **kwargs)

        def observe_lock(*args, **kwargs):
            submitting.set()
            return write_lock(*args, **kwargs)

        with patch.object(care, "atomic", hold_write), patch.object(inbox, "writer", observe_lock):
            with ThreadPoolExecutor(2) as pool:
                pause = pool.submit(self.set_receiving, False)
                try:
                    self.assertTrue(writing.wait(5))
                    send = pool.submit(self.send)
                    self.assertTrue(submitting.wait(5))
                finally:
                    resume.set()
                self.assertFalse(pause.result()["automatic"])
                self.assertEqual(send.result(), dict(state="skipped", reason="disabled"))
        self.assertFalse(self.pending())

    def test_parallel_retry(self):
        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(lambda _: self.send(), range(3)))
        self.assertEqual(len({x["proposal"] for x in results}), 1)
        self.assertEqual(len(self.pending()), 1)
        self.assertEqual(sum(x["duplicate"] for x in results), 2)

    def test_crash_between_index_and_receipt(self):
        number = self.send()["proposal"]
        token = self.preview(number)
        with patch.object(inbox, "finish", side_effect=OSError("interrupted after commit")):
            with self.assertRaises(NotebookError):
                self.call("apply", token=token)
        self.assertEqual(self.send()["state"], "applied")
        self.assertFalse(self.pending())
        with self.assertRaises(NotebookError):
            self.preview(number)
        self.assertEqual(len(self.call()["history"]), 1)
        self.assertEqual(self.c.hits("甲新語"), ["one"])

    def test_failed_write_allows_retry(self):
        number = self.send()["proposal"]
        token = self.preview(number)
        before = self.c.snapshot()
        with patch("ehlib.notebook.commit", side_effect=OSError("disk full")):
            with self.assertRaises(NotebookError):
                self.call("apply", token=token)
        self.assertEqual(self.c.snapshot(), before)
        self.assertFalse(self.pending()[0]["stale"])
        self.call("apply", token=self.preview(number))
        self.assertEqual(self.pending(), [])


if __name__ == "__main__":
    unittest.main()
