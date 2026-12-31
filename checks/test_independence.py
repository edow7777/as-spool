"""End-to-end distribution order, including stale and partially delivered tickets."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ehlib import board, director
from ehlib.demo import sample
from ehlib.store import Scope, transaction


class HandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state"
        self.scope = Scope("demo", "parent", "sample")
        self.b = board.Board(self.path, scope=self.scope)
        self.doc = dict(sample(), request="一覧が必要", assumptions="対象は最新版",
                        event="privateEvent", workflow="secret-workflow",
                        roadmap="secret-roadmap", next="secret-next",
                        space=self.scope.space, signals=["hidden", "gap", "options"],
                        facts=[dict(id="private", ref="r", kind="observed", note="secret-detail")])
        del self.doc["audience"]
        director.direct(self.b, self.doc)

    def get(self, worker="A", dept="quality", rev=1, **opts):
        return self.b.pull("sample", rev, dept, worker, **opts)

    def restricted(self, packet):
        self.assertTrue(packet["premises_only"])
        self.assertNotIn("snapshot", packet)
        self.assertNotIn("delta", packet)
        self.assertEqual([f["id"] for f in packet["view"]["facts"]], ["brief-request", "brief-assumptions"])
        self.assertNotIn("secret-", json.dumps(packet))
        self.assertNotIn("privateEvent", json.dumps(packet))
        return packet["ticket"]

    def full(self, ticket):
        packet = self.get(ticket["worker"], ticket["department"], ticket["rev"])
        self.assertEqual(packet["ticket"], ticket)
        self.assertIn("snapshot", packet)
        for name in ("workflow", "roadmap", "next", "detail"):
            self.assertIn("secret-" + name, json.dumps(packet))
        return packet

    def draft(self, ticket, prior="unseen"):
        self.b.draft(dict(**ticket, prior=prior, idea="draft-ref"))

    def offer(self, t, **overrides):
        body = dict(**t, timing="now", basis=["brief-request"], proposal="項目別に確認", unknowns="未測定")
        if t["department"] == "quality":
            body.update(selection=dict(ids=[], custom=["申請一覧から開く"]))
        return self.b.submit(dict(body, **overrides))

    def pair(self, worker, prior="unseen", dept="quality"):
        t = self.restricted(self.get(worker, dept))
        self.draft(t, prior)
        self.full(t)
        self.offer(t)
        return t["request"]

    def test_automatic_first_view_then_repeat_and_reopen(self):
        for role in ("audit", "quality"):
            t = self.restricted(self.get("A", role))
            self.assertEqual(t, self.restricted(self.get("A", role, premises=True)))
            self.assertEqual(t, self.restricted(self.get("A", role)))
            self.b = board.Board(self.path, scope=self.scope)
            self.assertEqual(t, self.restricted(self.get("A", role)))
            self.assertNotIn("secret-", json.dumps(self.b.inbox(role, "A")))
            with self.assertRaises(ValueError):
                self.get("A", role, since=t["request"])
            with self.assertRaises(ValueError):
                self.offer(t)
            with self.assertRaises(ValueError):
                self.b.draft(dict(**t, prior="unseen", idea=""))
            self.restricted(self.get("A", role))
            self.draft(t)
            with self.assertRaises(ValueError):
                self.offer(t)
            self.restricted(self.get("B", role))
            self.full(t)
            self.restricted(self.get("B", role))
            self.offer(t)

    def test_new_observation_or_revision_relocks_and_retains_known_distribution(self):
        self.pair("A")
        self.b.publish(dict(case="sample", source="parent", event="e", rev=1,
                            observed=self.doc["observed"], facts=[
                                dict(id="more", ref="r", note="secret-more", kind="observed")]), True)
        newer = self.get()
        self.assertTrue(newer["full_previously_issued"])
        self.restricted(newer)
        director.direct(self.b, dict(self.doc, event="v2", rev=2))
        self.restricted(self.get(rev=2))
        self.assertTrue(self.get(rev=2)["full_previously_issued"])
        self.assertFalse(self.get("other", rev=2)["full_previously_issued"])

    def test_unseen_claim_does_not_undo_previously_delivered_view(self):
        self.get("A", "knowledge")  # Same worker already received the plan via a different assignment.
        a, b = self.pair("A"), self.pair("B")
        comp = self.b.compare(a, b)
        self.assertTrue(comp["both_self_report_unseen"])
        self.assertFalse(comp["independence"]["eligible"])
        self.assertEqual(comp["independence"]["left"]["reason"], "previously_issued")
        with self.assertRaises(ValueError):
            self.b.compare(a, b, independent=True)
        c = self.pair("C")
        self.assertTrue(self.b.compare(c, b, independent=True)["independence"]["eligible"])
        for prior in ("known", "unknown"):
            key = self.pair(prior, prior)
            self.assertFalse(self.b.compare(key, c)["independence"]["eligible"])
            with self.assertRaises(ValueError):
                self.b.compare(key, c, independent=True)

    def test_replacement_cannot_reopen_an_independent_credit(self):
        old = self.restricted(self.get())
        self.draft(old)
        self.full(old)
        new = self.restricted(self.get("new"))
        self.b.replace(old["request"], new["request"], "別の担当")
        with self.assertRaises(ValueError):
            self.draft(old)
        self.assertTrue(self.get()["full_previously_issued"])
        first = self.pair("A")
        other = self.pair("new")
        self.assertFalse(self.b.compare(first, other)["independence"]["eligible"])

    def test_urgent_submission_neither_unlocks_nor_counts_as_a_draft(self):
        for role in ("quality", "audit"):
            t = self.restricted(self.get("urgent", role))
            with self.assertRaises(ValueError):
                self.offer(t, urgent="対象違い", basis=["brief-workflow"])
            self.offer(t, urgent="対象違い")
            self.restricted(self.get("urgent", role))
            with self.assertRaises(ValueError):
                self.draft(t)
            regular = self.pair("regular-" + role, dept=role)
            c = self.b.compare(t["request"], regular)
            self.assertFalse(c["independence"]["eligible"])
            self.assertEqual(c["independence"]["left"]["reason"], "urgent")
            self.b.decide(t["request"], 1, "dispute", "根拠の再確認")
            msg = dict(**t, round=1, action="withdraw", reason="対象違いは解消", basis=["brief-roadmap"])
            with self.assertRaises(ValueError):
                self.b.respond(msg)
            self.assertEqual(self.b.respond(dict(msg, basis=["brief-request"]))["state"], "withdrawn")

    def test_explicit_extra_and_ticket_opt_in(self):
        t = self.restricted(self.get("k", "knowledge", premises=True))
        self.restricted(self.get("k", "knowledge"))
        with self.assertRaises(ValueError):
            self.b.lookup(t["request"], self.path, ["secret"])
        self.draft(t)
        self.full(t)
        self.b.publish(dict(case="sample", source="parent", event="e", rev=1,
                            observed=self.doc["observed"], facts=[
                                dict(id="more", ref="r", note="secret-more", kind="observed")]), True)
        self.restricted(self.get("k", "knowledge"))
        with self.assertRaises(ValueError):
            self.get("k", "knowledge", since=t["request"])
        with self.assertRaises(ValueError):
            director.direct(self.b, dict(self.doc, rev=2, event="v2", independent=["evolution"]))
        result = director.direct(self.b, dict(self.doc, rev=2, event="v2", independent=["explore"]))
        self.assertEqual(result["plan"], self.b.status("sample")["direction"])
        for role in ("audit", "quality", "explore"):
            self.restricted(self.get("other", role, 2))
        self.assertIn("snapshot", self.get("k", "knowledge", 2))

    def test_concurrent_pull_sees_only_committed_draft(self):
        t = self.restricted(self.get())
        original = board.save
        for commit in (False, True):
            started, resume, requested = Event(), Event(), Event()

            def pause(*args, **opts):
                original(*args, **opts)
                if args[2] == "draft":
                    started.set()
                    if not resume.wait(10) or not commit:
                        raise RuntimeError("uncommitted")

            def reader():
                requested.set()
                return self.get()

            with patch.object(board, "save", pause), ThreadPoolExecutor(max_workers=2) as pool:
                writer = pool.submit(self.draft, t)
                try:
                    self.assertTrue(started.wait(10))
                    received = pool.submit(reader)
                    self.assertTrue(requested.wait(10))
                finally:
                    resume.set()
                if commit:
                    writer.result()
                    self.assertEqual(self.full(t), received.result())
                else:
                    with self.assertRaises(RuntimeError):
                        writer.result()
                    self.restricted(received.result())

    def test_unproven_old_order_is_not_independent(self):
        a = self.pair("readerA")
        b = self.pair("readerB")
        with transaction(self.path) as con:
            key, raw = con.execute("SELECT id,data FROM cases").fetchone()
            case = json.loads(raw)
            case["jobs"][a].pop("earlier_full")
            case["binding"]["contract"] = 2
            con.execute("UPDATE cases SET data=? WHERE id=?", (json.dumps(case), key))
        result = self.b.compare(a, b)
        self.assertEqual(result["independence"]["left"]["reason"], "history_unknown")
        self.assertFalse(result["independence"]["eligible"])
