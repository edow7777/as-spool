"""Release structure is allow-listed and tested independently of working data."""
from html.parser import HTMLParser
from pathlib import Path
import re
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import release


class LocalPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.ids, self.policies = [], [], []

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        for key in ("href", "src", "action"):
            if key in data:
                self.links.append(data[key])
        if "id" in data:
            self.ids.append(data["id"])
        if tag == "meta" and data.get("http-equiv", "").lower() == "content-security-policy":
            self.policies.append(data.get("content", ""))


class StarterTests(unittest.TestCase):
    def test_brand_is_consistent_in_both_archives_and_management(self):
        from ehlib.brand import DISPLAY_NAME, FILE_STEM
        self.assertEqual((DISPLAY_NAME, FILE_STEM), ("A’s Spool", "AsSpool"))
        for rel in ("README.md", "はじめに.html", "dot/はじめに.txt", "dot/コツ帳.html",
                    "dot/AsSpool-Dot.txt", "ui/console.html"):
            s = (release.ROOT / rel).read_text("utf-8")
            self.assertIn(DISPLAY_NAME, s, rel)
            self.assertNotIn("EWAH-Dot.txt", s, rel)
        page = (release.ROOT / "ui/console.html").read_text("utf-8")
        self.assertIn("<title>A’s Spool 公開版", page)
        for rel in ("はじめに.html", "dot/コツ帳.html"):
            self.assertIn("A’s Spool</h1>", (release.ROOT / rel).read_text("utf-8"))
        self.assertIn('<div class="edition"><b>A’s Spool</b>公開版</div>', page)
        self.assertTrue({"installer/Setup.cs", "installer/build.py"} <= release.paths())
        self.assertNotIn("installer/Setup.cs", release.DOT)


    def test_start_here_and_guide_match_this_release(self):
        for rel in ("README.md", "はじめに.html", "dot/はじめに.txt", "dot/コツ帳.html"):
            self.assertIn(release.VERSION, (release.ROOT / rel).read_text("utf-8"), rel)
        for name in ("Start.cmd", "Start-App.cmd"):
            self.assertIn(name, (release.ROOT / "はじめに.html").read_text("utf-8"))
            self.assertIn(name, release.paths())
        self.assertIn("open", (release.ROOT / "Start.cmd").read_text("ascii"))
        self.assertIn("Start.cmd --app", (release.ROOT / "Start-App.cmd").read_text("ascii"))

    def test_no_remote_dependencies_or_duplicate_controls(self):
        for rel in ("はじめに.html", "dot/コツ帳.html", "ui/console.html"):
            page = LocalPage()
            page.feed((release.ROOT / rel).read_text("utf-8"))
            self.assertEqual(len(page.ids), len(set(page.ids)), rel)
            if rel != "ui/console.html":
                self.assertEqual(len(page.policies), 1)
                self.assertIn("default-src 'none'", page.policies[0])
            for link in page.links:
                self.assertNotRegex(link, "[:?]|^/|^[.][.]")
                self.assertIn(((release.ROOT / rel).parent / link).relative_to(release.ROOT).as_posix(),
                              release.paths(), link)
            if rel == "dot/コツ帳.html":
                self.assertFalse(page.links)
                self.assertIn("connect-src 'none'", page.policies[0])

    def test_transfer_wording_agrees(self):
        texts = [(release.ROOT / p).read_text("utf-8") for p in ("dot/コツ帳.html", "ui/console.html")]
        snippets = [re.search(r"const intro=['\x22]([^'\x22]+)['\x22]", s) for s in texts]
        self.assertTrue(all(snippets))
        self.assertEqual(snippets[0][1], snippets[1][1])
        self.assertIn("選択分", snippets[0][1])
        self.assertIn("該当なし", snippets[0][1])
        guide = (release.ROOT / "dot" / "AsSpool-Dot.txt").read_text("utf-8")
        for word in ("【仕事のコツ帳｜全件】", "【仕事のコツ帳｜候補】", "【ここまで】"):
            self.assertIn(word, guide)
        for hint in ("【変更】", "【そのまま】", "10:30"):
            self.assertNotIn(hint, guide)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "app"
        for rel in release.paths():
            target = self.source / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"synthetic\r\n" if rel.endswith(".cmd") else b"synthetic\n")
        release.refresh(self.source)

    def test_whitelist_rejects_unknown_missing_and_modified(self):
        other = self.source / "notes.json"
        other.write_text("unexpected")
        with self.assertRaises(ValueError):
            release.refresh(self.source)
        other.unlink()
        known = self.source / "eh.py"
        known.write_text("change")
        with self.assertRaises(ValueError):
            release.verify(self.source)
        known.unlink()
        with self.assertRaises(ValueError):
            release.refresh(self.source)

    def test_git_line_endings_are_checked_before_refresh(self):
        rules = (release.ROOT / ".gitattributes").read_text("utf-8").splitlines()
        self.assertIn("* text=auto eol=lf", rules)
        self.assertIn("*.cmd text eol=crlf", rules)
        manifest = self.source / release.MANIFEST
        recorded = manifest.read_bytes()
        for name, wrong in (("Start.cmd", b"a\nb\r\n"), ("Start-App.cmd", b"a\rb"),
                            ("README.md", b"a\r\n"), ("ehlib/store.py", b"a\rb\n")):
            with self.subTest(name=name):
                target = self.source / name
                previous = target.read_bytes()
                target.write_bytes(wrong)
                with self.assertRaisesRegex(ValueError, "改行"):
                    release.refresh(self.source)
                with self.assertRaisesRegex(ValueError, "改行"):
                    release.verify(self.source)
                self.assertEqual(manifest.read_bytes(), recorded)
                self.assertEqual(target.read_bytes(), wrong)
                target.write_bytes(previous)
        release.verify(self.source)

    def test_manifest_and_links(self):
        f = self.source / release.MANIFEST
        data = json.loads(f.read_bytes())
        data["version"] = "wrong"
        f.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            release.verify(self.source)
        release.refresh(self.source)
        os.link(self.source / "README.md", self.root / "copy")
        with self.assertRaises(ValueError):
            release.verify(self.source)

    def test_clean_archives_are_reproducible(self):
        history = self.source / ".git"
        history.mkdir()
        (history / "config").write_text("not part of an export")
        a, b = self.root / "a", self.root / "b"
        a.mkdir()
        b.mkdir()
        self.assertEqual(release.build(a, self.source), release.build(b, self.source))
        self.assertEqual(len(list(a.glob("*.zip"))), 2)
        for path in a.glob("*.zip"):
            with zipfile.ZipFile(path) as archive:
                self.assertFalse(any(".git" in Path(p).parts for p in archive.namelist()))
                if path.name.startswith("AsSpool-Dot-"):
                    self.assertEqual(sorted(archive.namelist()),
                                     sorted("AsSpool-Dot/" + Path(n).name for n in release.SHARED | release.DOT))
                else:
                    self.assertEqual(set(archive.namelist()), {"AsSpool/" + p for p in release.paths() | {release.MANIFEST}})
        with self.assertRaises(ValueError):
            release.build(a, self.source)


if __name__ == "__main__":
    unittest.main()
