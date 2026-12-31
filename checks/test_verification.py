"""Quality checks stay distinct from accepted advice, including on later revisions."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ehlib.board import Board
from ehlib.demo import sample
from ehlib.director import direct
from ehlib.store import Scope, transaction
from ehlib.contracts import stamp
from ehlib.verification import expect, measure


class VerificationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.receipt = Path(tmp.name) / "observations.json"
        self.observed, self.plans = {}, {}
        self.b = Board(Path(tmp.name) / "state", scope=Scope("demo", "parent", "sample"))
        self.doc = dict(sample(), space=self.b.scope.space, signals=["checks"],
                        request="一覧を更新", assumptions="並び順は維持と仮定",
                        workflow="項目ごとに照合", roadmap="展開前に試作を確認",
                        facts=[dict(id="shared", ref="row-log", kind="observed", note="表示は二行"),
                               dict(id="other", ref="title-log", kind="observed", note="見出しは残った")])
        del self.doc["audience"]
        direct(self.b, self.doc)
        self.t = self.get()

    def get(self, rev=1, worker="reader"):
        return self.b.pull("sample", rev, "quality", worker)["ticket"]

    def revise(self, **kwargs):
        direct(self.b, {**self.doc, "event": "revision", "rev": 2, **kwargs})
        self.t = self.get(2)

    def offer(self, selection=None, timing="now", basis=None):
        self.b.draft(dict(**self.t, prior="unseen", idea="手動設定を照合"))
        full = self.b.pull("sample", self.t["rev"], "quality", self.t["worker"])
        self.assertEqual(full["ticket"], self.t)
        self.assertFalse(full.get("premises_only"))
        self.b.submit(dict(**self.t, timing=timing, proposal="維持条件を検査する",
                           unknowns="検査前", basis=basis or ["brief-request", "shared"],
                           selection=selection or {"ids": ["D03", "D05"]}))

    def accept(self, selection=None, action="accept", basis=None):
        self.offer(selection, basis=basis)
        accepted = self.b.decide(self.t["request"], 1, action, "設定の維持が必要")
        plan = next(j["inspection"] for j in self.status()["jobs"] if j["request"] == self.t["request"])
        entries = [dict(id=c["id"], by="test", **({"criterion": "原本どおりの" + c["title"]}
                   if c["id"].startswith("custom-") else {})) for c in plan["checks"]]
        self.plans[self.t["request"]] = expect(self.b, self.packet(*entries))["inspection"]
        return accepted

    def result(self, key="D03", outcome="pass", **extra):
        return dict({"id": key, "outcome": outcome, "ref": "run-" + key, "by": "test",
                    "note": "確認の結果", "depends": ["shared"]}, **extra)

    def packet(self, *entries):
        return dict(case="sample", space=self.b.scope.space, rev=self.t["rev"],
                    request=self.t["request"], entries=list(entries))

    def observation(self, *entries):
        plan = self.plans[self.t["request"]]
        criteria = {c["id"]: c["criterion"] for c in plan["checks"]}
        records = []
        for row in entries:
            if row["outcome"] != "pass" or "reuse" in row:
                continue
            when = self.observed.setdefault((self.t["request"], json.dumps(row, sort_keys=True)), stamp())
            fields = {k: row[k] for k in ("id", "ref", "by", "outcome", "note")}
            records.append(dict(**fields, observed=when, method="manual", criterion=criteria.get(row["id"])))
        return dict(self.packet(*records), snapshot=plan["snapshot"])

    def evidence(self, data):
        self.receipt.write_text(json.dumps(data), encoding="utf-8")
        return self.receipt

    def record(self, *entries, **extra):
        data = {**self.packet(*entries), **extra}
        record = self.observation(*entries) if self.t["request"] in self.plans else None
        source = self.evidence(record) if record and record["entries"] else None
        return measure(self.b, data, evidence=source)

    def status(self):
        return self.b.status("sample", details=True)

    def blocked(self):
        with self.assertRaises(ValueError):
            self.b.close("sample", self.t["rev"], "complete", "照合した")

    def _short_plan(self):
        self.offer({"ids": ["D03"], "custom": ["日付"]})
        spec = self.packet(dict(id="D03", by="test", method="manual"),
                           dict(id="custom-1", by="test", method="manual", criterion="日付が原本と一致"))
        return spec

    def _short_observation(self):
        answer = self.b.decide(self.t["request"], 1, "accept", "照合", expect_plan=self._short_plan())
        template = answer["observation"]
        self.assertEqual(template["snapshot"], self.status()["jobs"][0]["inspection"]["snapshot"])
        for row in template["entries"]:
            for key in ("ref", "observed", "outcome", "note"):
                self.assertIsNone(row[key])
            row.update(**self.result(row["id"]), observed=stamp())
        return template

    def test_atomic_accept_rolls_back_both_actions_and_has_no_autoretry(self):
        from unittest.mock import patch
        spec = self._short_plan()
        before = self.status()
        invalid = deepcopy(spec)
        invalid["entries"][1]["criterion"] = "日付"
        for bad in (invalid, dict(spec, space="other"), dict(spec, rev=2), dict(spec, case="other"),
                    dict(spec, request="other"), dict(spec, entries=[]), dict(spec, rev=True)):
            with self.subTest(keys=bad.keys()), self.assertRaises(ValueError):
                self.b.decide(self.t["request"], 1, "accept", "照合", expect_plan=bad)
            self.assertEqual(self.status(), before)
        for choice in ("already", "dispute", "defer"):
            with self.assertRaises(ValueError):
                self.b.decide(self.t["request"], 1, choice, "照合", expect_plan=spec)
            self.assertEqual(self.status(), before)
        with patch("ehlib.verification.save", side_effect=OSError("stop")), self.assertRaises(OSError):
            self.b.decide(self.t["request"], 1, "accept", "照合", expect_plan=spec)
        self.assertEqual(self.status(), before)
        self.b.decide(self.t["request"], 1, "accept", "応答喪失", expect_plan=spec)
        after = self.status()
        self.assertEqual([h["action"] for h in after["history"][-2:]], ["accept", "expect"])
        self.assertEqual(after["jobs"][0]["inspection"]["checks"][1]["criterion"], "日付が原本と一致")
        self.assertEqual(after["verification"]["state"], "pending")
        with self.assertRaises(ValueError):
            self.b.decide(self.t["request"], 1, "accept", "再送", expect_plan=spec)
        self.assertEqual(self.status(), after)

    def test_single_input_uses_frozen_plan_one_read_and_legacy_proofs(self):
        from unittest.mock import patch
        from ehlib.contracts import read_data
        source = self.evidence(self._short_observation())
        with patch("ehlib.observations.read_data", wraps=read_data) as reader:
            result = measure(self.b, from_observation=source)
            reader.assert_called_once_with(source)
        self.assertEqual(result["verification"]["state"], "verified")
        self.assertEqual(result["inspection"]["checks"][0]["evidence_source"], "手動観測")
        self.assertEqual(measure(self.b, from_observation=source)["recorded"], [])
        data = json.loads(source.read_text("utf8"))
        for row in data["entries"]:
            row.pop("depends")
        answer = self.packet(self.result(), self.result("custom-1"))
        self.assertEqual(measure(self.b, answer, evidence=self.evidence(data))["recorded"], [])
        self.assertEqual(self.b.close("sample", 1, "complete", "照合済み")["state"], "complete")

    def test_single_input_rejects_stale_mixed_and_self_consistent_wrong_evidence(self):
        doc = self._short_observation()
        invalid = [dict(doc, **{k: "wrong"}) for k in ("space", "case", "request", "snapshot")]
        invalid.extend([dict(doc, rev=2), dict(doc, entries=[]), dict(doc, rev=True),
                        dict(doc, entries=doc["entries"] * 2), dict(doc, unknown=True)])
        for change in (dict(by="other"), dict(ref="x/y"), dict(id="missing"), dict(method="test"),
                       dict(criterion="日付があればよい"), dict(observed="2000-01-01T00:00:00Z"),
                       dict(note=""), dict(extra="no"), dict(reuse="older"), dict(outcome="unknown")):
            data = deepcopy(doc)
            data["entries"][1].update(**change)
            invalid.append(data)
        before = self.status()
        for data in invalid:
            with self.assertRaises(ValueError):
                measure(self.b, from_observation=self.evidence(data))
            self.assertEqual(self.status(), before)
        with self.assertRaises(ValueError):
            measure(self.b, self.packet(self.result()), from_observation=self.evidence(doc))
        with self.assertRaises(ValueError):
            measure(self.b, evidence=self.receipt, from_observation=self.receipt)
        self.b.publish(dict(case="sample", source="parent", rev=1, event="extra",
                            observed=self.doc["observed"], facts=[dict(id="added", kind="observed",
                            ref="added", note="変更あり")]), observation=True)
        with self.assertRaises(ValueError):
            measure(self.b, from_observation=self.receipt)
        self.blocked()

    def test_cli_rejects_mixed_sources_private_text_and_null_plan_without_side_effects(self):
        import os
        import subprocess
        cmd = [sys.executable, "-B", "-X", "utf8", ROOT / "eh.py", "--state", self.b.path,
               "--scope", "demo", "sample"]
        marker = "synthetic-do-not-print"

        def denied(*args):
            before = self.status()
            p = subprocess.run([*cmd, *args], capture_output=True, timeout=30,
                               env=dict(os.environ, CODEX_THREAD_ID="parent"))
            self.assertEqual(p.returncode, 2)
            self.assertFalse(p.stdout)
            self.assertNotIn(marker.encode(), p.stderr)
            self.assertNotIn(str(self.receipt.parent).encode(), p.stderr)
            self.assertNotIn(b"Traceback", p.stderr)
            self.assertEqual(self.status(), before)

        plan = self._short_plan()
        denied("decide", self.t["request"], "1", "accept", "照合", "--expect", self.evidence(None))
        doc = self.b.decide(self.t["request"], 1, "accept", "照合", expect_plan=plan)["observation"]
        for row in doc["entries"]:
            row.update(**self.result(row["id"]), observed=stamp())
        self.evidence(doc)
        denied("measure", self.receipt, "--from-observation", self.receipt)
        denied("measure", "--evidence", self.receipt, "--from-observation", self.receipt)
        doc["entries"][1]["note"] = "api_key=" + marker
        denied("measure", "--from-observation", self.evidence(doc))

    def test_single_input_fail_and_unknown_never_generate_proofs(self):
        data = self._short_observation()
        for row, result in zip(data["entries"], ("unknown", "fail")):
            row.update(outcome=result, observed=None)
        for field, value in (("snapshot", "other"), ("request", "wrong")):
            with self.assertRaises(ValueError):
                measure(self.b, from_observation=self.evidence(dict(data, **{field: value})))
        wrong = deepcopy(data)
        wrong["entries"][1]["criterion"] = "別の条件"
        with self.assertRaises(ValueError):
            measure(self.b, from_observation=self.evidence(wrong))
        status = measure(self.b, from_observation=self.evidence(data))
        self.assertEqual(status["verification"]["counts"], {"unknown": 1, "pass": 0, "fail": 1})
        for row, check in zip(data["entries"], status["inspection"]["checks"]):
            self.assertNotIn("proof", check["result"])
            row.update(observed=stamp(), outcome="pass", after=check["result"]["token"],
                       ref="again-" + row["id"])
        self.assertEqual(measure(self.b, from_observation=self.evidence(data))["verification"]["state"],
                         "verified")

    def test_single_machine_output_is_reported_not_independent_execution(self):
        self.offer({"ids": ["D03"]})
        plan = self.packet(dict(id="D03", by="test", method="test"))
        data = self.b.decide(self.t["request"], 1, "accept", "照合", expect_plan=plan)["observation"]
        output = self.receipt.with_name("reported.txt")
        output.write_bytes(b"synthetic; no process has run")
        row = data["entries"][0]
        row.update(**self.result(), observed=stamp(), artifact=output.name, exit_code=0, sha256="0" * 64)
        with self.assertRaises(ValueError):
            measure(self.b, from_observation=self.evidence(data))
        row["sha256"] = sha256(output.read_bytes()).hexdigest()
        saved = measure(self.b, from_observation=self.evidence(data))
        self.assertEqual(saved["inspection"]["checks"][0]["evidence_source"], "申告された試験出力")
        self.assertNotIn(output.name, json.dumps(self.status()))
        self.assertNotIn("synthetic", json.dumps(self.status()))

    def _unplanned_result(self, outcome):
        selector = {"ids": [], "custom": ["日付", "金額"]}
        self.offer(selector)
        old = self.t["request"]
        self.b.decide(old, 1, "accept", "照合")
        self.record(self.result("custom-1", outcome=outcome, by="reader"))
        late = dict(id="custom-1", by="reader", criterion="日付が空でない")
        free = dict(id="custom-2", by="reader", criterion="合計と一致")
        before = self.status()
        with self.assertRaisesRegex(ValueError, "結果"):
            expect(self.b, self.packet(free, late))
        self.assertEqual(self.status(), before)
        with self.assertRaises(ValueError):
            expect(self.b, self.packet(late))
        self.assertEqual(expect(self.b, self.packet(free))["recorded"], ["custom-2"])
        self.assertEqual(self.status()["verification"]["unplanned_results"], 1)
        from ehlib.status_line import status_line
        self.assertIn("次版", status_line(self.status()))
        self.blocked()
        self.revise()
        self.accept(selector)
        self.record(self.result("custom-1", ref="new-date"), self.result("custom-2", ref="new-sum"))
        self.blocked()
        with self.assertRaisesRegex(ValueError, "custom-1"):
            self.b.reconcile(old, self.t["request"], "再検査")
        reasons = {key: dict(reason="未確定の条件を新しい票で固定して再実測", replacement=key)
                   for key in ("custom-1", "custom-2")}
        self.b.reconcile(old, self.t["request"], "再検査", exceptions=reasons)
        self.assertEqual(self.b.close("sample", 2, "complete", "検査済み")["state"], "complete")
        original = next(j for j in self.status()["jobs"] if j["request"] == old)
        self.assertEqual(original["exceptions"], reasons)

    def test_first_expect_after_fail_is_too_late(self):
        self._unplanned_result("fail")

    def test_first_expect_after_unknown_is_too_late(self):
        self._unplanned_result("unknown")

    def test_accepted_standard_observer_is_frozen_after_negative(self):
        self.offer({"ids": ["D03"]})
        self.b.decide(self.t["request"], 1, "accept", "確認")
        prior = self.record(self.result(outcome="fail", by="reader"))
        with self.assertRaises(ValueError):
            expect(self.b, self.packet(dict(id="D03", by="other", method="manual")))
        self.plans[self.t["request"]] = prior["inspection"]
        token = prior["inspection"]["checks"][0]["result"]["token"]
        self.record(self.result(by="reader", ref="retry", after=token))

    def test_retry_preserves_the_approved_plan_and_its_time(self):
        self.accept({"ids": [], "custom": ["日付"]})
        plan = self.plans[self.t["request"]]
        row = dict(id="custom-1", by="test", criterion=plan["checks"][0]["criterion"])
        attempt = self.record(self.result("custom-1", outcome="fail"))
        before = self.status()
        self.assertEqual(expect(self.b, self.packet(row))["recorded"], [])
        self.assertEqual(self.status(), before)
        for change in (dict(by="new"), dict(criterion="何かあれば合格"), dict(method="test")):
            with self.assertRaises(ValueError):
                expect(self.b, self.packet({**row, **change}))
        token = attempt["inspection"]["checks"][0]["result"]["token"]
        self.assertEqual(self.record(self.result("custom-1", ref="fresh", after=token))
                         ["verification"]["state"], "verified")

    def test_muse_missing_record_mismatched_by_and_unbound_custom(self):
        self.offer({"ids": [], "custom": ["項目"]})
        self.b.decide(self.t["request"], 1, "accept", "承認")
        row = self.result("custom-1", by="another", ref="missing-ref", note="x")
        with self.assertRaisesRegex(ValueError, "実測者"):
            measure(self.b, self.packet(row))
        with self.assertRaisesRegex(ValueError, "観測記録"):
            measure(self.b, self.packet(dict(row, by="reader")))
        before = self.status()["jobs"][0]["inspection"]
        self.plans[self.t["request"]] = before
        original = self.observation(dict(row, by="reader"))
        original["entries"][0]["criterion"] = "後からの条件"
        with self.assertRaisesRegex(ValueError, "合格条件"):
            measure(self.b, self.packet(dict(row, by="reader")), evidence=self.evidence(original))
        item = dict(id="custom-1", by="another", criterion="記載日が原本と一致", method="manual")
        for invalid in (dict(item, criterion=""), dict(item, criterion=" 項目 "),
                        dict(item, method="free"), dict(item, by=""), dict(item, id="D03")):
            with self.subTest(item=invalid), self.assertRaises(ValueError):
                expect(self.b, self.packet(invalid))
        packet = self.packet(item)
        plan = expect(self.b, packet)
        self.assertEqual(expect(self.b, packet)["recorded"], [])
        for changed in (dict(item, by="other"), dict(item, criterion="日付があればよい")):
            with self.assertRaises(ValueError):
                expect(self.b, self.packet(changed))
        self.plans[self.t["request"]] = plan["inspection"]
        with self.assertRaises(ValueError):
            measure(self.b, self.packet(row), evidence=self.receipt.with_name("absent.json"))
        self.blocked()
        actual = self.result("custom-1", by="another", ref="reading-1", note="原本と表紙はともに12月24日")
        self.assertEqual(self.record(actual)["verification"]["state"], "verified")
        self.assertEqual(self.b.close("sample", 1, "complete", "照合済み")["state"], "complete")

    def test_observations_are_bound_to_scope_plan_observer_and_value(self):
        self.accept()
        rows = self.result(), self.result("D05")
        good = self.observation(*rows)
        bad = [dict(good, **{k: "other"}) for k in ("case", "space", "request", "snapshot")]
        bad.extend([dict(good, rev=True), dict(good, rev=2), dict(good, entries=good["entries"][1:]),
                    dict(good, entries=good["entries"] * 2)])
        for name, value in (("by", "someone"), ("id", "D02"), ("ref", "another"),
                            ("outcome", "fail"), ("criterion", "other"), ("note", "other"),
                            ("observed", "2099-10-10T10:10:10Z"), ("observed", "2000-01-01T00:00:00Z"),
                            ("artifact", "unexpected"), ("method", "other")):
            wrong = deepcopy(good)
            wrong["entries"][-1][name] = value
            bad.append(wrong)
        for value in bad:
            with self.subTest(record=value), self.assertRaises(ValueError):
                measure(self.b, self.packet(*rows), evidence=self.evidence(value))
        with self.assertRaises(ValueError):
            measure(self.b, self.packet(*rows[:1]), evidence=self.evidence(good))
        self.receipt.write_text('{"case": "target", "case": "sample"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "同名"):
            measure(self.b, self.packet(*rows), evidence=self.receipt)
        self.assertEqual(self.status()["verification"]["counts"]["pass"], 0)
        self.assertEqual(self.record(*rows)["verification"]["state"], "verified")

    def test_machine_run_needs_real_matching_output_and_zero_exit(self):
        self.offer({"ids": ["D03"]})
        self.b.decide(self.t["request"], 1, "accept", "実行")
        item = dict(id="D03", by="runner", method="test")
        self.plans[self.t["request"]] = expect(self.b, self.packet(item))["inspection"]
        row = self.result(by="runner", note="二件の試験が成功")
        packet = self.packet(row)
        actual = self.observation(row)
        with self.assertRaises(ValueError):
            measure(self.b, packet, evidence=self.evidence(actual))
        file = self.receipt.with_name("unit-result.txt")
        output = b"2 passed\n"
        actual["entries"][0].update(method="test", artifact=file.name, exit_code=0,
                                    sha256=sha256(output).hexdigest())
        with self.assertRaisesRegex(ValueError, "出力"):
            measure(self.b, packet, evidence=self.evidence(actual))
        for body in (b"", b"2 failures\n"):
            file.write_bytes(body)
            with self.assertRaises(ValueError):
                measure(self.b, packet, evidence=self.receipt)
        file.write_bytes(output)
        for bad in (dict(exit_code=1), dict(exit_code=False), dict(artifact="../unit-result.txt"),
                    dict(artifact=self.receipt.name), dict(artifact="unit-result.txt:stream")):
            wrong = deepcopy(actual)
            wrong["entries"][0].update(**bad)
            with self.assertRaises(ValueError):
                measure(self.b, packet, evidence=self.evidence(wrong))
        self.blocked()
        state = measure(self.b, packet, evidence=self.evidence(actual))
        proof = state["inspection"]["checks"][0]["result"]["proof"]
        self.assertEqual(proof["sha256"], sha256(output).hexdigest())
        self.assertEqual(measure(self.b, packet, evidence=self.receipt)["recorded"], [])
        self.assertNotIn(file.name, json.dumps(self.status()))
        self.assertNotIn(str(file.parent), json.dumps(self.status()))
        self.assertEqual(self.status()["verification"]["state"], "verified")

    def test_unmeasured_review_ticket_rejects_observations_before_acceptance(self):
        self.offer({"ids": ["D03"]})
        self.b.decide(self.t["request"], 1, "already", "旧版")
        with transaction(self.b.path) as con:
            key, raw = con.execute("SELECT id, data FROM cases").fetchone()
            case = json.loads(raw)
            case["binding"]["contract"] = 4
            job = case["jobs"][self.t["request"]]
            job["inspection"].pop("accepted_at")
            con.execute("UPDATE cases SET data=? WHERE id=?", (json.dumps(case), key))
        plan = self.status()["jobs"][0]["inspection"]
        self.assertEqual(plan["checks"][0]["since"], job["messages"][-1]["at"])
        self.plans[self.t["request"]] = plan
        row = self.result(by="reader")
        old = self.observation(row)
        old["entries"][0]["observed"] = "2000-01-01T00:00:00Z"
        with self.assertRaisesRegex(ValueError, "観測時刻"):
            measure(self.b, self.packet(row), evidence=self.evidence(old))
        self.blocked()
        self.assertEqual(self.record(row)["verification"]["state"], "verified")

    def test_failure_cannot_be_cleared_by_an_older_observation_or_late_relabel(self):
        self.accept({"ids": ["D03"]})
        first = self.record(self.result(outcome="fail"))
        token = first["inspection"]["checks"][0]["result"]["token"]
        row = self.result(ref="later", after=token)
        old = self.observation(row)
        old["entries"][0]["observed"] = first["inspection"]["checks"][0]["since"]
        with self.assertRaisesRegex(ValueError, "直近"):
            measure(self.b, self.packet(row), evidence=self.evidence(old))
        self.blocked()
        self.record(row)
        old = self.t["request"]
        self.revise()
        self.accept({"ids": ["D03"]})
        with self.assertRaisesRegex(ValueError, "実測者"):
            self.record(self.result(ref="later", by="changed", reuse=old))
        self.assertEqual(self.record(self.result(ref="later", reuse=old))["verification"]["state"], "verified")

    def test_custom_condition_change_invalidates_reuse_and_retest(self):
        selector = {"ids": [], "custom": ["日付"]}
        self.accept(selector)
        old = self.t["request"]
        self.record(self.result("custom-1"))
        self.revise(retest=["custom-1"])
        self.offer(selector)
        self.b.decide(self.t["request"], 1, "accept", "別の条件")
        alt = dict(id="custom-1", by="test", criterion="日付の欄が空白でない")
        self.plans[self.t["request"]] = expect(self.b, self.packet(alt))["inspection"]
        with self.assertRaises(ValueError):
            self.record(self.result("custom-1", reuse=old))
        self.record(self.result("custom-1", ref="only-nonempty"))
        self.assertEqual(self.status()["verification"]["missing_retests"], ["custom-1"])
        self.blocked()
        self.t = self.get(2, "observer")
        self.accept(selector)
        self.record(self.result("custom-1", ref="from-original"))
        self.assertEqual(self.b.close("sample", 2, "complete", "原本と照合")["state"], "complete")

    def test_accept_is_not_pass(self):
        self.assertEqual(self.status()["verification"]["state"], "unplanned")
        self.assertEqual(self.accept(action="already")["state"], "verifying")
        self.assertEqual(self.status()["verification"]["counts"]["unknown"], 2)
        self.blocked()
        one = self.record(self.result())
        self.assertEqual(one["state"], "verifying")
        self.assertEqual(self.record(self.result())["recorded"], [])
        self.blocked()
        two = self.record(self.result("D05"))
        self.assertEqual(two["state"], "already")
        self.assertEqual(self.status()["verification"]["state"], "verified")
        self.assertTrue(self.status()["jobs"][0]["measured"])
        self.assertEqual(self.b.close("sample", 1, "complete", "実測済み")["state"], "complete")
        with self.assertRaises(ValueError):
            self.record(self.result())

    def test_atomic_batch_and_omissions(self):
        self.accept({"ids": ["D03", "D05"], "omit": {"D05": "実画面は別検査"}, "custom": ["見出し"]})
        for bad in (self.result("D05"), self.result("D03"), self.result("custom-1", depends=[]),
                    self.result("custom-1", depends=["brief-request"]), self.result("custom-1", ref=""),
                    self.result("custom-1", outcome="ok"), self.result("custom-1", depends=["missing"])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.record(self.result(), bad)
        self.assertEqual(self.status()["verification"]["counts"]["pass"], 0)
        self.record(self.result(), self.result("custom-1"))
        self.assertEqual(self.status()["verification"]["state"], "verified")

    def test_unknown_fail_retry_and_stale_writer(self):
        self.accept()
        row = self.record(self.result(outcome="fail"), self.result("D05", outcome="unknown"))
        self.assertEqual(row["verification"]["state"], "failed")
        self.blocked()
        a, b = (item["result"]["token"] for item in row["inspection"]["checks"])
        with self.assertRaises(ValueError):
            self.record(self.result(after=a))
        with self.assertRaises(ValueError):
            self.record(self.result(after=b, ref="fresh"))
        ok = self.record(self.result(after=a, ref="fresh"))
        self.assertEqual(ok["verification"]["state"], "pending")
        self.blocked()
        with self.assertRaises(ValueError):
            self.record(self.result(after=a, ref="stale"))
        self.record(self.result("D05", after=b, ref="new"))
        self.assertEqual(self.status()["verification"]["state"], "verified")
        token = ok["inspection"]["checks"][0]["result"]["token"]
        self.record(self.result(outcome="fail", ref="later", after=token))
        self.blocked()

    def test_unselected_scope_and_ticket(self):
        with self.assertRaises(ValueError):
            self.record(self.result())
        self.accept()
        for override in (dict(request="other"), dict(case="other"), dict(space="other"), dict(rev=2)):
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.record(self.result(), **override)
        self.assertEqual(self.status()["verification"]["counts"]["pass"], 0)

    def test_no_skip_no_delay_no_empty_revised_plan(self):
        for selection, when in (({"ids": [], "skip": "不要"}, "now"),
                                ({"ids": ["D03"]}, "later"), ({"ids": ["D05"]}, "none")):
            with self.assertRaises(ValueError):
                self.offer(selection, when)
        self.offer()
        self.b.decide(self.t["request"], 1, "dispute", "確認方法の見直し")
        with self.assertRaises(ValueError):
            self.b.respond(dict(**self.t, round=1, action="revise", reason="再検討",
                                basis=["shared"], proposal="未実施", unknowns="未確認",
                                selection={"ids": [], "skip": "省略"}))

    def test_withdrawing_a_suggestion_does_not_replace_checks(self):
        self.offer()
        self.b.decide(self.t["request"], 1, "dispute", "難点")
        self.b.respond(dict(**self.t, round=1, action="withdraw", reason="別の検査が必要",
                            basis=["shared"]))
        self.blocked()
        with self.assertRaises(ValueError):
            self.revise(signals=["gap"], reduced_because="単純")
        self.t = self.get(worker="second")
        self.accept()
        self.record(self.result(), self.result("D05"))
        self.revise_knowledge_only()

    def revise_knowledge_only(self):
        direct(self.b, dict(self.doc, event="reduced", rev=2, signals=["gap"],
                            reduced_because="維持の確認済み"))
        self.assertIsNone(self.status()["verification"])

    def test_prior_requires_retest_with_no_unjustified_reuse(self):
        self.accept()
        self.record(self.result(), self.result("D05", depends=["other"]))
        old = self.t["request"]
        self.revise(signals=["prior"], retest=["D03"])
        self.accept({"ids": ["D05"]})
        self.record(self.result("D05", depends=["other"], reuse=old))
        self.assertEqual(self.status()["verification"]["missing_retests"], ["D03"])
        self.t = self.get(2, "extra")
        self.accept({"ids": ["D03"]})
        with self.assertRaises(ValueError):
            self.record(self.result(reuse=old))
        self.record(self.result(ref="fresh"))
        self.assertEqual(self.status()["verification"]["state"], "verified")
        self.blocked()  # The independent audit is still missing.

    def test_prior_unknown_scope_fresh_measurement_required(self):
        self.accept()
        self.record(self.result(), self.result("D05"))
        old = self.t["request"]
        self.revise(signals=["prior"])
        self.accept()
        with self.assertRaises(ValueError):
            self.record(self.result(reuse=old))

    def test_shared_input_correction_rechecks_two_keeps_one(self):
        selection = {"ids": ["D03", "D05"], "custom": ["見出しの確認"]}
        self.accept(selection)
        self.record(self.result(), self.result("D05"), self.result("custom-1", depends=["other"]))
        old = self.t["request"]
        corrected = deepcopy(self.doc["facts"])
        corrected[0]["note"] = "実際は三行"
        with self.assertRaises(ValueError):
            self.b.publish(dict(case="sample", source="parent", rev=1, event="overwrite",
                                observed=self.doc["observed"], facts=corrected[:1]), observation=True)
        self.revise(facts=corrected)
        self.accept(selection)
        for key in ("D03", "D05"):
            with self.assertRaises(ValueError):
                self.record(self.result(key, reuse=old))
        self.record(self.result("custom-1", depends=["other"], reuse=old))
        self.assertEqual(self.status()["verification"]["counts"]["unknown"], 2)
        self.blocked()
        self.record(self.result(ref="new-input"), self.result("D05", ref="new-input"))
        self.assertEqual(self.b.close("sample", 2, "complete", "訂正分の確認済み")["state"], "complete")

    def test_a_passing_peer_cannot_cover_a_failure(self):
        self.accept()
        self.record(self.result(), self.result("D05", depends=["other"]))
        first = self.t["request"]
        self.t = self.get(worker="peer")
        self.accept({"ids": ["D03"]})
        self.record(self.result(outcome="fail", ref="broken"))
        second = self.t["request"]
        self.revise()
        self.accept()
        for trial in (self.result(reuse=first), self.result(), self.result(ref="broken")):
            with self.assertRaises(ValueError):
                self.record(trial)
        self.record(self.result("D05", depends=["other"], reuse=first))
        self.record(self.result(ref="fresh-result"))
        self.blocked()
        self.b.reconcile(second, self.t["request"], "現版で新しく測定")
        self.assertEqual(self.b.close("sample", 2, "complete", "照合した")["state"], "complete")

    def test_new_revision_cannot_drop_unselected_retest(self):
        self.accept({"ids": ["D03"]})
        self.record(self.result())
        self.revise(retest=["D05"])
        self.accept({"ids": ["D03"]})
        self.record(self.result(ref="second"))
        self.blocked()
        v3 = dict(self.doc, event="third", rev=3)
        for changes in ({}, {"reduced_because": "軽微"}, {"retest": ["D03"]},
                        {"retire_retests": {"D03": "別件"}}, {"retire_retests": {"D05": ""}}):
            with self.assertRaises(ValueError):
                direct(self.b, {**v3, **changes})
        direct(self.b, dict(v3, retest=["D05"]))
        self.assertEqual(self.status()["verification"]["missing_retests"], ["D05"])
        direct(self.b, dict(self.doc, event="fourth", rev=4,
                            retire_retests={"D05": "対象機能を今回の範囲から外した"}))
        self.assertEqual(self.status()["verification"]["missing_retests"], [])
        self.assertEqual(self.status()["verification"]["state"], "unplanned")

    def test_no_chained_reuse_or_relabeling(self):
        self.accept({"ids": ["D03"]})
        self.record(self.result())
        first = self.t["request"]
        self.revise()
        self.accept({"ids": ["D03"]})
        self.record(self.result(reuse=first))
        second = self.t["request"]
        direct(self.b, dict(self.doc, event="third", rev=3))
        self.t = self.get(3)
        self.accept({"ids": ["D03"]})
        for trial in (self.result(reuse=second), self.result(reuse=first), self.result()):
            with self.assertRaises(ValueError):
                self.record(trial)
        self.blocked()
        self.record(self.result(ref="third-run"))
        self.assertEqual(self.status()["verification"]["state"], "verified")

    def test_request_changed_even_if_reference_unchanged(self):
        self.accept()
        self.record(self.result(), self.result("D05"))
        old = self.t["request"]
        self.revise(request="一覧を追加")
        self.accept()
        with self.assertRaises(ValueError):
            self.record(self.result(reuse=old))
        with self.assertRaises(ValueError):
            self.record(self.result(), request=old, rev=1)

    def test_comparison_endpoints_are_evidence_not_labels(self):
        for changes in ({}, {"before": "別原稿"}, {"after": "試作C"},
                        {"target": "別対象"}, {"env": "スマホ"}, {"change": "範囲を変更"}):
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as folder:
                self.b = Board(Path(folder) / "case", scope=self.b.scope)
                self.doc.update(before="原稿A", after="試作B")
                direct(self.b, self.doc)
                self.t = self.get()
                self.accept({"ids": ["113"]})
                self.record(self.result("113"))
                first = self.t["request"]
                self.revise(**changes)
                self.accept({"ids": ["113"]})
                if changes:
                    with self.assertRaisesRegex(ValueError, "検査条件"):
                        self.record(self.result("113", reuse=first))
                    self.blocked()
                    self.record(self.result("113", ref="checked-again"))
                else:
                    self.record(self.result("113", reuse=first))
                self.assertEqual(self.b.close("sample", 2, "complete", "両端を照合")["state"], "complete")

    def test_reference_cannot_return_after_failure_or_new_ticket(self):
        self.accept({"ids": ["D03"]})
        a = self.result(ref="A")
        token = self.record(a)["inspection"]["checks"][0]["result"]["token"]
        self.assertEqual(self.record(a)["recorded"], [])
        b = self.result(outcome="fail", ref="B", after=token)
        failed = self.record(b)
        prev = failed["inspection"]["checks"][0]["result"]["token"]
        self.assertEqual(self.record(b)["recorded"], [])
        with self.assertRaisesRegex(ValueError, "根拠番号"):
            self.record(self.result(ref="A", after=prev))
        self.assertEqual(self.status()["verification"]["state"], "failed")
        self.blocked()
        self.record(self.result(ref="C", after=prev))
        self.assertEqual(self.b.close("sample", 1, "complete", "新しい実測")["state"], "complete")

    def test_observation_cannot_refresh_a_failed_reference(self):
        self.accept({"ids": ["D03"]})
        old = self.t["request"]
        self.record(self.result(outcome="fail", ref="A"))
        self.b.publish(dict(case="sample", source="parent", rev=1, event="extra",
                            observed=self.doc["observed"], facts=[dict(id="extra", kind="observed",
                            ref="info", note="補足を追加")]), observation=True)
        self.t = self.get(worker="second")
        self.accept({"ids": ["D03", "D05"]}, basis=["shared", "extra"])
        with self.assertRaisesRegex(ValueError, "根拠番号"):
            self.record(self.result("D05", ref="shared-log"), self.result(ref="A"))
        self.assertEqual(self.status()["verification"]["counts"]["pass"], 0)
        self.blocked()
        # One report may contain observations of two separate checks.
        self.record(self.result(ref="shared-log"), self.result("D05", ref="shared-log"))
        self.blocked()
        self.b.reconcile(old, self.t["request"], "補足を含めて再確認")
        self.assertEqual(self.b.close("sample", 1, "complete", "照合完了")["state"], "complete")

    def test_reordered_custom_uses_only_an_explicit_unique_predecessor(self):
        self.accept({"ids": [], "custom": ["日付", "金額"]})
        old = self.t["request"]
        first = self.record(self.result("custom-1", ref="date"), self.result("custom-2", ref="amount"))
        self.revise()
        self.accept({"ids": [], "custom": ["金額", "日付"]})
        self.assertNotIn("reuse_options", self.status()["jobs"][-1])
        details = self.b.status("sample", details=True, reuse=True)
        current = next(j for j in details["jobs"] if j["current"])
        self.assertEqual({(x["id"], x["source_id"], x["ref"]) for x in current["reuse_options"]},
                         {("custom-1", "custom-2", "amount"), ("custom-2", "custom-1", "date")})
        self.assertEqual(details["verification"]["counts"]["unknown"], 2)
        with self.assertRaises(ValueError):
            self.record(self.result("custom-1", ref="date", reuse=old))
        reused = self.record(self.result("custom-1", ref="amount", reuse=old))
        self.assertEqual(reused["inspection"]["checks"][0]["result"]["proof"],
                         first["inspection"]["checks"][1]["result"]["proof"])
        self.assertEqual(reused["verification"]["counts"]["unknown"], 1)
        self.blocked()
        second = self.t["request"]
        self.record(self.result("custom-2", ref="date", reuse=old))
        direct(self.b, dict(self.doc, rev=3, event="third"))
        self.t = self.get(3)
        self.accept({"ids": [], "custom": ["日付", "金額"]})
        for predecessor in (old, second):
            with self.assertRaises(ValueError):
                self.record(self.result("custom-1", ref="date", reuse=predecessor))
        self.blocked()

    def test_reordered_custom_requires_same_criterion_inputs_observer_and_method(self):
        self.accept({"ids": [], "custom": ["日付", "金額", "行数"]})
        old = self.t["request"]
        self.record(self.result("custom-1", ref="date"), self.result("custom-2", ref="amount"),
                    self.result("custom-3", ref="rows"))
        self.revise()
        self.offer({"ids": [], "custom": ["行数", "日付", "金額"]})
        self.b.decide(self.t["request"], 1, "accept", "確認")
        specs = [dict(id="custom-1", by="test", criterion="原本どおりの行数", method="test"),
                 dict(id="custom-2", by="test", criterion="日付は当月"),
                 dict(id="custom-3", by="test", criterion="原本どおりの金額")]
        plan = expect(self.b, self.packet(*specs))
        self.plans[self.t["request"]] = plan["inspection"]
        for key, ref, extra in (("custom-1", "rows", {}), ("custom-2", "date", {}),
                                ("custom-3", "amount", {"by": "other"}),
                                ("custom-3", "amount", {"depends": ["other"]})):
            with self.assertRaises(ValueError):
                self.record(self.result(key, ref=ref, reuse=old, **extra))
        state = self.record(self.result("custom-3", ref="amount", reuse=old))
        self.assertEqual(state["verification"]["counts"]["unknown"], 2)

    def test_ambiguous_or_late_old_plan_blocks_reuse_even_when_slot_is_unchanged(self):
        self.accept({"ids": [], "custom": ["日付"]})
        old = self.t["request"]
        self.record(self.result("custom-1", ref="date"))
        self.revise()
        self.accept({"ids": [], "custom": ["日付"]})
        for side in (old, self.t["request"], "late"):
            with transaction(self.b.path) as con:
                key, raw = con.execute("SELECT id, data FROM cases").fetchone()
                case = json.loads(raw)
                self.assertEqual(case["binding"]["contract"], 5)
                for job in case["jobs"].values():
                    checks = job["inspection"]["checks"]
                    checks.pop("custom-2", None)
                    if job["request"] == side:
                        checks["custom-2"] = deepcopy(checks["custom-1"])
                    if side == "late" and job["request"] == old:
                        checks["custom-1"]["since"] = stamp()
                con.execute("UPDATE cases SET data=? WHERE id=?", (json.dumps(case), key))
            with self.assertRaises(ValueError):
                self.record(self.result("custom-1", ref="date", reuse=old))
            self.assertEqual(self.status()["verification"]["counts"]["pass"], 0)

    def test_closed_legacy_late_condition_is_visible_without_reopening(self):
        self.accept({"ids": [], "custom": ["日付"]})
        bad = self.record(self.result("custom-1", outcome="fail", ref="first"))
        token = bad["inspection"]["checks"][0]["result"]["token"]
        passed = self.record(self.result("custom-1", ref="second", after=token))
        self.b.close("sample", 1, "complete", "完了済み")
        with transaction(self.b.path) as con:
            key, raw = con.execute("SELECT id, data FROM cases").fetchone()
            case = json.loads(raw)
            case["jobs"][self.t["request"]]["inspection"]["checks"]["custom-1"]["since"] = (
                passed["inspection"]["checks"][0]["result"]["proof"]["observed"])
            con.execute("UPDATE cases SET data=? WHERE id=?", (json.dumps(case), key))
        view = self.status()
        self.assertEqual(view["state"], "complete")
        self.assertEqual(view["jobs"][0]["inspection"]["checks"][0]["plan_order"], "late")

    def test_retest_follows_the_original_definition_through_reorder_and_carry(self):
        date, font = "日付を原本と照合する", "フォントサイズを確認する"
        self.accept({"ids": [], "custom": [date]})
        self.record(self.result("custom-1", ref="date1"))
        self.revise(retest=["custom-1"])
        self.accept({"ids": [], "custom": [font]})
        self.record(self.result("custom-1", ref="font2"))
        self.assertEqual(self.status()["verification"]["missing_retests"], ["custom-1"])
        self.blocked()
        with self.assertRaisesRegex(ValueError, "再検査"):
            direct(self.b, dict(self.doc, event="third", rev=3))
        direct(self.b, dict(self.doc, event="third", rev=3, retest=["custom-1"]))
        self.t = self.get(3)
        self.accept({"ids": [], "custom": [font]})
        self.record(self.result("custom-1", ref="font3"))
        self.assertEqual(self.status()["verification"]["missing_retests"], ["custom-1"])
        self.blocked()
        self.t = self.get(3, "second")
        self.accept({"ids": [], "custom": [font, date]})
        self.record(self.result("custom-1", ref="font-peer"))
        self.blocked()
        self.record(self.result("custom-2", ref="date3"))
        self.assertEqual(self.b.close("sample", 3, "complete", "日付を再測定")["state"], "complete")

    def test_moved_definition_still_requires_new_evidence(self):
        self.accept({"ids": [], "custom": ["日付", "余白"]})
        self.record(self.result("custom-1", ref="date"), self.result("custom-2", ref="margin"))
        self.t = self.get(worker="peer")
        self.accept({"ids": [], "custom": ["色", "日付"]})
        with self.assertRaisesRegex(ValueError, "根拠番号"):
            self.record(self.result("custom-2", ref="date"))
        peer = self.t["request"]
        state = self.record(self.result("custom-1", ref="color"),
                            self.result("custom-2", ref="peer-date"))
        stable = state["inspection"]["checks"][1]["retest_id"]
        with self.assertRaisesRegex(ValueError, "定義"):
            self.revise(retest=["custom-1"])
        self.revise(retest=[stable])
        self.accept({"ids": [], "custom": ["色", "日付"]})
        self.record(self.result("custom-1", ref="color", reuse=peer))
        with self.assertRaisesRegex(ValueError, "再実施"):
            self.record(self.result("custom-2", ref="peer-date", reuse=peer))
        self.blocked()
        self.record(self.result("custom-2", ref="new-date"))
        self.assertEqual(self.status()["verification"]["state"], "verified")

    def test_unknown_custom_retest_cannot_accept_a_new_meaning(self):
        self.accept({"ids": ["D03"]})
        self.record(self.result())
        with self.assertRaisesRegex(ValueError, "定義"):
            self.revise(retest=["custom-1"])
        self.assertEqual(self.status()["rev"], 1)

    def test_full_batch_of_stable_ids_can_be_retested_after_reorder(self):
        titles = [f"日付欄 {i} の照合" for i in range(128)]
        self.accept({"ids": [], "custom": titles})
        first = self.record(*(self.result(f"custom-{i}") for i in range(1, 129)))
        keys = [c["retest_id"] for c in first["inspection"]["checks"]]
        self.revise(retest=keys)
        self.assertEqual(self.status()["verification"]["missing_retests"], sorted(keys))
        self.accept({"ids": [], "custom": titles[::-1]})
        self.record(*(self.result(f"custom-{i}", ref=f"next-{i}") for i in range(1, 129)))
        self.assertEqual(self.b.close("sample", 2, "complete", "全件を照合")["state"], "complete")

    def test_failed_custom_check_can_move_without_becoming_an_exception(self):
        self.accept({"ids": [], "custom": ["日付"]})
        old = self.t["request"]
        self.record(self.result("custom-1", outcome="fail", ref="date"))
        self.revise(retest=["custom-1"])
        self.accept({"ids": [], "custom": ["フォント", "日付"]})
        self.record(self.result("custom-1", ref="font"), self.result("custom-2", ref="date2"))
        self.blocked()
        self.b.reconcile(old, self.t["request"], "移動した日付欄を再実測")
        self.assertEqual(self.b.close("sample", 2, "complete", "検査済み")["state"], "complete")

    def test_unregistered_custom_conditions_need_individual_reasons(self):
        selector = {"ids": ["D03"], "custom": ["日付", "金額", "住所"]}
        self.offer(selector)
        old = self.t["request"]
        self.b.decide(old, 1, "accept", "原本との一致を確認")
        self.record(self.result("custom-2", outcome="unknown", by="reader"),
                    self.result("custom-3", outcome="fail", by="reader"))
        self.revise()
        self.offer(selector)
        new = self.t["request"]
        self.b.decide(new, 1, "accept", "入力の有無を確認")
        entries = [dict(id="D03", by="test")] + [
            dict(id=f"custom-{i}", by="test", criterion=title + "が空欄でない")
            for i, title in enumerate(selector["custom"], 1)]
        self.plans[new] = expect(self.b, self.packet(*entries))["inspection"]
        self.record(*(self.result(e["id"], ref="fresh-" + e["id"]) for e in entries))
        reasons = {}
        for i, title in enumerate(selector["custom"], 1):
            key = f"custom-{i}"
            with self.assertRaisesRegex(ValueError, key):
                self.b.reconcile(old, new, "入力を確認", exceptions=reasons)
            self.assertIn(old, self.status()["unresolved"])
            self.blocked()
            reasons[key] = dict(replacement=key, reason=title + "は入力の有無だけを対象に変更")
        self.b.reconcile(old, new, "変更範囲を確認", exceptions=reasons)
        self.assertEqual(self.b.close("sample", 2, "complete", "照合済み")["state"], "complete")

    def test_one_pass_only_resolves_the_matching_custom_ticket(self):
        selector = {"ids": [], "custom": ["日付"]}
        self.accept(selector)
        matching = self.t["request"]
        self.t = self.get(worker="peer")
        self.offer(selector)
        other = self.t["request"]
        self.b.decide(other, 1, "accept", "別の条件も確認")
        expect(self.b, self.packet(dict(id="custom-1", by="test", criterion="日付が当月内")))
        self.revise()
        self.accept(selector)
        self.record(self.result("custom-1", ref="original-date"))
        new = self.t["request"]
        self.b.reconcile(matching, new, "原本どおりの日付を確認")
        with self.assertRaisesRegex(ValueError, "custom-1"):
            self.b.reconcile(other, new, "同じ項目名")
        self.assertEqual(self.status()["unresolved"], [other])
        self.blocked()
        self.b.reconcile(other, new, "対象を変更",
                         exceptions={"custom-1": {"reason": "前月分も対象になった"}})
        self.assertEqual(self.b.close("sample", 2, "complete", "照合済み")["state"], "complete")

    def test_changed_custom_condition_needs_reason_after_migration(self):
        selector = {"ids": [], "custom": ["日付"]}
        self.accept(selector)
        old = self.t["request"]
        self.record(self.result("custom-1", outcome="fail"))
        self.emulate_missing_binding()
        self.revise()
        self.offer(selector)
        new = self.t["request"]
        self.b.decide(new, 1, "accept", "入力を確認")
        entry = dict(id="custom-1", by="test", criterion="日付が空欄でない")
        self.plans[new] = expect(self.b, self.packet(entry))["inspection"]
        self.record(self.result("custom-1", ref="nonempty"))
        with self.assertRaisesRegex(ValueError, "custom-1"):
            self.b.reconcile(old, new, "日付を確認")
        self.blocked()
        self.b.reconcile(old, new, "対象を変更",
                         exceptions={"custom-1": {"reason": "原本との照合は対象外になった"}})
        self.assertEqual(self.b.close("sample", 2, "complete", "照合済み")["state"], "complete")

    def test_different_custom_definitions_can_share_one_report(self):
        for worker, title in (("reader", "日付"), ("peer", "フォント")):
            self.t = self.get(worker=worker)
            self.accept({"ids": [], "custom": [title]})
            self.record(self.result("custom-1", ref="same-report"))
        self.assertEqual(self.status()["verification"]["counts"]["pass"], 2)
        self.assertEqual(self.b.close("sample", 1, "complete", "別項目")["state"], "complete")

    def emulate_missing_binding(self, change=None):
        with transaction(self.b.path) as con:
            key, raw = con.execute("SELECT id, data FROM cases").fetchone()
            case = json.loads(raw)
            self.assertEqual(case["binding"]["contract"], 5)
            case["binding"]["contract"] = 3
            case["current"].pop("retest_definitions", None)
            for job in case["jobs"].values():
                if "inspection" in job:
                    job["inspection"]["context"] = "old-context"
            if change:
                change(case)
            con.execute("UPDATE cases SET data=? WHERE id=?", (json.dumps(case), key))

    def legacy_reuse(self):
        self.accept({"ids": ["113"]})
        self.record(self.result("113"))
        old = self.t["request"]
        self.revise()
        self.accept({"ids": ["113"]})
        data = self.record(self.result("113", reuse=old))
        token = data["inspection"]["checks"][0]["result"]["token"]
        self.emulate_missing_binding()
        return token

    def test_existing_legacy_reuse_requires_remeasurement_before_close(self):
        token = self.legacy_reuse()
        snapshot = (self.b.path / "exchange.sqlite3").read_bytes()
        self.assertEqual(self.status()["verification"]["remeasure"],
                         [{"id": "113", "request": self.t["request"]}])
        current = next(j for j in self.status()["jobs"] if j["current"])
        self.assertFalse(current["measured"])
        self.blocked()
        self.assertEqual(snapshot, (self.b.path / "exchange.sqlite3").read_bytes())
        self.record(self.result("113", ref="both-endpoints", after=token))
        self.assertEqual(self.status()["verification"]["remeasure"], [])
        self.assertEqual(self.b.close("sample", 2, "complete", "両端を再測定")["state"], "complete")

    def test_legacy_pass_stays_pending_when_only_other_checks_are_run_next(self):
        self.legacy_reuse()
        old = self.t["request"]
        direct(self.b, dict(self.doc, event="third", rev=3))
        self.t = self.get(3)
        self.accept({"ids": ["D03"]})
        self.record(self.result(ref="unrelated"))
        report = self.status()
        self.assertIn(old, report["unresolved"])
        self.assertEqual(next(j for j in report["jobs"] if j["request"] == old)["remeasure"], ["113"])
        self.blocked()
        with self.assertRaisesRegex(ValueError, "113"):
            self.b.reconcile(old, self.t["request"], "別の検査")
        self.blocked()
        self.b.reconcile(old, self.t["request"], "対象を変更",
                         exceptions={"113": {"reason": "新版では比較用機能を除外した"}})
        self.assertEqual(self.b.close("sample", 3, "complete", "対象外の照合")["state"], "complete")

    def test_observation_preserves_legacy_pending_until_successor_is_measured(self):
        self.legacy_reuse()
        old = self.t["request"]
        self.b.publish(dict(case="sample", source="parent", rev=2, event="extra",
                            observed=self.doc["observed"], facts=[dict(id="extra", kind="observed",
                            ref="new-info", note="補足を追加")]), observation=True)
        self.t = self.get(2, "peer")
        self.accept({"ids": ["113"]}, basis=["shared", "extra"])
        self.record(self.result("113", ref="new-endpoints"))
        self.blocked()
        self.b.reconcile(old, self.t["request"], "実測結果を確認")
        self.assertEqual(self.b.close("sample", 2, "complete", "補足と再検査")["state"], "complete")

    def test_legacy_duplicate_and_unique_observation_are_separated(self):
        self.accept()
        first = self.record(self.result(ref="A"), self.result("D05", ref="other"))
        a = first["inspection"]["checks"][0]["result"]["token"]
        failed = self.record(self.result(ref="B", outcome="fail", after=a))
        b = failed["inspection"]["checks"][0]["result"]["token"]
        good = self.record(self.result(ref="C", after=b))
        last = good["inspection"]["checks"][0]["result"]["token"]
        def duplicate(case):
            checks = case["jobs"][self.t["request"]]["inspection"]["checks"]
            checks["D03"]["results"][-1]["ref"] = "A"
        self.emulate_missing_binding(duplicate)
        state = self.status()["verification"]
        self.assertEqual(state["counts"], {"pass": 1, "fail": 0, "unknown": 1})
        self.blocked()
        self.record(self.result(ref="fresh-proof", after=last))
        self.assertEqual(self.b.close("sample", 1, "complete", "新観測")["state"], "complete")

    def test_legacy_retest_looks_back_before_the_first_request(self):
        self.accept({"ids": [], "custom": ["日付"]})
        self.record(self.result("custom-1", ref="date"))
        self.revise(retest=["custom-1"])
        self.accept({"ids": ["D03"]})
        self.record(self.result())
        direct(self.b, dict(self.doc, rev=3, event="third", retest=["custom-1"]))
        self.t = self.get(3)
        self.accept({"ids": [], "custom": ["フォント"]})
        self.record(self.result("custom-1", ref="font"))
        self.emulate_missing_binding()
        self.assertEqual(self.status()["verification"]["missing_retests"], ["custom-1"])
        self.blocked()
        self.t = self.get(3, "peer")
        self.accept({"ids": [], "custom": ["日付"]})
        self.record(self.result("custom-1", ref="date3"))
        self.assertEqual(self.b.close("sample", 3, "complete", "原本と照合")["state"], "complete")


    def test_legacy_repeated_ordinal_with_conflicting_definitions_is_not_guessed(self):
        self.accept({"ids": [], "custom": ["日付"]})
        self.record(self.result("custom-1", ref="date"))
        self.revise(retest=["custom-1"])
        self.accept({"ids": [], "custom": ["フォント"]})
        self.record(self.result("custom-1", ref="font"))
        direct(self.b, dict(self.doc, rev=3, event="third", retest=["custom-1"]))
        self.t = self.get(3)
        self.accept({"ids": [], "custom": ["日付"]})
        self.record(self.result("custom-1", ref="date3"))
        self.emulate_missing_binding()
        self.assertEqual(self.status()["verification"]["missing_retests"], ["custom-1"])
        self.blocked()

    def test_observed_addition_invalidates_old_snapshot(self):
        self.accept()
        self.record(self.result(), self.result("D05"))
        old = self.t["request"]
        self.b.publish(dict(case="sample", source="parent", rev=1, event="addition",
                            observed=self.doc["observed"], facts=[dict(id="new", kind="observed",
                            ref="new", note="追加の画面を確認")]), observation=True)
        self.blocked()
        with self.assertRaises(ValueError):
            self.record(self.result())
        self.revise()
        self.accept()
        with self.assertRaises(ValueError):
            self.record(self.result(reuse=old))

    def test_failures_cannot_be_buried_by_other_checks(self):
        self.accept()
        self.record(self.result(outcome="fail"))
        old = self.t["request"]
        self.revise()
        self.accept({"ids": [], "custom": ["新しい検査"]})
        self.record(self.result("custom-1"))
        new = self.t["request"]
        self.blocked()
        for exceptions in (None, {"D03": {"reason": "一部のみ"}},
                           {"D03": {"reason": "対象外"}, "D05": {"reason": "代替", "replacement": "D05"}}):
            with self.assertRaises(ValueError):
                self.b.reconcile(old, new, "別の検査", exceptions=exceptions)
        self.b.reconcile(old, new, "変更点を現版で確認",
                         exceptions={"D03": {"replacement": "custom-1", "reason": "新手順で照合"},
                                     "D05": {"reason": "現在は集計対象外"}})
        self.assertEqual(self.b.close("sample", 2, "complete", "再確認済み")["state"], "complete")


if __name__ == "__main__":
    unittest.main()
