"""Origin separation is additional to, and must not bias, the original sample."""
from itertools import permutations
import json
from pathlib import Path
from random import Random
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ehlib.holdout import holdout
from ehlib.sampling import sample


def row(case, origins, exposure="unseen", event="ordinary", rev=1, space="S"):
    return dict(space=space, case=case, rev=rev, event=event, origins=origins, exposure=exposure)


def original(data):
    return sample(dict(data, cases=[{k: r[k] for k in ("space","case","rev","event")} for r in data["cases"]]))


class HoldoutTests(unittest.TestCase):
    def setUp(self):
        self.rows = [row("A", ["source-x"], "used", "owner"), row("A", ["source-x","source-y"], event="rework", rev=2),
                     row("B", ["source-y"]), row("C", ["source-z"])]
        self.plan = dict(seed="fixed", ordinary=2, cases=self.rows)

    def test_four_records_but_only_one_unseen_family(self):
        result = holdout(self.plan)
        self.assertEqual([r["role"] for r in result["selected"]], ["discovery","related","related","evaluation"])
        self.assertEqual(len({x["group"] for x in result["selected"][:3]}), 1)
        self.assertEqual(result["evaluation_groups"], 1)
        self.assertEqual((result["overlap_groups"],result["related_groups"],result["unknown_groups"]), (0,1,0))
        self.assertEqual(result["evaluation"][0]["case"], "C")
        self.assertEqual(result["by_stratum"], {"ordinary": 1})
        self.assertEqual(result["counts"], dict(discovery=1, related=2, unknown=0, evaluation=1))
        self.assertNotIn("source-", json.dumps(result))
        self.assertNotIn("rate", result)

    def test_draw_and_cohort_do_not_depend_on_order_or_identical_retries(self):
        result = holdout(self.plan)
        for rows in permutations(self.rows):
            again = list(rows) + [rows[1], rows[1]]
            self.assertEqual(holdout(dict(self.plan, cases=again)), result)
        self.rows[1]["origins"].reverse()
        self.assertEqual(holdout(self.plan), result)

    def test_undrawn_bridge_cannot_hide_discovery_or_unknown_exposure(self):
        base = [row("A", ["x"], "used","owner"), row("B", ["y"], event="rework"),
                row("C", ["z"]), row("D", ["w"])]
        plan = dict(seed="fixed", ordinary=1, cases=base)
        drawn = {r["case"] for r in original(plan)["selected"]}
        bridge = next(r for r in base if r["case"] not in drawn)
        bridge["origins"] = ["x", "y"]
        result = holdout(plan)
        self.assertEqual([r["role"] for r in result["selected"] if r["case"] == "B"], ["related"])
        base[0]["exposure"] = "unknown"
        self.assertEqual(holdout(plan)["counts"]["unknown"], 2)

    def test_no_origin_or_missing_visibility_and_revision_family(self):
        records = [row("A", ["x"], "used"), row("A", ["y"], rev=2), row("B", ["y"]),
                   row("A", ["z"], space="other"), row("D", []), row("E", ["p"]), row("F", ["p"])]
        del records[-1]["exposure"]
        del records[-3]["origins"]
        result = holdout(dict(self.plan, cases=records, ordinary=10))
        self.assertEqual(result["counts"], dict(discovery=1,related=2,evaluation=1,unknown=3))
        self.assertEqual(result["evaluation"][0]["space"], "other")
        self.assertEqual(result["evaluation_groups"], 1)

    def test_overlapping_strata_are_not_added_or_counted_as_ordinary(self):
        inputs = [row("A", ["x"], event=e) for e in ("owner","ordinary","independent")]
        inputs.extend([row("B", ["x"], event="rework"), row("C", ["z"], event="overcheck")])
        result = holdout(dict(self.plan, cases=inputs))
        self.assertEqual(result["population"], 3)
        self.assertEqual(result["ordinary_pool"], 0)
        self.assertEqual(result["evaluation_groups"], 2)
        self.assertEqual(result["by_stratum"], dict(independent=1,owner=1,rework=1,overcheck=1))
        self.assertEqual(len(result["evaluation"]), 2)

    def test_empty_or_conflicting_evidence_does_not_create_an_evaluation(self):
        for rows in ([], [row("A", [])], [row("A", ["x"]),row("A", ["x"], "unknown")],
                     [row("A", ["x"]),row("A", ["x"],"used")]):
            result = holdout(dict(self.plan,cases=rows))
            self.assertEqual(result["evaluation"], [])
            self.assertEqual(result["evaluation_groups"], 0)

    def test_graph_reachability_matches_a_separate_exhaustive_oracle_on_small_samples(self):
        rand = Random(359)
        for _ in range(80):
            rows = [row(str(i//2), rand.sample(list("abcdefghijkl"), rand.randrange(3)),
                        rand.choice(["unseen","unseen","unseen","used","unknown"]),
                        rand.choice(["owner","ordinary","rework"]), i%2+1) for i in range(12)]
            data = dict(seed=str(rand.randrange(1000)), ordinary=2, cases=rows)
            result = holdout(data)
            self.assertEqual(result["overlap_groups"], 0)
            keys = lambda items: [(r["space"], r["case"], r["rev"]) for r in items]
            self.assertEqual(keys(original(data)["selected"]), keys(result["selected"]))
            for item in result["selected"]:
                family = {i for i,r in enumerate(rows) if r["case"] == item["case"]}
                while True:
                    connected = {i for i,r in enumerate(rows) if any(r["case"] == rows[j]["case"]
                                 or set(r["origins"]) & set(rows[j]["origins"]) for j in family)}
                    if connected == family:
                        break
                    family = connected
                safe = all(rows[j]["exposure"] == "unseen" and rows[j]["origins"] for j in family)
                self.assertEqual(item["role"] == "evaluation", safe)

    def test_cli_stdin_and_rejection_of_results_or_private_notes(self):
        for data in (dict(self.plan, cases=[dict(self.rows[0], result=True)]),
                     dict(self.plan, cases=[row("A", ["https://invalid.example"])]),
                     dict(self.plan, cases=[self.rows[0]] * 513),
                     dict(self.plan, cases=[row("A", ["z"], "known")])):
            with self.assertRaises(ValueError):
                holdout(data)
        p = subprocess.run([sys.executable, "-B", "-X", "utf8", ROOT / "eh.py", "holdout", "-"],
                           input=json.dumps(self.plan), capture_output=True, text=True, encoding="utf8", timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), holdout(self.plan))
