"""Exercise the completion route against a disposable notebook and mailbox."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE), str(BASE / "checks")]
import test_notebook
from ehlib import inbox, care
from ehlib.notebook import NotebookError


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.case = test_notebook.NotebookTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.root = self.case.root
        self.args = dict(project="alpha", title="構成を確認", claim="順番は一定",
                         scope="合成例", resolution="新しい照合語", reason="再発防止", evidence="合成の再試験で確認")

    def send(self, **args):
        return inbox.tool(self.root, "ewah_capture", {**self.args, **args})

    def handle(self, action, **args):
        return inbox.handle(self.root, None, dict(action=action, **args))

    def test_new_entry_with_undo(self):
        before = self.case.snapshot()
        number = self.send()["proposal"]
        self.assertEqual(self.send()["proposal"], number)
        item, = self.handle("inbox")["proposals"]
        self.assertEqual((item["source"], item["kind"], item["claim"]), ("completion", "add", "順番は一定"))
        preview = self.handle("proposal_preview", project="alpha", proposal=number)
        self.assertEqual(self.case.snapshot(), before)
        result = self.handle("apply", project="alpha", token=preview["token"])
        event = result["history"][0]
        self.assertEqual((event["kind"], event["proposal"]), ("add", number))
        self.assertEqual(result["items"][-1]["status"], "unresolved")
        self.assertTrue(self.case.cli("check-index.py")["ok"])
        self.assertEqual(len(self.case.hits("新しい照合語")), 1)
        self.assertEqual(self.send()["reason"], "known")
        self.case.commit(undo=True)
        self.assertFalse(self.case.hits("新しい照合語"))
        self.assertEqual(self.send()["reason"], "processed")
        self.assertEqual(self.handle("inbox")["count"], 0)

    def test_change_only_the_target(self):
        found = inbox.tool(self.root, "ewah_lookup", dict(project="alpha", query="旧召集語"))["hits"][0]
        args = {k: self.args[k] for k in ("project", "resolution", "reason", "evidence")}
        args.update(id=found["id"], revision=found["revision"])
        number = inbox.tool(self.root, "ewah_capture", args)["proposal"]
        token = self.handle("proposal_preview", project="alpha", proposal=number)["token"]
        self.handle("apply", project="alpha", token=token)
        self.assertEqual(self.case.hits("新しい照合語"), ["one"])
        self.assertEqual(self.case.hits("共有語"), ["three"])
        self.case.commit(undo=True)
        self.assertEqual(self.case.hits("旧召集語"), ["one"])

    def test_known_sensitive_weak_and_conflicting(self):
        before = self.case.snapshot()
        self.assertEqual(self.send(title="担当の確認。")["reason"], "known")
        self.assertEqual(self.send(resolution="旧召集語")["reason"], "known")
        self.assertEqual(self.send(evidence="未確認")["reason"], "insufficient_evidence")
        for kwargs in (dict(claim="https://example.invalid/"), dict(reason="<script>"),
                       dict(evidence="Authorization: Bearer " + "x"*40), dict(id="other")):
            with self.assertRaises(NotebookError):
                self.send(**kwargs)
        self.assertEqual(before, self.case.snapshot())
        number = self.send()["proposal"]
        self.assertEqual(self.send(resolution="別案")["reason"], "pending")
        self.case.commit(add={k: self.args[k] for k in ("title", "claim", "scope", "resolution")})
        self.assertTrue(self.handle("inbox")["proposals"][0]["stale"])
        with self.assertRaises(NotebookError):
            self.handle("proposal_preview", project="alpha", proposal=number)

    def test_correction_requires_review_instead_of_disappearing(self):
        first = self.send()
        self.assertEqual(self.send(), dict(first, duplicate=True))
        revised = dict(claim="列が変わる", scope="合成の別条件", reason="条件の誤り", evidence="二回目の確認")
        for key, value in revised.items():
            result = self.send(**{key: value})
            self.assertEqual((result["state"], result["reason"], result["conflict"]),
                             ("skipped", "pending", first["proposal"]))
        old, = self.handle("inbox")["proposals"]
        self.assertEqual(old["claim"], self.args["claim"])
        self.handle("proposal_dismiss", project="alpha", proposal=first["proposal"])
        self.assertEqual(self.send()["reason"], "processed")
        corrected = self.send(**revised)
        self.assertFalse(corrected["duplicate"])
        self.assertNotEqual(corrected["proposal"], first["proposal"])
        entry, = self.handle("inbox")["proposals"]
        self.assertEqual({key: entry[key] for key in revised}, revised)
        self.assertEqual(self.send(**revised), dict(corrected, duplicate=True))

    def test_disabled_and_restricted_project(self):
        status = care.status(self.root)
        args = dict(action="care_set", revision=status["revision"], setting="automatic", enabled=False)
        care.handle(self.root, None, args)
        self.assertEqual(self.send()["reason"], "disabled")
        args.update(revision=care.status(self.root)["revision"], enabled=True)
        care.handle(self.root, None, args)
        with patch.object(inbox, "eligible", return_value=False):
            self.assertEqual(self.send()["reason"], "restricted_project")
        self.assertEqual(self.handle("inbox")["count"], 0)

    def test_dismiss_and_preserve_old_pending(self):
        row = inbox.tool(self.root, "ewah_lookup", dict(project="alpha", query="旧召集語"))["hits"][0]
        original = inbox.tool(self.root, "ewah_propose", dict(project="alpha", id=row["id"], revision=row["revision"],
                              resolution="先に届いた旧形式", evidence="合成", reason="旧形式", request_id="previous"))
        pending = self.send()
        self.assertEqual(self.handle("inbox")["count"], 2)
        self.handle("proposal_dismiss", project="alpha", proposal=pending["proposal"])
        self.assertEqual(self.send()["reason"], "processed")
        self.assertEqual(self.handle("inbox")["proposals"][0]["proposal"], original["proposal"])


if __name__ == "__main__":
    unittest.main()
