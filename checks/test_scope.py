"""Isolation of concurrent cases sharing one temporary journal."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ehlib.board import Board
from ehlib.demo import sample
from ehlib.learning import candidates, learn
from ehlib.store import Scope, find, transaction
from ehlib.claims import claim, release


class ScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "state"
        self.boards = []
        for project, parent, case in (
            ("demo", "parent1", "same"),
            ("demo", "parent2", "same"),
            ("other", "parent1", "same"),
            ("demo", "parent1", "second"),
            ("demo", None, "same"),
        ):
            b = Board(self.path, scope=Scope(project, parent, case)) if parent else Board(self.path)
            self.boards.append((b, dict(sample(), case=case, project=project)))

    def start(self, department="audit"):
        for b, doc in self.boards:
            doc.update(audience=[department], facts=doc["facts"][:2])
            self.assertFalse(b.publish(doc)["duplicate"])

    def test_expired_owner_can_log_stop_only_after_release(self):
        (a, doc), (b, other) = self.boards[:2]
        end = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        a.publish(dict(doc, until=end))
        b.publish(other)
        held = claim(a, 1, ["name:output"])["claim_id"]
        with patch("ehlib.board.stamp", return_value="2099-12-31T00:00:00Z"):
            self.assertEqual(a.status("same")["state"], "expired")
            with self.assertRaises(ValueError):
                a.close("same", 1, "stopped", "継続しない")
            with self.assertRaises(ValueError):
                claim(b, 1, ["name:output"])
            with self.assertRaises(ValueError):
                release(b, 1, held)
            self.assertEqual(release(a, 1, held), {"released": 1})
            for rev, decision, reason in ((1, "complete", "完了"), (2, "stopped", "新版"), (1, "stopped", "")):
                with self.assertRaises(ValueError):
                    a.close("same", rev, decision, reason)
            self.assertEqual(a.close("same", 1, "stopped", "期限後に書込停止を確認")["state"], "stopped")
            with self.assertRaises(ValueError):
                a.close("same", 1, "stopped", "再度中止")
            self.assertNotIn("history", a.status("same", details=True))
            self.assertEqual(claim(b, 1, ["name:output"])["added"], 1)
            with transaction(a.path, write=False) as con:
                saved = find(con, "same", scope=a.scope)
            self.assertEqual(saved["history"][-1]["reason"], "期限後に書込停止を確認")

    def test_parallel_publications_and_observations(self):
        self.start()
        for i, (b, doc) in enumerate(self.boards):
            self.assertTrue(b.publish(doc)["duplicate"])
            update = dict(case=doc["case"], rev=1, source="parent", event="late",
                          observed=doc["observed"], facts=[
                              dict(id="late", ref="after", kind="observed", note=f"marker-{i}")])
            self.assertFalse(b.publish(update, True)["duplicate"])
            self.assertTrue(b.publish(update, True)["duplicate"])
            with self.assertRaises(ValueError):
                b.publish(dict(update, facts=[dict(update["facts"][0], note="changed")]), True)
        for i, (b, doc) in enumerate(self.boards):
            case = doc["case"]
            self.assertEqual([r["case"] for r in b.inbox("audit", "a")], [case])
            result = b.pull(case, 1, "audit", "a")
            self.assertEqual([f["note"] for f in result["view"]["facts"] if f["id"] == "late"],
                             [f"marker-{i}"])
            self.assertEqual(len(b.status(case, details=True)["history"]), 3)
            b.close(case, 1, "stopped", "終了")
            self.assertEqual(b.inbox("audit", "a"), [])

    def test_fixed_case_and_project_reject_wrong_input(self):
        b, doc = self.boards[0]
        for wrong in (dict(doc, project="other"), dict(doc, case="second")):
            with self.assertRaises(ValueError):
                b.publish(wrong)
        self.start()
        with self.assertRaises(ValueError):
            b.status("second", details=True)
        with self.assertRaises(ValueError):
            b.pull("second", 1, "audit", "a")
        with self.assertRaises(ValueError):
            b.publish(dict(case="second", rev=1, source="parent", event="extra",
                           observed=doc["observed"], facts=[
                               dict(id="late", ref="after", kind="observed", note="追加")]), True)
        with self.assertRaises(ValueError):
            b.close("second", 1, "stopped", "別案件")
        sibling = self.boards[3][0]
        self.assertEqual(sibling.status("second")["state"], "open")
        self.assertEqual(len(sibling.status("second", details=True)["history"]), 1)

    def test_matching_revision_history_and_aliases_do_not_release_a_sibling(self):
        self.start()
        (a, _), (b, _), (c, _) = self.boards[:3]
        ta = claim(a, 1, ["name:first"])
        tb = claim(b, 1, ["name:second"])
        self.assertNotEqual(ta["claim_id"], tb["claim_id"])
        with self.assertRaises(ValueError):
            release(b, 1, ta["claim_id"])
        for member in (a, b):
            self.assertEqual(member.status("same")["held"], 1)
            with self.assertRaises(ValueError):
                member.close("same", 1, "stopped", "old")
        for name in ("first", "second"):
            with self.assertRaises(ValueError):
                claim(c, 1, ["name:" + name])
        release(a, 1, ta["claim_id"])
        tc = claim(c, 1, ["name:first"])
        with self.assertRaises(ValueError):
            release(c, 1, ta["claim_id"])
        release(c, 1, tc["claim_id"])

    def test_foreign_requests_and_pairs(self):
        self.start()
        owner, doc = self.boards[0]
        others = [b for b, _ in self.boards[1:]]

        def reject(method, *args):
            for other in others:
                with self.subTest(method=method, board=other):
                    with self.assertRaises(ValueError):
                        getattr(other, method)(*args)

        old, a, b = [owner.pull("same", 1, "audit", w)["ticket"] for w in ("old", "a", "b")]
        reject("replace", old["request"], a["request"], "交代")
        owner.replace(old["request"], a["request"], "交代")
        for t in (a, b):
            draft = dict(t, prior="unseen", idea="independent")
            reject("draft", draft)
            owner.draft(draft)
            reply = dict(t, basis=["saved"], timing="now", proposal="check", unknowns="scope")
            reject("submit", reply)
            owner.submit(reply)
        first, second = a["request"], b["request"]
        reject("feedback", first)
        reject("compare", first, second)
        self.assertEqual(owner.compare(first, second)["shared_basis"], ["saved"])
        reject("decide", first, 1, "accept", "確認済み")
        owner.decide(first, 1, "accept", "確認済み")
        owner.publish(dict(doc, rev=2, event="revision"))
        t = owner.pull("same", 2, "audit", "a")["ticket"]
        owner.draft(dict(t, prior="unseen", idea="recheck"))
        owner.submit(dict(t, basis=["saved"], timing="none", proposal="clear", unknowns="scope"))
        reject("reconcile", second, t["request"], "改版を確認")
        owner.reconcile(second, t["request"], "改版を確認")
        owner.close("same", 2, "complete", "完了")
        for other, other_doc in self.boards[1:]:
            report = other.status(other_doc["case"], details=True)
            self.assertEqual((report["state"], report["rev"], report["jobs"]), ("open", 1, []))
            self.assertEqual(len(report["history"]), 1)

    def test_same_candidate_distinct_evidence(self):
        self.start("evolution")
        for i, (b, doc) in enumerate(self.boards):
            case = doc["case"]
            t = b.pull(case, 1, "evolution", "worker")["ticket"]
            b.submit(dict(t, timing="none", basis=["saved"], proposal="clear", unknowns="scope"))
            b.close(case, 1, "complete", "完了")
            data = dict(t, atom=dict(signal="保存", condition="使用", check="開く",
                                     counterexample="記録のみ", timing="later"),
                        evidence=dict(ref="save-log", origin="owner", effect="unknown", reason=f"case-{i}"))
            self.assertEqual(candidates(b), [])
            self.assertEqual(candidates(b, True), [])
            for other, _ in self.boards:
                if other is not b:
                    with self.assertRaises(ValueError):
                        learn(other, data)
            self.assertFalse(learn(b, data)["duplicate"])
            self.assertTrue(learn(b, data)["duplicate"])
        for i, (b, _) in enumerate(self.boards):
            self.assertEqual([item["count"] for item in candidates(b)], [1])
            self.assertEqual([e["reason"] for item in candidates(b, True) for e in item["evidence"]],
                             [f"case-{i}"])


if __name__ == "__main__":
    unittest.main()
