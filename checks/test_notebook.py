"""Exercise the notebook contract against an isolated, searchable catalog."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from ehlib.notebook import NotebookError, handle


class NotebookTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "catalog"
        self.index = self.root / "index/insights.json"
        self.inventory = self.root / "inventory/projects.json"
        self.write(self.inventory, {
            "format": "ewah-public-v1",
            "projects": [{"project_key": key, "label": key.title()} for key in ("alpha", "beta", "empty")],
            "recall_groups": [["alpha", "beta"]],
        })
        self.items = []
        for project, key, term in (("alpha", "one", "旧召集語"), ("alpha", "two", "予備語"),
                                   ("beta", "three", "共有語")):
            path = f"projects/{project}/insights/{key}.md"
            item = dict(id=key, project_key=project, title="担当の確認" if key != "two" else "予備",
                        keywords=["確認"], claim="担当を照合する", resolution=term, scope="合成案件",
                        status="current", evidence_level="recorded", observed_at="2026-01-01",
                        reviewed_at="2026-01-02", failed_attempts=[], unknowns=[], related_ids=[],
                        supersedes=[], markdown_path=path,
                        evidence=[{"path_or_url": "proof.txt", "locator": "line 1"}])
            self.items.append(item)
            md = self.root / path
            md.parent.mkdir(parents=True, exist_ok=True)
            md.write_text(f"# {item['title']}\n{key}\n担当を照合する\n{term}\n原文の補足\n",
                          encoding="utf-8")
        self.md = self.root / self.items[0]["markdown_path"]
        (self.root / "proof.txt").write_text("合成の根拠", encoding="utf-8")
        self.write(self.index, {"items": self.items, "updated_at": "2026-01-02T00:00:00Z"})

    @staticmethod
    def write(path, obj):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    def snapshot(self):
        return {path: path.read_bytes() for path in
                [self.inventory, self.index, self.root / "proof.txt", *self.root.glob("projects/*/insights/*.md")]}

    def cli(self, script, *args):
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", str(BASE / "knowledge/scripts" / script),
                               "--root", str(self.root), *args],
                              capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def hits(self, query):
        return [i["id"] for i in self.cli("recall.py", "--project", "alpha", "--query", query)["hits"]]

    def call(self, action="status", project="alpha", **values):
        return handle(self.root, None, dict(action=action, project=project, **values))

    def preview(self, project="alpha", reason="合成の確認", **values):
        revision = self.call(project=project)["revision"]
        return self.call("preview", project, reason=reason, revision=revision, **values)["token"]

    def commit(self, project="alpha", **values):
        token = self.preview(project, **values)
        return self.call("apply", project, token=token)

    @staticmethod
    def entry(term="新召集語", key="one"):
        return {"id": key, "resolution": term}

    def test_update_search_and_restore(self):
        before = self.snapshot()
        status = self.call()
        self.assertEqual({i["id"] for i in status["items"]}, {"one", "two"})
        self.assertIn("Beta", status["shared"])
        self.assertEqual(self.hits("共有語"), ["three"])
        self.assertEqual(self.hits("旧召集語"), ["one"])
        token = self.preview(entries=[self.entry()])
        self.assertEqual(before, self.snapshot())
        changed = self.call("apply", token=token)
        self.assertTrue(changed["can_restore"])
        event = changed["history"][0]
        self.assertEqual(event["kind"], "update")
        change, = event["changes"]
        self.assertEqual((change["title"], change["before"], change["after"]),
                         ("担当の確認", "旧召集語", "新召集語"))
        self.assertTrue(self.md.read_bytes().startswith(before[self.md]))
        for path, data in before.items():
            if path not in (self.md, self.index):
                self.assertEqual(path.read_bytes(), data)
        items = {i["id"]: i for i in json.loads(self.index.read_text(encoding="utf-8-sig"))["items"]}
        for field in ("evidence", "claim", "observed_at", "evidence_level"):
            self.assertEqual(items["one"][field], self.items[0][field])
        self.assertEqual(items["three"], self.items[2])
        self.assertEqual(self.hits("旧召集語"), [])
        self.assertEqual(self.hits("新召集語"), ["one"])
        self.assertTrue(self.cli("check-index.py")["ok"])
        restored = self.commit(undo=True)
        self.assertEqual([e["kind"] for e in restored["history"][:2]], ["restore", "update"])
        self.assertEqual(self.hits("旧召集語"), ["one"])
        self.assertEqual(self.hits("新召集語"), [])
        self.assertTrue(self.cli("check-index.py")["ok"])

    def test_full_then_partial_review_then_failure(self):
        full = self.commit(entries=[self.entry("旧召集語"), self.entry("予備語", "two")])
        self.assertEqual(full["history"][0]["kind"], "review")
        partial = self.commit(entries=[self.entry("旧召集語")])
        self.assertEqual([(e["kind"], e["checked"], e["total"], e["changed"])
                          for e in partial["history"][:2]], [("review", 1, 2, 0), ("review", 2, 2, 0)])
        before = self.snapshot()
        with self.assertRaises(NotebookError):
            self.preview(entries=[self.entry(), self.entry("誤更新", "three")])
        self.assertEqual(self.call()["history"], partial["history"])
        self.assertEqual(before, self.snapshot())
        self.assertTrue(self.cli("check-index.py")["ok"])

    def test_add_to_empty_project(self):
        self.assertEqual(self.call(project="empty")["items"], [])
        added = self.commit("empty", add=dict(title="追記", claim="合成の例", resolution="初回語", scope="試験"))
        item, = added["items"]
        self.assertEqual(item["resolution"], "初回語")
        self.assertEqual(added["history"][0]["kind"], "add")
        self.assertEqual(self.hits("初回語"), [])
        self.assertEqual(self.cli("check-index.py", "--project", "empty", "--query", "初回語")["items_checked"], 1)

    def test_reject_invalid_preview_without_writes(self):
        before = self.snapshot()
        for request in (dict(project="missing", entries=[self.entry()]), dict(entries=[]),
                        dict(entries=[self.entry(), self.entry()]), dict(entries=[self.entry(key="three")]),
                        dict(entries=[self.entry("  ")]), dict(entries=[self.entry()], reason="  "),
                        dict(entries=[self.entry("[外部](https://example.invalid/)")]),
                        dict(entries=[self.entry("Authorization: Bearer " + "x" * 36)])):
            with self.subTest(request=request), self.assertRaises(NotebookError):
                self.preview(**request)
        self.assertEqual(self.snapshot(), before)

    def test_token_is_bound_to_project_and_single_use(self):
        before = self.snapshot()
        token = self.preview(entries=[self.entry()])
        with self.assertRaises(NotebookError):
            self.call("apply", "beta", token=token)
        self.assertEqual(self.snapshot(), before)
        token = self.preview(entries=[self.entry()])
        applied = self.call("apply", token=token)
        after = self.snapshot()
        with self.assertRaises(NotebookError):
            self.call("apply", token=token)
        self.assertEqual(self.snapshot(), after)
        self.assertEqual(self.call()["history"], applied["history"])

    def test_stale_revision_and_pending_preview(self):
        revision = self.call()["revision"]
        token = self.preview(entries=[self.entry()])
        self.commit(entries=[self.entry("先行更新")])
        before = self.snapshot()
        with self.assertRaises(NotebookError):
            self.call("preview", revision=revision, reason="古い画面", entries=[self.entry()])
        with self.assertRaises(NotebookError):
            self.call("apply", token=token)
        self.assertEqual(self.snapshot(), before)

    def test_markdown_changed_since_preview(self):
        token = self.preview(entries=[self.entry()])
        with self.md.open("a", encoding="utf-8") as f:
            f.write("外部で追記\n")
        before = self.snapshot()
        with self.assertRaises(NotebookError):
            self.call("apply", token=token)
        self.assertEqual(self.snapshot(), before)

    def test_interruption_before_index_commit(self):
        from ehlib import notebook
        original = notebook.atomic
        def fail_index(root, name, data, expected):
            if name == notebook.INDEX:
                raise OSError("simulated interrupted write")
            return original(root, name, data, expected)
        full = self.commit(entries=[self.entry("旧召集語"), self.entry("予備語", "two")])
        partial = self.commit(entries=[self.entry("旧召集語")])
        before = self.snapshot()
        for crash in (False, True):
            with self.subTest(crash=crash):
                with patch.object(notebook, "atomic", side_effect=fail_index):
                    if crash:
                        with patch.object(notebook, "recover", side_effect=[None, OSError("stop")]):
                            with self.assertRaises(NotebookError):
                                self.commit(entries=[self.entry(), self.entry("別の変更", "two")])
                        self.assertNotEqual(before[self.md], self.md.read_bytes())
                    else:
                        with self.assertRaises(NotebookError):
                            self.commit(entries=[self.entry()])
                history = self.call()["history"]
                self.assertEqual(history, partial["history"])
                self.assertEqual(history[1]["at"], full["history"][0]["at"])
                self.assertEqual(self.hits("旧召集語"), ["one"])
                self.assertEqual(self.hits("新召集語"), [])
                self.assertEqual(before, self.snapshot())
        self.assertTrue(self.commit(entries=[self.entry()])["can_restore"])

    def test_reject_hardlinked_markdown(self):
        outside = self.root.parent / "outside.md"
        outside.hardlink_to(self.md)
        before = self.snapshot()
        with self.assertRaises(NotebookError):
            self.commit(entries=[self.entry()])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(outside.read_bytes(), before[self.md])


if __name__ == "__main__":
    unittest.main()
