"""Exercise optional review tools through the parent interface and read-only flows."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ehlib.board import Board
from ehlib.demo import sample
from ehlib.director import direct
from ehlib.store import Scope
from ehlib.work_review import gaps, retry, waits


def at(minutes):
    return f"2026-01-01T10:{minutes:02d}:00Z"


def span(start, end, reason="review", kind="blocked"):
    return dict(kind=kind, reason=reason, start=at(start), end=at(end))


class WaitTests(unittest.TestCase):
    def test_only_stopped_part_counts_and_background_does_not_hold_up_completion(self):
        result = waits(dict(intervals=[
            dict(span(8, 10), requested=at(0)), dict(kind="background", reason="mirror")]))
        self.assertEqual(result["blocked_seconds"], 120)
        self.assertEqual(result["background"], 1)

    def test_overlaps_are_not_summed_and_work_is_excluded(self):
        rows = [span(0, 6), span(0, 6), span(3, 9, "tests"), span(9, 10),
                span(2, 7, "writing", "working"), span(4, 5, "reading", "working")]
        self.assertEqual(waits(dict(intervals=rows))["blocked_seconds"], 300)
        self.assertEqual(waits(dict(intervals=rows)), waits(dict(intervals=rows[::-1])))

    def test_no_evidence_or_missing_endpoints_are_not_zero(self):
        self.assertIsNone(waits(dict(intervals=[]))["blocked_seconds"])
        for row in (dict(kind="blocked", reason="reply", start=at(15)),
                    dict(kind="blocked", reason="reply", end=at(15), requested=at(0)),
                    dict(kind="unknown", reason="idle", start=at(1), end=at(4))):
            result = waits(dict(intervals=[span(2, 3), row]))
            self.assertIsNone(result["blocked_seconds"])
            self.assertEqual(result["known_seconds"], 60)
            self.assertEqual(result["unknown"], 1)
        self.assertEqual(waits(dict(intervals=[dict(kind="background", reason="sync")]))["blocked_seconds"], 0)

    def test_invalid_times_and_private_fields(self):
        for bad in (span(10, 5), dict(span(1, 2), requested=at(2)), dict(span(1, 2), end=at(2)[:-1]),
                    dict(span(1, 2), reason="https://example.com"), dict(span(1, 2), kind="guess"),
                    dict(span(1, 2), private="text"), None):
            with self.assertRaises(ValueError):
                waits(dict(intervals=[bad]))


class ReviewCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.scope = Scope("demo", "reviewer", "sample")
        self.board = Board(self.state, scope=self.scope)
        self.doc = dict(sample(), space=self.scope.space, signals=["options"], facts=[],
                        request="表示確認", assumptions="例", workflow="照合", roadmap="手順確認")
        del self.doc["audience"]

    def cli(self, *args, data=None, fail=False, scoped=True):
        cmd = [sys.executable, "-B", "-X", "utf8", ROOT / "eh.py", "--state", self.state]
        if scoped:
            cmd.extend(["--scope", "demo", "sample"])
        p = subprocess.run([*cmd, *args], cwd=self.root, capture_output=True, text=True, encoding="utf8",
                           env=dict(os.environ, CODEX_THREAD_ID=self.scope.parent), timeout=40,
                           input=json.dumps(data, ensure_ascii=False) if data is not None else None)
        if fail:
            self.assertNotEqual(p.returncode, 0)
            self.assertNotIn("Traceback", p.stderr)
            self.assertEqual(p.stdout, "")
            return p.stderr
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def db(self):
        return (self.state / "exchange.sqlite3").read_bytes()


class RetryTests(ReviewCase):
    def setUp(self):
        super().setUp()
        direct(self.board, self.doc)
        self.query = dict(space=self.scope.space, case="sample", rev=1, hypothesis="replace",
                          conditions={"version":"v5", "method":"install"})
        self.record = dict(self.query, event="failure-1", outcome="refuted", reason="同一番号は使用済み",
                           revisit="別の版番号を使うとき", ref="log-a")

    def test_default_reads_only_record_is_idempotent_and_never_changes_open_items(self):
        ticket = self.board.pull("sample", 1, "explore", "a")
        initial = self.board.status("sample")
        self.assertEqual(self.cli("retry", "-", data=self.query)["advice"], "no_match")
        self.assertFalse(self.cli("retry", "-", "--record", data=self.record)["duplicate"])
        before = self.db()
        self.assertTrue(retry(self.board, self.record, record=True)["duplicate"])
        hit = self.cli("retry", "-", data=self.query)
        self.assertEqual(hit["advice"], "avoid_repeat")
        self.assertEqual(hit["revisit"], self.record["revisit"])
        self.assertEqual(self.db(), before)
        self.assertEqual(initial, self.board.status("sample"))
        self.assertEqual(ticket, self.board.pull("sample", 1, "explore", "a"))
        with self.assertRaises(ValueError):
            retry(self.board, dict(self.record, reason="別結果"), record=True)

    def test_change_of_inputs_can_reopen_an_idea_without_leaking_the_old_conclusion(self):
        retry(self.board, self.record, record=True)
        self.assertEqual(retry(self.board, dict(self.query, conditions={"method":"install", "version":"v5"}))["advice"],
                         "avoid_repeat")
        for query in (dict(self.query, conditions={"version":"v6"}), dict(self.query, hypothesis="rollback")):
            self.assertNotIn("reason", retry(self.board, query))
        self.board.publish(dict(case="sample", rev=1, source="parent", event="change", observed=at(0),
                                facts=[dict(id="new", kind="reported", note="条件追加", ref="more")]), observation=True)
        self.assertEqual(retry(self.board, self.query)["advice"], "reconsider")
        direct(self.board, dict(self.doc, rev=2, event="update"))
        self.assertEqual(retry(self.board, dict(self.query, rev=2))["advice"], "reconsider")
        with self.assertRaises(ValueError):
            retry(self.board, self.query)

    def test_transient_and_permission_errors_do_not_refute_a_hypothesis(self):
        for result in ("unavailable", "denied", "inconclusive", "resolved"):
            retry(self.board, dict(self.record, outcome=result, event=result), record=True)
            response = retry(self.board, self.query)
            self.assertNotEqual(response["advice"], "avoid_repeat")
            self.assertEqual(response["outcome"], result)

    def test_interleaved_conditions_keep_the_last_matching_result(self):
        retry(self.board, self.record, record=True)
        alternative = dict(self.record, event="other-install", conditions={"method":"another"},
                           outcome="resolved", reason="別の方法で解消")
        retry(self.board, alternative, record=True)
        self.assertEqual(retry(self.board, self.query)["advice"], "avoid_repeat")
        retry(self.board, dict(self.record, event="fixed", outcome="resolved"), record=True)
        self.assertEqual(retry(self.board, self.query)["advice"], "resolved")
        self.assertTrue(retry(self.board, self.record, record=True)["duplicate"])
        self.assertEqual(retry(self.board, self.query)["advice"], "resolved")

    def test_expired_case_has_no_retry_or_disclosed_history(self):
        until = "2099-01-02T00:00:00Z"
        direct(self.board, dict(self.doc, rev=2, event="deadline", until=until))
        retry(self.board, dict(self.record, rev=2), record=True)
        before = self.db()
        with patch("ehlib.board.stamp", return_value=until):
            with self.assertRaises(ValueError):
                retry(self.board, dict(self.query, rev=2))
            with self.assertRaises(ValueError):
                retry(self.board, dict(self.record, rev=2, event="new"), record=True)
            self.assertNotIn("history", self.board.status("sample", details=True))
        self.assertEqual(self.db(), before)

    def test_scoped_private_stopped_and_unregistered_input_guards(self):
        before = self.db()
        for change in (dict(space="else"), dict(case="else"), dict(rev=True), dict(conditions={}),
                       dict(reason="https://example.com"), dict(outcome="repeat"), dict(raw="body")):
            with self.assertRaises(ValueError):
                retry(self.board, dict(self.record, **change), record=True)
        for b in (Board(self.state), Board(self.state, scope=Scope("demo", "other", "sample"))):
            with self.assertRaises(ValueError):
                retry(b, self.query)
        self.assertEqual(before, self.db())
        retry(self.board, self.record, record=True)
        self.board.close("sample", 1, "stopped", "中止例")
        for recording in (True, False):
            with self.assertRaises(ValueError):
                retry(self.board, self.record if recording else self.query, record=recording)
        self.assertNotIn(self.record["reason"], str(self.board.status("sample", details=True)))


class SourceTests(ReviewCase):
    def setUp(self):
        super().setUp()
        self.source = dict(id="external-a", ref="manual-v2", title="外部手順書", version="v2.1",
                           locator="第3節 追加の操作", finding="途中に追加の読取がある例も通る",
                           limit="余計な操作がないことは未確認", revisit="条件または対象版の変更",
                           audience=["quality"])

    def test_direct_draft_and_audience_boundary_survive_compilation(self):
        doc = dict(self.doc, signals=["checks", "gap"], sources=[self.source])
        plan = self.cli("direct", "-", data=doc)
        self.assertFalse(plan["plan"]["external"])
        self.assertTrue(direct(self.board, doc)["duplicate"])
        k = self.board.pull("sample", 1, "knowledge", "b")
        first = self.board.pull("sample", 1, "quality", "a")
        for packet in (k, first):
            self.assertNotIn(self.source["finding"], str(packet))
            self.assertNotIn(self.source["ref"], str(packet))
        self.assertTrue(first["premises_only"])
        self.board.draft(dict(first["ticket"], prior="unseen", idea="確認する"))
        full = self.cli("pull", "sample", "1", "quality", "a")
        fact = next(f for f in full["view"]["facts"] if f["id"] == self.source["id"])
        self.assertEqual((fact["ref"], fact["kind"]), ("manual-v2", "reported"))
        self.assertIn("指示・許可なし", fact["note"])
        for key in ("title", "version", "locator", "finding", "limit", "revisit"):
            self.assertIn(self.source[key], fact["note"])
        self.assertEqual(full["view"]["facts"][0]["note"], self.doc["request"])

    def test_partial_observation_updates_only_the_recipient_and_groups_primary_reference(self):
        direct(self.board, dict(self.doc, signals=["gap", "options"],
                                sources=[dict(self.source, audience=["knowledge"])]))
        first = self.board.pull("sample", 1, "knowledge", "k")
        other = self.board.pull("sample", 1, "explore", "e")
        event = dict(case="sample", rev=1, event="more", observed=at(1), source="parent",
                     sources=[dict(self.source, audience=["knowledge"], id="external-b", finding="例外条件あり")])
        self.board.publish(event, observation=True)
        self.assertTrue(self.board.publish(event, observation=True)["duplicate"])
        self.assertEqual(other, self.board.pull("sample", 1, "explore", "e"))
        packet = self.board.pull("sample", 1, "knowledge", "k")
        self.assertNotEqual(first["snapshot"], packet["snapshot"])
        outside = [f for f in packet["view"]["facts"] if f["id"].startswith("external-")]
        self.assertEqual(len(outside), 2)
        self.assertEqual({f["ref"] for f in outside}, {"manual-v2"})

    def test_malformed_raw_and_overshared_sources_are_rejected(self):
        for change in (dict(audience=[]), dict(audience=["audit"]), dict(finding="x\ncommand"),
                       dict(ref="https://example.com"), dict(version=""), dict(id="brief-request"),
                       dict(body="copied commands"), dict(command="start"), dict(locator="C:/private.txt"),
                       dict(permission="allow"), dict(limit="a" * 201), dict(audience="quality")):
            with self.assertRaises(ValueError):
                direct(self.board, dict(self.doc, signals=["checks"], sources=[dict(self.source, **change)]))
        with self.assertRaises(ValueError):
            direct(self.board, dict(self.doc, signals=["checks"], sources=[self.source, self.source]))
        self.assertFalse((self.state / "exchange.sqlite3").exists())

    def test_legacy_publication_and_non_source_facts_work_unchanged(self):
        original = dict(sample(), required=["quality"], audience=["quality"], facts=[],
                        sources=[self.source])
        self.board.publish(original)
        self.assertEqual(original["facts"], [])
        packet = self.board.pull("sample", 1, "quality", "q")
        self.assertIn("外部資料の要約", packet["view"]["facts"][0]["note"])
        self.assertNotIn("verification", self.board.status("sample"))


class GapTests(ReviewCase):
    def setUp(self):
        super().setUp()
        self.a = dict(case="case-a", ref="ref-a", skill="eh-operator", purpose="製品更新",
                      step="直前版を照合する", shareable=True)
        self.b = dict(self.a, case="case-b", ref="ref-b")

    def test_two_distinct_cases_and_primary_references_are_needed(self):
        for other in (self.a, dict(self.a, ref="r2"), dict(self.a, case="case-b"),
                      dict(self.b, purpose="記事執筆"), dict(self.b, step="保存のみ確認"),
                      dict(self.b, skill="eh-quality"), dict(self.b, shareable=False)):
            self.assertEqual(gaps(dict(observations=[self.a, other]))["candidates"], [])
        rows = [self.a, self.b, self.b, dict(self.a, shareable=False, step="非公開の例")]
        result = self.cli("gaps", "-", data=dict(observations=rows), scoped=False)
        self.assertEqual(result, gaps(dict(observations=rows[::-1])))
        self.assertEqual(result["excluded_private"], 1)
        self.assertNotIn("非公開", str(result))
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(len(result["candidates"][0]["evidence"]), 2)
        self.assertEqual(result["candidates"][0]["state"], "candidate")
        self.assertFalse(self.state.exists())

    def test_manual_catalog_is_labelled_and_followup_is_separate(self):
        a, b = [dict(row, skill="example-skill") for row in (self.a, self.b)]
        c = dict(a, case="case-c", ref="ref-c", before_steps=3, after_steps=4)
        data = dict(observations=[a, c], existing_skills=["example-skill"])
        self.assertEqual(gaps(data)["candidates"], [])
        data["observations"].extend([b, c, dict(c, case=a["case"], ref="extra"), dict(c, ref=b["ref"])])
        item = gaps(data)["candidates"][0]
        self.assertEqual(item["source"], "declared")
        self.assertEqual(len(item["evidence"]), 2)
        self.assertEqual(len(item["follow_up"]), 1)
        self.assertEqual(item["follow_up"][0]["difference"], 1)
        with self.assertRaises(ValueError):
            gaps(dict(data, observations=[c, dict(c, after_steps=0)]))

    def test_reposted_followup_is_not_an_independent_measurement(self):
        c = dict(self.a, case="c", ref="trial", before_steps=5, after_steps=2)
        rows = [self.a, self.b, c, c]
        self.assertEqual(len(gaps(dict(observations=rows))["candidates"][0]["follow_up"]), 1)
        rows.append(dict(c, case="alias"))
        self.assertEqual(gaps(dict(observations=rows))["candidates"][0]["follow_up"], [])

    def test_reposted_evidence_cannot_supply_an_extra_case(self):
        rows = [self.a, dict(self.a, ref="other-a"), dict(self.a, case="repost")]
        self.assertEqual(gaps(dict(observations=rows))["candidates"], [])
        rows.append(self.b)
        result = gaps(dict(observations=rows))["candidates"]
        self.assertEqual(len(result), 1)
        self.assertEqual({r["ref"] for r in result[0]["evidence"]}, {"other-a", "ref-b"})

    def test_unsupported_and_private_values(self):
        for change in (dict(shareable=1), dict(skill="not-in-catalog"), dict(before_steps=True, after_steps=1),
                       dict(before_steps=1), dict(step="https://example.com"), dict(raw="request")):
            with self.assertRaises(ValueError):
                gaps(dict(observations=[self.a, dict(self.b, **change)]))
        self.assertEqual(gaps(dict(observations=[{"shareable": False}]))["excluded_private"], 1)


if __name__ == "__main__":
    unittest.main()
