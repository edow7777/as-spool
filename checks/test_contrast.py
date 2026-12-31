"""Deliberate counterexamples to 'same text means the same assignment'."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ehlib.board import Board
from ehlib.contrast import contrast
from ehlib.contracts import digest
from ehlib.demo import sample
from ehlib.status_line import status_line
from ehlib.store import Scope
from ehlib.trial import trial


def pair(first="q1", second="q2"):
    issued = [dict(worker="a", request=first), dict(worker="b", request=second)]
    return (dict(assignments=issued, reply=issued[1].copy(), expected_hold=1),
            dict(status_line="親がbの回答を照合", held=1, unresolved=[second]))


class ContrastTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plan = dict(id="test", revision="v1", targets=["subject"], inputs=["case"],
                         settings=["setup"], handoff="case", output="out",
                         controls=dict(valid="good", violation="bad", error="absent"),
                         rule=dict(path=["status_line"], op="contains", expected="親がbの回答を照合"))
        self.put("subject", 1)
        self.put("setup", 1)
        self.put("good", pair()[1])
        self.put("bad", dict(status_line="bの回答が未登録"))
        self.put("absent", {})

    def put(self, name, obj):
        file = self.root / name
        file.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf8")
        return file

    def measure(self, source, output, *, mutate=None):
        p = self.put("plan", self.plan)
        self.put("case", source)
        (self.root / "out").unlink(missing_ok=True)
        lock = self.put("ready", trial(p))
        if mutate is not None:
            self.put("case", mutate)
        self.put("out", output)
        return trial(p, lock)

    def test_i0_i1_consistent_renumbering_is_still_different(self):
        left, right = self.measure(*pair()), self.measure(*pair("p1", "p2"))
        result = contrast(left, right)
        self.assertEqual(result["changed"], ["inputs"])
        self.assertEqual(result["relation"], "consistent_renumbering")
        self.assertEqual(result["verdicts"], ["pass", "pass"])
        self.assertFalse(result["conditions_equal"])
        self.assertFalse(result["output_equal"])
        self.assertNotIn("p2", json.dumps(result, ensure_ascii=False))
        self.assertEqual(contrast(left, left)["relation"], "same")

    def test_i2_i3_i8_i9_two_wrong_references_do_not_verify_each_other(self):
        left = self.measure(*pair())
        source, out = pair("p1", "p2")
        source["reply"]["request"] = "p1"
        out["unresolved"] = ["p1"]
        for data, output, state, reason in (
                (source, out, "fail", "wrong_recipient"),
                (*pair("p1", "p1"), "unknown", "ambiguous_issue"),
                (pair()[0], dict(out, unresolved=["orphan"]), "unknown", "unissued_pending"),
                (pair()[0], dict(out, held=0), "fail", "held_changed"),
                (pair()[0], dict(out, unresolved=["q1"]), "fail", "reply_not_pending")):
            with self.subTest(reason=reason):
                right = self.measure(data, output)
                self.assertEqual((right["rule_state"], right["state"]), ("pass", state))
                result = contrast(left, right)
                self.assertEqual(result["relation"], "unconfirmed")
                self.assertEqual(result["reasons"], [reason])

    def test_i4_and_all_condition_parts_are_distinct(self):
        ref = self.measure(*pair())
        self.plan["rule"]["expected"] = "照合"
        weak = self.measure(*pair())
        self.assertEqual(contrast(ref, weak)["changed"], ["rule"])
        self.put("good", dict(pair()[1], extra=True))
        self.put("setup", 42)
        both = self.measure(*pair())
        self.assertEqual(contrast(weak, both)["changed"], ["settings", "controls"])
        ready = json.loads((self.root / "ready").read_text(encoding="utf8"))
        other = deepcopy(ready)
        other["parts"]["engine"] = digest("other")
        other["conditions"] = digest(other["parts"])
        del other["receipt"]
        other["receipt"] = digest(other)
        self.assertEqual(contrast(ready, other)["changed"], ["engine"])
        self.assertIsNone(contrast(ready, both)["output_equal"])

    def test_i5_i6_i7_negative_results_cannot_be_rescued(self):
        s, o = pair()
        self.assertEqual(self.measure(s, dict(o, status_line="bの回答が未登録"))["state"], "fail")
        self.assertEqual(self.measure(s, {})["state"], "unknown")
        self.assertEqual(self.measure(s, dict(status_line="誤り"))["state"], "fail")
        drift = self.measure(s, o, mutate=pair("p1", "p2")[0])
        self.assertEqual(drift, dict(state="unknown", reason="changed_basis", changed=["inputs"]))

    def test_i10_target_alone_does_not_change_controls(self):
        left = self.measure(*pair())
        self.plan["revision"] = "v2"
        self.put("subject", 2)
        result = contrast(left, self.measure(*pair()))
        self.assertEqual(result["target_changes"], ["revision", "targets"])
        self.assertTrue(result["conditions_equal"])
        self.assertTrue(result["output_equal"])

    def test_unrelated_fields_and_repeated_assignments_are_not_collapsed(self):
        ref = self.measure(*pair())
        data, out = pair("p1", "p2")
        for other in [dict(out, claim_id="p2"), dict(out, extra=True), dict(out, status_line=out["status_line"]+" p2")]:
            self.assertNotEqual(contrast(ref, self.measure(data, other))["relation"], "consistent_renumbering")
        data["assignments"][0]["worker"] = "b"
        same_worker = self.measure(data, out)
        data["reply"]["request"] = "p1"
        changed = self.measure(data, dict(out, unresolved=["p1"]))
        self.assertEqual(contrast(same_worker, changed)["relation"], "separate")
        self.plan["inputs"].append("more")
        self.put("more", 3)
        left = self.measure(*pair())
        self.put("more", 4)
        self.assertEqual(contrast(left, self.measure(*pair("p1", "p2")))["relation"], "separate")

    def test_full_scope_and_jobs_from_a_real_board(self):
        scope = Scope("demo", "trial-parent", "sample")
        b = Board(self.root / "board", scope=scope)
        b.publish(sample())
        tickets = [b.pull("sample", 1, "knowledge", name)["ticket"] for name in ("a", "b")]
        source = dict(space=scope.space, assignments=tickets, reply=tickets[1], expected_hold=0)
        premature = dict(b.status("sample"), space=scope.space, status_line="親がbの回答を照合")
        self.assertEqual(self.measure(source, premature)["handoff_check"]["reason"], "reply_not_offered")
        b.submit(dict(tickets[1], timing="now", basis=["saved"], proposal="一覧を確認", unknowns="未測定"))
        status = b.status("sample")
        out = dict(status, space=scope.space, status_line=status_line(status))
        self.assertEqual(self.measure(source, out)["state"], "pass")
        self.assertEqual(self.measure(source, out)["handoff_check"]["kind"], "ticket")
        inactive = dict(out, expired=True)
        self.assertEqual(self.measure(source, inactive)["state"], "unknown")
        stale = deepcopy(out)
        next(r for r in stale["jobs"] if r["worker"] == "b")["current"] = False
        self.assertEqual(self.measure(source, stale)["handoff_check"]["reason"], "reply_not_offered")
        simple, result = pair()
        self.assertEqual(self.measure(simple, dict(result, jobs=[]))["state"], "unknown")
        for key, value in (("space", Scope("demo", "elsewhere", "sample").space), ("case", "other"), ("rev", 2)):
            self.assertEqual(self.measure(source, dict(out, **{key: value}))["state"], "fail")
        self.assertEqual(self.measure(source, b.status("sample"))["state"], "unknown")
        self.assertEqual(self.measure(source, dict(out, jobs=out["jobs"][:1]))["state"], "unknown")
        out["jobs"][0]["worker"] = "other-worker"
        self.assertEqual(self.measure(source, out)["handoff_check"]["reason"], "wrong_job")

    def test_no_opt_in_and_unbound_or_ambiguous_data(self):
        data, out = pair()
        for source, result in (({}, out), (data, dict(out, held=True)), (data, dict(out, unresolved=["q2", "q2"])),
                               (data, dict(out, extra=1.01)), (dict(data, extra=True), out),
                               (dict(data, reply=dict(worker="b", request="other")), out)):
            self.assertEqual(self.measure(source, result)["state"], "unknown")
        self.plan["handoff"] = "setup"
        with self.assertRaises(ValueError):
            self.measure(data, out)
        del self.plan["handoff"]
        normal = self.measure({}, out)
        self.assertNotIn("handoff_check", normal)
        self.assertEqual(normal["state"], "pass")
        self.assertEqual(contrast(normal, normal)["relation"], "unchecked")

    def test_legacy_ready_or_tampered_results_never_explain_a_match(self):
        left = self.measure(*pair())
        for old in ({}, {"conditions": left["conditions"]}, None):
            self.assertEqual(contrast(old, left)["reason"], "missing_detail")
        for key, val in (("state", "fail"), ("output_sha256", "a"*64), ("parts", 1), ("result_receipt", {}),
                         ("handoff_check", {"reason":"private-message"}), ("targets", False)):
            result = contrast(left, dict(left, **{key: val}))
            self.assertEqual(result["reason"], "invalid_receipt")
            self.assertNotIn("private-message", str(result))
        changed = dict(left, state="fail")
        del changed["result_receipt"]
        changed["result_receipt"] = digest(changed)
        self.assertEqual(contrast(left, changed)["reason"], "invalid_receipt")

    def test_cli_uses_files_only_no_ledger_no_echo(self):
        one = self.put("left", self.measure(*pair()))
        for obj, rc, state in ((self.measure(*pair("a1", "b1")), 0, "explained"), ({}, 2, "unknown")):
            two = self.put("right", obj)
            p = subprocess.run([sys.executable, "-B", "-X", "utf8", ROOT / "eh.py", "--state",
                                self.root / "unused", "contrast", one, two],
                               cwd=self.root, capture_output=True, text=True, encoding="utf8", timeout=30)
            self.assertEqual(p.returncode, rc, p.stderr)
            self.assertEqual(json.loads(p.stdout)["state"], state)
            self.assertNotIn("親がb", p.stdout)
            self.assertFalse((self.root / "unused").exists())
