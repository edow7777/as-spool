"""Exercise the real board, then inject one fault at a time only in tests."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ehlib import probe
from ehlib.board import Board


class ProbeTests(unittest.TestCase):
    def test_every_interleaving_on_real_synthetic_state_without_opening_caller_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "unused"
            p = subprocess.run([sys.executable, "-B", "-X", "utf8", ROOT / "eh.py", "--state",
                                state, "probe"], capture_output=True, text=True, encoding="utf8", timeout=30)
            self.assertEqual(p.returncode, 0, p.stderr or p.stdout)
            self.assertFalse(state.exists())
            item = json.loads(p.stdout)
            self.assertEqual(item["state"], "pass")
            self.assertEqual({x["variation"] for x in item["results"]}, {"repeat","resend","other","early","read"})
            self.assertEqual(len(item["results"]), 5)
            self.assertTrue(all(len(x["steps"]) == 7 for x in item["results"]))
            self.assertEqual(item["distinct_reproduced"], 0)
            self.assertNotIn("withheld-", p.stdout)
            self.assertNotIn("claim_id", p.stdout)
            self.assertNotIn(tmp, p.stdout)

    def test_same_leak_on_second_pull_reduces_and_replays_until_fixed(self):
        pull = Board.pull
        def leak(board, *args, **opts):
            result = pull(board, *args, **opts)
            if result.get("premises_only") and getattr(board, "last_ticket", None) == result["ticket"]:
                result["view"]["facts"].append(dict(note="withheld-workflow"))
            board.last_ticket = result["ticket"]
            return result
        with patch.object(Board, "pull", leak):
            row = probe.probe(dict(steps=["issue","pull","repeat","draft","full","update","repull"]))["results"][0]
            self.assertEqual(row["state"], "fail")
            self.assertEqual(row["signature"], dict(invariant="limited", at="repeat", phase="limited",
                                                    rev=1, generation=0))
            self.assertEqual(len(row["original"]), 7)
            self.assertEqual(row["regression"]["steps"], ["issue", "pull", "repeat"])
            self.assertLessEqual(row["attempts"], 5)
            self.assertNotIn("withheld-", str(row))
            self.assertEqual(probe.probe(row["regression"])["results"][0]["signature"], row["signature"])
        self.assertEqual(probe.probe(row["regression"])["state"], "pass")

    def test_stale_acceptance_and_different_rejection(self):
        replay = dict(steps=["issue","pull","draft","full","update","repull"])
        with patch.object(Board, "submit", return_value={}):
            row = probe.probe(replay)["results"][0]
            self.assertEqual(row["signature"]["invariant"], "stale")
            self.assertEqual(row["regression"], replay)
        with patch.object(Board, "submit", side_effect=ValueError("other reason")):
            self.assertEqual(probe.probe(replay)["state"], "unknown")

    def test_duplicate_recount_or_claim_change_are_failures(self):
        publish, status = Board.publish, Board.status
        def recount(board, *args, **opts):
            receipt = publish(board, *args, **opts)
            return dict(receipt, duplicate=False)
        def lose_claim(board, *args, **opts):
            return dict(status(board, *args, **opts), held=0)
        with patch.object(Board, "publish", recount):
            item = probe.probe(dict(steps=["issue","pull","draft","full","update","repull","resend"]))
            self.assertEqual(item["results"][0]["signature"]["invariant"], "once")
        with patch.object(Board, "status", lose_claim):
            item = probe.probe(dict(steps=["issue","pull","read"]))
            self.assertEqual(item["results"][0]["signature"]["invariant"], "readonly")

    def test_shorter_but_different_signature_or_lost_prerequisite_is_rejected(self):
        path = ["issue","pull","repeat","draft","full","update","repull"]
        sig = dict(invariant="limited", at="repull", generation=1, rev=1, phase="updated")
        original = dict(state="fail", signature=sig)
        for change in (dict(invariant="once"), dict(at="pull"), dict(phase="limited"), dict(generation=0), dict(rev=2)):
            def observe(steps):
                if len(steps) == len(path):
                    return original
                if "pull" not in steps:
                    return dict(state="unknown", reason="prerequisite")
                return dict(original, signature=dict(sig, **change))
            with patch.object(probe, "_attempt", observe):
                row = probe._reduce(path, original)
                self.assertEqual(row["regression"]["steps"], path)
                self.assertEqual(row["attempts"], 5)

    def test_unstable_replays_are_not_promoted_or_erased(self):
        sig = dict(invariant="limited", at="pull", generation=0, rev=1, phase="issued")
        failure, healthy = dict(state="fail", signature=sig), dict(state="pass")
        for results in ([failure, healthy], [failure, failure, failure, healthy]):
            with patch.object(probe, "_attempt", side_effect=results):
                response = probe.probe(dict(steps=["issue","pull","repeat"]))
                self.assertEqual(response["state"], "unknown")
                self.assertEqual(response["results"][0]["reason"], "unstable")
                self.assertNotIn("regression", response["results"][0])
                self.assertEqual(response["distinct_reproduced"], 0)

    def test_replay_is_not_an_instruction_language(self):
        for invalid in ([], {}, dict(steps=[]), dict(steps=["issue", "issue"]), dict(steps=[1]),
                        dict(steps=["read","repeat"]), dict(steps=["shell"]), dict(steps=["issue"], state="other")):
            with self.assertRaises(ValueError):
                probe.probe(invalid)
        for path in (["pull"], ["issue"], ["issue","full"], ["issue","pull","update"]):
            self.assertEqual(probe.probe(dict(steps=path))["state"], "unknown")
