"""Calibration, integration and stale-result tests for the local JSON checker."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ehlib.trial import trial


class TrialTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.spec = self.root / "plan.json"
        self.lock = self.root / "before.json"
        self.output = self.root / "joined.json"
        self.plan = dict(id="handover", revision="v1", targets=["app/main.py", "lib.py"],
                         settings=["runner.py"], inputs=["sample.json"],
                         rule=dict(path=["status_line"], op="contains", expected="親がbの回答を照合"),
                         controls=dict(valid="valid.json", violation="wrong.json", error="missing.json"),
                         output="joined.json")
        (self.root / "app").mkdir()
        for name in ("app/main.py", "lib.py", "runner.py", "sample.json"):
            self.put(name, dict(data=name))
        self.good = dict(status_line="親がbの回答を照合 ｜ 受付中")
        self.bad = dict(status_line="bの回答が未登録 ｜ 受付中")
        self.put("valid.json", self.good)
        self.put("wrong.json", self.bad)
        self.put("missing.json", dict(error="no role"))
        self.put("plan.json", self.plan)

    def put(self, name, value):
        (self.root / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")

    def prepare(self):
        locked = trial(self.spec)
        self.assertEqual(locked["state"], "ready")
        self.put("before.json", locked)
        return locked

    def cli(self, rc, *options):
        p = subprocess.run([sys.executable, "-B", "-X", "utf8", ROOT / "eh.py",
                            "trial", self.spec, *options], cwd=self.root, capture_output=True,
                           text=True, encoding="utf8", timeout=30)
        self.assertEqual(p.returncode, rc, p.stderr or p.stdout)
        self.assertNotIn("Traceback", p.stderr)
        return json.loads(p.stdout)

    def test_three_controls_and_end_to_end_exit_codes(self):
        locked = self.cli(0)
        self.assertEqual(locked["calibration"], {"valid":"pass", "violation":"fail", "error":"unknown"})
        self.put("before.json", locked)
        for value, rc, expected in [(self.good, 0, "pass"), (self.bad, 1, "fail"), ({}, 2, "unknown")]:
            self.put("joined.json", value)
            result = self.cli(rc, "--before", self.lock)
            self.assertEqual(result["state"], expected)
            self.assertNotIn("受付中", str(result))
            self.assertNotIn(str(self.root), str(result))

    def test_each_control_can_prevent_a_false_green(self):
        for name, wrong in (("valid.json", self.bad), ("wrong.json", self.good), ("wrong.json", {}),
                            ("missing.json", self.good), ("missing.json", self.bad)):
            with self.subTest(name=name, wrong=wrong):
                original = (self.root / name).read_bytes()
                self.put(name, wrong)
                self.assertEqual(trial(self.spec)["reason"], "invalid_controls")
                (self.root / name).write_bytes(original)

    def test_same_revision_cannot_mask_target_input_setting_or_rule_drift(self):
        self.prepare()
        self.put("joined.json", self.good)
        for name in ("app/main.py", "lib.py", "runner.py", "sample.json", "valid.json",
                     "wrong.json", "missing.json", "plan.json"):
            with self.subTest(name=name):
                p = self.root / name
                raw = p.read_bytes()
                if p == self.spec:
                    self.put(name, dict(self.plan, revision="v2"))
                else:
                    p.write_bytes(raw + b" ")
                self.assertEqual(trial(self.spec, self.lock)["reason"], "changed_basis")
                p.write_bytes(raw)
        self.put("plan.json", dict(self.plan, rule=dict(self.plan["rule"], expected="親が")))
        self.assertEqual(trial(self.spec, self.lock)["reason"], "changed_basis")

    def test_comparison_identity_distinguishes_new_target_from_changed_evaluation(self):
        first = trial(self.spec)
        self.put("lib.py", {"new":1})
        self.put("plan.json", dict(self.plan, revision="v2"))
        second = trial(self.spec)
        self.assertEqual(first["conditions"], second["conditions"])
        self.assertNotEqual(first["targets"], second["targets"])
        self.put("sample.json", {"other": True})
        self.assertNotEqual(second["conditions"], trial(self.spec)["conditions"])

    def test_missing_stale_and_invalid_result_do_not_pass(self):
        self.prepare()
        self.assertEqual(trial(self.spec, self.lock)["reason"], "missing_output")
        self.put("joined.json", self.good)
        with self.assertRaises(ValueError):
            trial(self.spec)
        for invalid in (b"", b"not json", b'{"status_line":"a","status_line":"b"}',
                        b'{"status_line":3}', b'{"status_line":null}', b"\xff"):
            self.output.write_bytes(invalid)
            self.assertEqual(trial(self.spec, self.lock)["state"], "unknown")
        self.put("before.json", dict(state="ready"))
        self.put("joined.json", self.good)
        self.assertEqual(trial(self.spec, self.lock)["state"], "unknown")

    def test_old_result_copied_in_after_preparation_is_not_a_new_observation(self):
        locked = self.prepare()
        self.put("joined.json", self.good)
        os.utime(self.output, (1, 1))
        self.assertEqual(trial(self.spec, self.lock)["reason"], "stale_output")
        # The filesystem clock and the high resolution application clock can differ by one tick.
        tick = int(locked["prepared_ns"]) - 1_000_000
        os.utime(self.output, ns=(tick, tick))
        self.assertEqual(trial(self.spec, self.lock)["state"], "pass")
        future = tick + 100_000_000_000
        os.utime(self.output, ns=(future, future))
        self.assertEqual(trial(self.spec, self.lock)["reason"], "future_output")

    def test_boundaries_types_and_nested_metrics(self):
        for op, expected, ok, bad in (("ge", 5, 5, 4), ("le", 5, 5, 6), ("eq", False, False, True),
                                      ("outcome", None, "pass", "fail")):
            with self.subTest(op=op):
                rule = dict(path=["details", "score"], op=op)
                if op != "outcome":
                    rule["expected"] = expected
                self.put("plan.json", dict(self.plan, rule=rule, output=op+".json"))
                self.put("valid.json", dict(details=dict(score=ok)))
                self.put("wrong.json", dict(details=dict(score=bad)))
                self.prepare()
                self.put(op+".json", dict(details=dict(score=0 if op=="eq" else False)))
                self.assertEqual(trial(self.spec, self.lock)["state"], "unknown")
                self.put(op+".json", dict(details=dict(score=bad)))
                self.assertEqual(trial(self.spec, self.lock)["state"], "fail")

    def test_decimal_boundary_survives_json_and_receipt_round_trips(self):
        plan = dict(self.plan, rule=dict(path=["score"], op="le", expected=0.3))
        self.put("plan.json", plan)
        self.put("valid.json", dict(score=0.3))
        (self.root/"wrong.json").write_bytes(b'{"score":0.30000000000000002}')
        locked = self.prepare()
        self.output.write_bytes(b'{"score":0.30000000000000001}')
        self.assertEqual(trial(self.spec, self.lock)["state"], "fail")
        self.spec.write_bytes(self.spec.read_bytes().replace(b"0.3", b"0.30000000000000001"))
        self.assertEqual(trial(self.spec, self.lock)["reason"], "changed_basis")
        self.put("plan.json", plan)
        self.output.write_bytes(b'{"score":0.300}')
        self.assertEqual(trial(self.spec, self.lock)["conditions"], locked["conditions"])
        self.assertEqual(trial(self.spec, self.lock)["state"], "pass")
        self.output.write_bytes(b'{"score":1e99999999999999999999999999}')
        self.assertEqual(trial(self.spec, self.lock)["state"], "unknown")

    def test_undeclared_commands_unsafe_paths_and_file_reuse_are_rejected(self):
        for change in (dict(output="../bad"), dict(inputs=["../real"]), dict(output="a:b"),
                       dict(output="D:/other"), dict(inputs=["app/../lib.py"]), dict(settings=["CON"]),
                       dict(targets=["sample.json"]), dict(targets=[]), dict(inputs=["sample.json"]*2),
                       dict(rule=dict(op="contains", path=["field"], expected="")),
                       dict(command="ignored"), dict(output="plan.json")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.put("plan.json", dict(self.plan, **change))
                trial(self.spec)
        self.put("plan.json", self.plan)
        os.link(self.root / "runner.py", self.root / "second.py")
        with self.assertRaises(ValueError):
            trial(self.spec)


if __name__ == "__main__":
    unittest.main()
