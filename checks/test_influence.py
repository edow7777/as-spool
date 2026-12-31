"""Synthetic, isolated evidence for the evolution department."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ehlib.board import Board
from ehlib.contracts import digest
from ehlib.demo import sample
from ehlib.learning import candidates, learn
from ehlib.store import transaction


class InfluenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.board = Board(Path(tmp.name) / "state")
        self.doc = sample()
        self.doc["facts"].extend([
            dict(id="path", ref="reason-log", kind="reported", note="助言を受け別の方法を検討"),
            dict(id="result", ref="result-log", kind="observed", note="表示を実測"),
            dict(id="guess", ref="guess-log", kind="interpretation", note="因果は推測")])
        self.atom = dict(signal="保存", condition="表示が目的", check="一覧を開く",
                         counterexample="保存だけ", timing="later")
        self.evidence = dict(ref="save-log", origin="department", effect="unknown", reason="経緯の確認")
        self.route = dict(influence="alternative", decision="open", influence_ref="reason-log")
        self.change = dict(effect="changed", change_ref="result-log")
        self.publish()

    def publish(self):
        self.board.publish(self.doc)
        self.ticket = self.board.pull("sample", self.doc["rev"], "evolution", "worker")["ticket"]
        self.board.submit(dict(**self.ticket, basis=["saved"], timing="now", proposal="着眼点", unknowns="影響"))

    def record(self, **extra):
        return learn(self.board, dict(**self.ticket, atom=self.atom, evidence={**self.evidence, **extra}))

    def history(self):
        item, = candidates(self.board, True)
        self.assertEqual(item["count"], 1)
        row, = item["evidence"]
        return [row, *row.get("follow_up", [])]

    def test_legacy_then_route_then_effect(self):
        self.assertEqual(self.record()["id"], digest(self.atom))
        self.assertTrue(self.record(influence="unknown")["duplicate"])
        self.assertTrue(self.record(**self.route)["follow_up"])
        self.assertTrue(self.record(**self.change)["follow_up"])
        for repeat in ({}, self.route, self.change, {**self.change, **self.route}):
            self.assertTrue(self.record(**repeat)["duplicate"])
        old, middle, latest = self.history()
        self.assertNotIn("influence", old)
        self.assertEqual(middle["effect"], "unknown")
        self.assertEqual(latest["influence"], "alternative")
        self.assertEqual(latest["effect"], "changed")
        self.assertNotIn("evidence", candidates(self.board)[0])

    def test_effect_before_route_and_conflicts(self):
        self.record()
        self.record(**self.change)
        self.assertTrue(self.record(**self.change, **self.route)["follow_up"])
        for conflict in (dict(influence="direct"), dict(influence_ref="result-log"),
                         dict(origin="alternative"), dict(effect="harm"), dict(decision="outside")):
            with self.assertRaises(ValueError):
                self.record(**{**self.change, **self.route, **conflict})
        self.assertEqual(len(self.history()), 3)

    def test_acceptance_and_origin_never_imply_a_route(self):
        self.board.decide(self.ticket["request"], 1, "accept", "採用")
        self.record(origin="alternative")
        row, = self.history()
        self.assertNotIn("influence", row)
        self.assertEqual(row["effect"], "unknown")

    def test_new_check_with_another_concurrent_fix_does_not_imply_improvement(self):
        self.record(**self.route, **self.change, reason="助言を受け検査を追加。同時に別の修正があり改善への寄与は不明")
        row, = self.history()
        self.assertEqual((row["influence"], row["effect"]), ("alternative", "changed"))
        self.assertIn("寄与は不明", row["reason"])
        with self.assertRaises(ValueError):
            self.record(**self.route, effect="improved", change_ref="result-log")

    def test_known_routes_do_not_imply_a_result(self):
        for route in ("direct", "alternative", "compromise", "reconsider"):
            self.atom["signal"] = route
            self.record(**{**self.route, "influence": route})
        rows = candidates(self.board, True)
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(row["evidence"][0]["effect"] == "unknown" for row in rows))

    def test_evidence_must_be_separate_visible_and_observed_or_reported(self):
        for ref in ("save-log", "group-summary", "view-check", "guess-log", "missing"):
            with self.assertRaises(ValueError):
                self.record(**{**self.route, "influence_ref": ref})
        for invalid in (dict(influence="alternative", decision="open"), dict(influence="read"),
                        dict(influence_ref="reason-log"), dict(decision="wrong"),
                        dict(influence="direct", influence_ref="reason-log")):
            with self.assertRaises(ValueError):
                self.record(**invalid)
        self.assertEqual(candidates(self.board), [])

    def test_old_revision_cannot_prove_route(self):
        self.doc = dict(self.doc, rev=2, event="second", facts=self.doc["facts"][:3])
        self.publish()
        with self.assertRaises(ValueError):
            self.record(**self.route)

    def test_late_already_excludes_all_routes_without_rewriting_history(self):
        self.doc = dict(self.doc, rev=2, event="second", audience=["evolution"],
                        facts=[f for f in self.doc["facts"] if "audience" not in f])
        self.board.decide(self.ticket["request"], 1, "accept", "前版")
        self.publish()
        routes = ("direct", "alternative", "compromise", "reconsider")
        for route in routes:
            self.atom["signal"] = route
            self.record(**{**self.route, "influence": route})
        def saved():
            with transaction(self.board.path, write=False) as con:
                return con.execute("SELECT data FROM lessons ORDER BY id").fetchall()
        before = saved()
        self.assertEqual({i["evidence"][0]["influence"] for i in candidates(self.board, True)}, set(routes))
        self.board.decide(self.ticket["request"], 1, "already", "先に実施済み")
        self.board.close("sample", 2, "complete", "終了")
        rows = candidates(self.board, True)
        self.assertEqual(len(rows), len(routes))
        for item in rows:
            row, = item["evidence"]
            self.assertEqual(row["influence"], "unknown")
            self.assertNotIn("influence_ref", row)
            self.assertEqual(row["excluded_influence"], dict(reason="already", request=self.ticket["request"],
                             influence=item["atom"]["signal"], influence_ref="reason-log"))
        self.assertEqual(before, saved())

    def test_already_excludes_route_inherited_by_another_ticket_only_for_that_intervention(self):
        self.record()
        self.record(**self.route)
        first = self.ticket["request"]
        self.ticket = self.board.pull("sample", 1, "evolution", "other")["ticket"]
        self.board.submit(dict(**self.ticket, basis=["saved"], timing="now", proposal="別の案", unknowns="影響"))
        self.record(**self.change)
        self.record(**self.route, ref="result-log")
        self.board.decide(self.ticket["request"], 1, "accept", "受理")
        self.board.decide(first, 1, "already", "既対応")
        item, = candidates(self.board, True)
        self.assertEqual(item["count"], 2)
        legacy, separate = item["evidence"]
        self.assertNotIn("influence", legacy)
        for step in legacy["follow_up"]:
            self.assertEqual(step["influence"], "unknown")
            self.assertEqual(step["excluded_influence"]["request"], first)
        self.assertEqual(legacy["follow_up"][-1]["effect"], "changed")
        self.assertEqual(separate["influence"], "alternative")

    def test_already_does_not_cross_cases_or_affect_legacy_rows(self):
        self.record(**self.route)
        self.board.decide(self.ticket["request"], 1, "already", "既対応")
        self.board.publish(dict(self.doc, case="other", event="other-opening"))
        self.ticket = self.board.pull("other", 1, "evolution", "worker")["ticket"]
        self.board.submit(dict(**self.ticket, basis=["saved"], timing="now", proposal="別件", unknowns="影響"))
        self.record(**self.route)
        self.record(ref="result-log")
        item, = candidates(self.board, True)
        original, separate, legacy = item["evidence"]
        self.assertEqual(original["influence"], "unknown")
        self.assertEqual(separate["influence"], "alternative")
        self.assertNotIn("influence", legacy)
        self.assertNotIn("excluded_influence", legacy)

    def test_exclusions_survive_follow_up(self):
        for decision in ("outside", "decided"):
            self.atom["signal"] = decision
            with self.assertRaises(ValueError):
                self.record(**{**self.route, "decision": decision})
            self.record(decision=decision)
            self.record(**self.change)
            with self.assertRaises(ValueError):
                self.record(**self.change, **self.route)
        self.board.decide(self.ticket["request"], 1, "already", "既に実施")
        self.atom["signal"] = "already"
        with self.assertRaises(ValueError):
            self.record(**self.route)


if __name__ == "__main__":
    unittest.main()
