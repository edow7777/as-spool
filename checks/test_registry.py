"""Registry validation and department lifecycle using private temporary trees."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ehlib.registry import registry


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


class RegistryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.index = self.root / "registry/components.json"
        self.base = self.root / "departments"
        write(self.index, read(ROOT / "registry/components.json"))
        for component in read(self.index)["components"]:
            stub = self.root / component["reference"]
            stub.parent.mkdir(parents=True, exist_ok=True)
            stub.write_text("fixture", encoding="utf-8")
        for key in ("quality", "knowledge", "audit", "evolution"):
            self.add(read(ROOT / "departments" / key / "department.json"))

    def add(self, spec):
        folder = self.base / spec["id"]
        write(folder / "department.json", spec)
        (folder / "AGENTS.md").write_text("独立した検討", encoding="utf-8")
        place = folder / ".agents/skills" / spec["skill"]
        place.mkdir(parents=True)
        (place / "SKILL.md").write_text("---\nname: " + spec["skill"] + "\n---\n検討", encoding="utf-8")
        return folder

    def test_optional_declaration_and_removal(self):
        baseline = registry(self.root)
        self.assertEqual(set(baseline["departments"]), {"quality", "knowledge", "audit", "evolution"})
        spec = dict(baseline["departments"]["audit"], id="another", name="追加検討",
                    skill="eh-another", capability="advice")
        folder = self.add(spec)
        self.assertEqual(registry(self.root)["departments"]["another"], spec)
        # Move only our temporary fixture out of the search directory.
        folder.rename(self.root / "offline")
        self.assertEqual(registry(self.root), baseline)

    def test_departments_are_data(self):
        folder = self.add(dict(registry(self.root)["departments"]["audit"], id="extra",
                               skill="eh-extra", capability="advice"))
        (folder / "__init__.py").write_text("raise AssertionError()", encoding="utf-8")
        self.assertEqual(registry(self.root)["departments"]["extra"]["capability"], "advice")
        path = folder / "department.json"
        original = read(path)
        for change in ({"command": "anything"}, {"capability": "review"},
                       {"permissions": ["write"]}, {"skill": "../outside"},
                       {"id": "audit"}, {"depends": ["audit"]}, {"depends": ["unknown"]},
                       {"depends": ["registry", "registry"]}, {"version": 1}, {"inputs": []}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                write(path, {**original, **change})
                registry(self.root)

    def test_reference_must_be_present_and_nonempty(self):
        stub = self.root / read(self.index)["components"][0]["reference"]
        stub.write_bytes(b"")
        with self.assertRaises(ValueError):
            registry(self.root)
        stub.unlink()
        with self.assertRaises(ValueError):
            registry(self.root)

    def test_local_docs_are_mandatory(self):
        folder = self.base / "quality"
        for relative in ("AGENTS.md", ".agents/skills/eh-quality/SKILL.md", "department.json"):
            with self.subTest(relative=relative):
                path = folder / relative
                original = path.read_bytes()
                path.unlink()
                with self.assertRaises(ValueError):
                    registry(self.root)
                path.write_bytes(original)
        folder.rename(self.root / "missing")
        with self.assertRaises(ValueError):
            registry(self.root)

    def test_duplicate_keys_and_invalid_entries(self):
        path = self.base / "audit/department.json"
        body = path.read_text(encoding="utf-8")
        path.write_text('{"id":"audit",' + body[1:], encoding="utf-8")
        with self.assertRaises(ValueError):
            registry(self.root)
        path.write_text(body, encoding="utf-8")
        original = read(self.index)
        items = original["components"]
        for bad in [{"schema": True, "components": items},
                    {"schema": 1, "components": items + [items[0]]},
                    {"schema": 1, "components": []}]:
            with self.assertRaises(ValueError):
                write(self.index, bad)
                registry(self.root)
        for delta in ({"reference": "../other"}, {"reference": "C:/other"},
                      {"id": "quality"}, {"depends": ["unlisted"]}, {"id": "../file"}):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                write(self.index, {"schema": 1, "components": [{**items[0], **delta}, *items[1:]]})
                registry(self.root)

    def test_dependency_cycle(self):
        doc = read(self.index)
        a, b = doc["components"][:2]
        a["depends"], b["depends"] = [b["id"]], [a["id"]]
        write(self.index, doc)
        with self.assertRaisesRegex(ValueError, "循環"):
            registry(self.root)

    def test_linked_declaration_rejected(self):
        original = self.base / "quality/AGENTS.md"
        alternative = self.root / "other.md"
        try:
            alternative.hardlink_to(original)
        except OSError:
            self.skipTest("hard links unavailable")
        with self.assertRaises(ValueError):
            registry(self.root)


if __name__ == "__main__":
    unittest.main()
