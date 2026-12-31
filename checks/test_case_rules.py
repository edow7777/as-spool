"""Case rule boundaries and dependency direction, including function-local imports."""
import ast
from graphlib import TopologicalSorter
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ehlib import board, case_rules, verification
from ehlib.contracts import digest


class CaseRuleTests(unittest.TestCase):
    def setUp(self):
        self.depts = {"quality": dict(version="1", capability="cards")}
        self.facts = [dict(id="shared"), dict(id="restricted", audience=["audit"])]
        self.case = dict(
            state="open",
            current=dict(case="one", rev=2, audience=["audit", "quality"], required=["quality"]),
            updates=[dict(rev=1, facts=[dict(id="old")]),
                     dict(rev=2, facts=self.facts, source="parent", event="e2",
                          observed="2026-01-01T00:00:00Z")],
            jobs={})
        self.job = dict(case="one", rev=2, department="quality", worker="reader", request="t",
                        state="accepted", round=1, capability="cards", policy="1",
                        snapshot=digest(board.visible(self.case, "quality")))
        self.case["jobs"]["t"] = self.job

    def test_only_current_disclosed_facts_affect_ticket(self):
        view = case_rules.visible(self.case, "quality")
        self.assertEqual(view["facts"], [dict(id="shared", source="parent", event="e2",
                                               observed="2026-01-01T00:00:00Z")])
        with self.assertRaises(ValueError):
            board.visible(self.case, "explore")
        self.facts[1]["note"] = "audit only"
        self.assertTrue(board.fresh(self.case, self.job, self.depts))
        self.facts[1]["audience"].append("quality")
        self.assertFalse(case_rules.fresh(self.case, self.job))
        with self.assertRaises(ValueError):
            board.active(self.case, self.job)

    def test_deadline_is_exclusive_through_legacy_entry_points(self):
        until = "2099-01-01T00:00:00Z"
        self.case["current"]["until"] = until
        self.job["snapshot"] = digest(board.visible(self.case, "quality"))
        with patch.object(board, "stamp", return_value="2098-12-31T23:59:59.999999Z"):
            board.active(self.case, self.job)
        with patch.object(board, "stamp", return_value=until):
            self.assertTrue(board.expired(self.case))
            self.assertFalse(board.live(self.case))
            with self.assertRaises(ValueError):
                board.guard(self.case, 2)
            with self.assertRaises(ValueError):
                board.active(self.case, self.job)

    def test_verifying_and_stale_tickets_cannot_settle_required_work(self):
        self.assertEqual(board.blockers(self.case, self.depts),
                         dict(unanswered=["audit"], required_missing=[], unresolved=[]))
        self.job["state"] = verification.VERIFYING
        self.depts["quality"]["version"] = "2"
        self.assertEqual(case_rules.blockers(self.case, self.depts),
                         dict(unanswered=["audit", "quality"], required_missing=["quality"], unresolved=["t"]))
        self.job["state"] = "accepted"
        self.assertEqual(board.blockers(self.case, self.depts)["required_missing"], ["quality"])
        self.assertFalse(board.policy_matches(self.job, self.depts))

    def test_ticket_identity_and_display(self):
        ticket = board.ticket(self.job)
        self.assertEqual(board.shown(self.job), dict(ticket, state="accepted", round=1))
        board.match(self.job, ticket)
        for key, value in dict(case="two", rev=1, department="audit", worker="other", request="u").items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                case_rules.match(self.job, dict(ticket, **{key: value}))

    def test_library_imports_are_acyclic_including_deferred_imports(self):
        paths = {p.stem: p for p in (ROOT / "ehlib").glob("*.py") if p.stem != "__init__"}
        graph = TopologicalSorter()
        for name, path in paths.items():
            imports = set()
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    if node.level == 1 or module == "ehlib" or module.startswith("ehlib."):
                        if module in ("", "ehlib"):
                            imports.update(item.name for item in node.names)
                        else:
                            imports.add(module.removeprefix("ehlib.").split(".")[0])
                elif isinstance(node, ast.Import):
                    imports.update(item.name.split(".")[1] for item in node.names
                                   if item.name.startswith("ehlib."))
            graph.add(name, *(imports & paths.keys()))
        graph.prepare()  # Raises CycleError with the import path.


if __name__ == "__main__":
    unittest.main()
