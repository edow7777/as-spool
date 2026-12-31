"""Synthetic director handoffs. No installed state, dispatch or live audit."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ehlib.board import Board
from ehlib.demo import sample
from ehlib.director import direct, plan
from ehlib.routing import switch
from ehlib.store import Scope


class DirectorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state"
        self.b = Board(self.path, scope=Scope("demo", "parent1", "sample"))
        self.doc = dict(sample(), space=self.b.scope.space, signals=["gap", "options"],
                        request="一覧を更新", assumptions="並び順は維持と仮定",
                        workflow="項目ごとに照合", roadmap="展開前に試作を確認")
        del self.doc["audience"]

    def cli(self, *args, data=None):
        proc = subprocess.run(
            [sys.executable, "-E", "-s", "-B", "-X", "utf8", str(ROOT / "eh.py"),
             "--state", str(self.path), "--scope", "demo", "sample", *args],
            input=json.dumps(data), text=True, encoding="utf-8", capture_output=True,
            env=dict(os.environ, CODEX_THREAD_ID="parent1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_simple_never_registers(self):
        route = self.cli("plan")
        self.assertEqual((route["level"], route["required"]), ("simple", []))
        with self.assertRaises(ValueError):
            direct(self.b, dict(self.doc, signals=[]))
        self.assertFalse(self.path.exists())

    def test_selection(self):
        for signal, role in (("gap", "knowledge"), ("checks", "quality"),
                             ("options", "explore"), ("lesson", "evolution")):
            route = plan([signal])
            self.assertEqual((route["level"], route["required"]), ("focused", [role]))
            self.assertEqual(route["intervention"], [])
        for signal in ("hidden", "conflict", "experience", "prior", "audit", "rework"):
            route = plan([signal])
            expected = {"quality", "audit"} | ({"explore"} if signal == "rework" else set())
            self.assertEqual(route["level"], "high")
            self.assertEqual(set(route["required"]), expected)
            self.assertEqual(set(route["intervention"]), {"workflow", "roadmap"})
            self.assertFalse(route["external"])
        for invalid in (["typo"], ["gap", "gap"]):
            with self.assertRaises(ValueError):
                plan(invalid)

    def test_independent_draft_then_workflow(self):
        direct(self.b, self.doc)
        intro = self.cli("pull", "sample", "1", "explore", "w", "--premises")
        self.assertNotIn("snapshot", intro)
        self.assertFalse(intro["full_previously_issued"])
        self.assertNotIn("next", intro["view"])
        self.assertEqual([f["id"] for f in intro["view"]["facts"]], ["brief-request", "brief-assumptions"])
        ticket = intro["ticket"]
        self.b.draft(dict(**ticket, prior="unseen", idea="先に原簿を照合"))
        reply = dict(**ticket, timing="none", basis=["brief-workflow"], proposal="既存案で十分", unknowns="なし")
        with self.assertRaises(ValueError):
            self.b.submit(reply)
        with self.assertRaises(ValueError):
            self.b.pull("sample", 1, "explore", "w", since=ticket["request"])
        full = self.b.pull("sample", 1, "explore", "w")
        self.assertEqual(full["ticket"], ticket)
        self.assertIn("brief-roadmap", [f["id"] for f in full["view"]["facts"]])
        self.b.submit(reply)
        self.assertTrue(self.b.status("sample", details=True)["jobs"][0]["draft_before_workflow"])
        self.assertTrue(self.b.pull("sample", 1, "explore", "w", premises=True)["full_previously_issued"])

    def test_premises_urgent_cannot_use_unseen_facts(self):
        direct(self.b, self.doc)
        t = self.b.pull("sample", 1, "explore", "w", premises=True)["ticket"]
        msg = dict(**t, timing="now", urgent="目的の不一致", basis=["brief-workflow"],
                   proposal="原依頼を再確認", unknowns="手順は未取得")
        with self.assertRaises(ValueError):
            self.b.submit(msg)
        self.assertEqual(self.b.submit(dict(msg, basis=["brief-request"]))["state"], "offered")

    def test_required_context(self):
        for key in ("target", "goal", "keep", "next", "request", "assumptions", "workflow", "roadmap"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                direct(self.b, {k: v for k, v in self.doc.items() if k != key})

    def test_changed_fact_in_next_revision(self):
        direct(self.b, self.doc)
        old = self.b.pull("sample", 1, "explore", "w")
        direct(self.b, dict(self.doc, rev=2, event="v2", assumptions="修正した推定", next="再確認"))
        packet = self.b.pull("sample", 2, "explore", "w", since=old["ticket"]["request"])
        self.assertFalse(packet["delta"]["reset"])
        self.assertEqual(packet["view"]["next"], "再確認")
        self.assertEqual([(f["id"], f["note"]) for f in packet["view"]["facts"]],
                         [("brief-assumptions", "修正した推定")])

    def test_cli_visibility_and_delta(self):
        result = self.cli("direct", "-", data=self.doc)
        self.assertEqual(result["plan"], self.b.status("sample")["direction"])
        self.assertTrue(direct(self.b, self.doc)["duplicate"])
        args = ("pull", "sample", "1", "explore", "worker")
        packet = self.cli(*args)
        facts = {f["id"]: f for f in packet["view"]["facts"]}
        self.assertNotIn("past", facts)
        self.assertIn("past", {f["id"] for f in self.b.pull("sample", 1, "knowledge", "k")["view"]["facts"]})
        for key in ("request", "assumptions", "workflow", "roadmap"):
            fact = facts["brief-" + key]
            self.assertEqual(fact["note"], self.doc[key])
            self.assertEqual(fact["kind"], "reported" if key == "request" else "interpretation")
        self.b.publish(dict(case="sample", rev=1, source="parent", event="more",
                            observed=self.doc["observed"], facts=[
                                dict(id="new", kind="observed", ref="n", note="追加"),
                                dict(id="secret", kind="reported", ref="s", note="限定", audience=["knowledge"])
                            ]), observation=True)
        delta = self.cli(*args, "--since", packet["ticket"]["request"])
        self.assertFalse(delta["delta"]["reset"])
        self.assertEqual(delta["delta"]["baseline"], packet["snapshot"])
        self.assertEqual([f["id"] for f in delta["view"]["facts"]], ["new"])
        for key in ("target", "goal", "keep", "next"):
            self.assertEqual(delta["view"][key], self.doc[key])

    def test_since_identity_and_narrower_visibility(self):
        direct(self.b, self.doc)
        prior = self.b.pull("sample", 1, "knowledge", "k")["ticket"]["request"]
        other = Board(self.path, scope=Scope("demo", "parent1", "other"))
        direct(other, dict(self.doc, case="other"))
        for board, role, worker in ((other, "knowledge", "k"), (self.b, "explore", "k"),
                                    (self.b, "knowledge", "other")):
            before = board.status(board.scope.case)["jobs"]
            with self.assertRaises(ValueError):
                board.pull(board.scope.case, 1, role, worker, since=prior)
            self.assertEqual(board.status(board.scope.case)["jobs"], before)
        facts = self.doc["facts"][:2] + [dict(self.doc["facts"][2], audience=["explore"])]
        direct(self.b, dict(self.doc, rev=2, event="v2", facts=facts))
        packet = self.b.pull("sample", 2, "knowledge", "k", since=prior)
        self.assertTrue(packet["delta"]["reset"])
        self.assertEqual(packet["view"], self.b.pull("sample", 2, "knowledge", "k")["view"])
        self.assertNotIn("past", {f["id"] for f in packet["view"]["facts"]})

    def test_reduction_requires_real_reason(self):
        direct(self.b, self.doc)
        smaller = dict(self.doc, rev=2, event="v2", signals=["gap"])
        with self.assertRaises(ValueError):
            direct(self.b, dict(smaller, reduced_because="方針確定"))
        ticket = self.b.pull("sample", 1, "explore", "w")["ticket"]
        self.b.submit(dict(ticket, timing="none", basis=["brief-request"], proposal="なし", unknowns="なし"))
        with self.assertRaises(ValueError):
            direct(self.b, smaller)
        with self.assertRaises(ValueError):
            direct(self.b, dict(smaller, facts=[dict(id="brief-reduction", kind="unknown", note="x", ref="x")]))
        self.assertEqual(direct(self.b, dict(smaller, reduced_because="手段確定"))["rev"], 2)

    def test_dispute_cannot_be_dropped_even_with_another_answer(self):
        direct(self.b, self.doc)
        for worker, timing in (("a", "none"), ("b", "now")):
            ticket = self.b.pull("sample", 1, "explore", worker)["ticket"]
            self.b.submit(dict(ticket, timing=timing, basis=["saved"], proposal="案", unknowns="未確認"))
        self.b.decide(ticket["request"], 1, "dispute", "根拠の再確認")
        with self.assertRaises(ValueError):
            direct(self.b, dict(self.doc, rev=2, event="v2", signals=["gap"], reduced_because="手段確定"))
        self.assertIn(ticket["request"], self.b.status("sample")["unresolved"])

    def test_switch_pins_existing_and_legacy_publish_is_supported(self):
        legacy = dict(sample(), audience=["knowledge", "explore"])
        self.b.publish(legacy)
        self.assertNotIn("direction", self.b.status("sample"))
        switch(self.path, "explore", "direct", 0)
        direct(self.b, dict(self.doc, rev=2, event="v2"))
        with self.assertRaises(ValueError):
            self.b.publish(dict(legacy, rev=3, event="v3"))
        other = Board(self.path, scope=Scope("demo", "parent2", "sample"))
        with self.assertRaises(ValueError):
            direct(other, self.doc)
        with self.assertRaises(ValueError):
            direct(other, dict(self.doc, space=other.scope.space))
        switch(self.path, "explore", "standard", 1)
        self.assertFalse(direct(other, dict(self.doc, space=other.scope.space))["duplicate"])


if __name__ == "__main__":
    unittest.main()
