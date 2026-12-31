"""Exercise a fresh public notebook, its first edit and read-only CLI boundaries."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from ehlib.adapters import knowledge_summary
from ehlib.notebook import handle
from knowledge.initial import initialize


class PublicCatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def call(self, action="status", **values):
        return handle(self.root, None, dict(action=action, project="work", **values))

    def edit(self, **values):
        current = self.call()
        draft = self.call("preview", revision=current["revision"], reason="合成試験", **values)
        self.assertEqual(self.call()["revision"], current["revision"])
        return self.call("apply", token=draft["token"])

    def cli(self, script, *args, expected=0):
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8",
                               BASE / "knowledge/scripts" / script, "--root", self.root, *args],
                              capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
        self.assertEqual(proc.stderr, "")
        return json.loads(proc.stdout)

    def snapshot(self):
        return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                for p in self.root.rglob("*")}

    def test_empty_add_search_and_restore(self):
        self.assertEqual(initialize(self.root), {"projects": 1, "entries": 0})
        self.assertEqual(self.call()["items"], [])
        self.assertEqual(self.cli("check-index.py")["items_checked"], 0)
        query = ("--project", "work", "--query", "端数")
        self.assertEqual(self.cli("recall.py", *query)["hits"], [])
        added = self.edit(add=dict(title="端数処理", claim="合計の前に丸めると差が出る",
                                   scope="合成の明細", resolution="合計後に丸める"))
        self.assertEqual(len(added["items"]), 1)
        result = knowledge_summary(self.root, "work", ["端数"])
        self.assertEqual(result["hits"][0]["resolution"], "合計後に丸める")
        self.assertFalse(result["hits"][0]["source_rechecked"])
        self.assertEqual(self.cli("check-index.py", *query)["items_checked"], 1)
        self.assertEqual(self.cli("recall.py", *query)["hits"][0]["id"], added["items"][0]["id"])
        before = self.snapshot()
        with self.assertRaises(ValueError):
            initialize(self.root)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.edit(undo=True)["items"], [])
        self.assertEqual(self.cli("check-index.py")["items_checked"], 0)

    def test_invalid_project_or_root(self):
        for key in ("..", "test/other", "CON", "", "foo.", "sk-sample"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                initialize(self.root, key)
        with self.assertRaises(ValueError):
            initialize(Path("."))
        self.assertEqual(self.snapshot(), {})
        (self.root / "unrelated").write_text("unchanged", encoding="utf-8")
        before = self.snapshot()
        with self.assertRaises(ValueError):
            initialize(self.root)
        self.assertEqual(before, self.snapshot())

    def test_unmarked_inventory_refused_without_changes(self):
        initialize(self.root)
        inventory = self.root / "inventory/projects.json"
        inventory.write_text('{"projects":[{"project_key":"work"}]}', encoding="utf-8")
        before = self.snapshot()
        with self.assertRaises(ValueError):
            self.call()
        with self.assertRaises(ValueError):
            knowledge_summary(self.root, "work", ["test"])
        self.cli("check-index.py", expected=1)
        self.cli("recall.py", "--project", "work", "--query", "test", expected=1)
        self.assertEqual(before, self.snapshot())

    def test_cli_masks_text_and_rejects_outside_evidence(self):
        initialize(self.root)
        self.edit(add=dict(title="sample", claim="check", scope="fixture", resolution="ok"))
        path = self.root / "index/insights.json"
        catalog = json.loads(path.read_text(encoding="utf-8"))
        row = catalog["items"][0]
        row.update(resolution="token=private-fixture", source_thread_ids=["private-fixture"])
        row["evidence"][0]["path_or_url"] = "../private-fixture"
        path.write_text(json.dumps(catalog), encoding="utf-8")
        args = ("--project", "work", "--query", "sample")
        result = self.cli("recall.py", *args, "--summary")
        self.assertIsNone(result["hits"][0]["resolution"])
        check = self.cli("check-index.py", *args, expected=1)
        self.assertTrue(any("local evidence" in msg for msg in check["errors"]))
        self.assertNotIn("private-fixture", json.dumps([result, check]))


if __name__ == "__main__":
    unittest.main()
