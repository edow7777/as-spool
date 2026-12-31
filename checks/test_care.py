"""Inspection is a local report, never a review, import or scheduler mutation."""
from pathlib import Path
import sys
import unittest

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE), str(BASE / "checks")]
import test_notebook
from ehlib import care
from ehlib.notebook import NotebookError


class CareTests(unittest.TestCase):
    def setUp(self):
        self.case = test_notebook.NotebookTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.root = self.case.root

    def api(self, action, **kw):
        return care.handle(self.root, None, dict(action="care_" + action, **kw))

    def test_pause_reopen_and_resume_only_selected_setting(self):
        before = self.case.snapshot()
        first = self.api("status")
        new = self.api("set", setting="automatic", enabled=False, revision=first["revision"])
        self.assertFalse(care.status(self.root)["automatic"])
        self.assertTrue(first["automatic"])
        with self.assertRaises(NotebookError):
            self.api("set", setting="automatic", enabled=True, revision=first["revision"])
        for key, value in (("automatic", 1), ("other", False)):
            with self.assertRaises(NotebookError):
                self.api("set", setting=key, enabled=value, revision=new["revision"])
        self.api("set", setting="automatic", enabled=True, revision=new["revision"])
        self.assertTrue(care.options(self.root)[0]["automatic"])
        self.assertEqual(before, self.case.snapshot())

    def test_selective_scan_does_not_move_review_dates(self):
        before = self.case.snapshot()
        result = self.api("scan", project="alpha")["latest"]
        self.assertEqual((result["checked"], result["total"]), (2, 3))
        self.assertTrue(all(x["project"] == "alpha" for x in result["issues"]))
        self.assertFalse(self.api("status")["latest"]["outdated"])
        full = self.api("scan", project=None)["latest"]
        self.assertEqual(full["checked"], 3)
        self.assertEqual(before, self.case.snapshot())
        self.assertFalse(self.case.call()["history"])
        self.case.commit(entries=[self.case.entry()])
        self.assertTrue(self.api("status")["latest"]["outdated"])

    def test_duplicate_and_unresolved(self):
        self.case.commit(add=dict(title="合成の追加", scope="例", claim="例", resolution="旧召集語"))
        rows = self.api("scan", project="alpha")["latest"]["issues"]
        example = next(x for x in rows if x["title"] == "合成の追加")
        self.assertIn("同じ対処", example["reason"])
        self.assertIn("未解決", example["reason"])

    def test_bad_settings_and_bad_scan_do_not_replace_last_success(self):
        self.api("scan", project="alpha")
        latest = (self.root / care.LATEST).read_bytes()
        with self.assertRaises(NotebookError):
            self.api("scan", project="unknown")
        self.assertEqual((self.root / care.LATEST).read_bytes(), latest)
        self.case.write(self.root / care.SETTINGS, {"automatic": "false"})
        with self.assertRaises(NotebookError):
            self.api("status")


if __name__ == "__main__":
    unittest.main()
