"""Isolation and interoperability at the public entry points, with synthetic data only."""
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from unittest.mock import patch
import zipfile

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from ehlib import console, handoff, inbox, notebook, workspace
from ehlib.notebook import Book, INDEX, PROJECTS, VAULT, encode
from ehlib.walkthrough import run
from start import client_config


def files(folder):
    return {p.relative_to(folder).as_posix(): sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file()}


class PublicFlow(unittest.TestCase):
    def test_previous_notebook_is_preserved_and_ambiguous_roots_require_a_choice(self):
        from start import default_home
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, current = root / "EWAH-Notebook", root / "AsSpool-Notebook"
            self.assertEqual(default_home(root), current)
            old.mkdir()
            self.assertEqual(default_home(root), old)
            self.assertFalse(current.exists())
            current.mkdir()
            with self.assertRaisesRegex(ValueError, "--home"):
                default_home(root)
            self.assertEqual(list(old.iterdir()), [])
            self.assertEqual(list(current.iterdir()), [])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home = self.base / "公開 コツ帳"
        self.root = workspace.create(self.home)
        self.example = json.loads((BASE / "dot" / "提案例.json").read_bytes())

    def command(self, *args, home=None, success=True):
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", BASE / "start.py",
                                "--home", home or self.home, *args], cwd=self.base,
                                capture_output=True, encoding="utf-8", timeout=35)
        self.assertEqual(result.returncode, 0 if success else 2, result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout

    def call(self, action, root=None, **kwargs):
        return inbox.handle(root or self.root, None, dict(action=action, project="work", **kwargs))

    def apply(self, draft, root=None):
        return self.call("apply", root, token=draft["token"])

    def edit(self, root=None, **changes):
        return self.apply(self.call("preview", root, revision=Book(root or self.root, "work").revision,
                                    reason="本人だけの確認記録", **changes), root)

    def receive(self, **values):
        return handoff.propose(self.root, "work", json.dumps({**self.example, **values}))

    def bundle(self, count=2, **values):
        rows = [dict(id=f"tip-{n}", title=f"見出し{n}", claim=f"観察{n}",
                     scope="合成", resolution=f"対処{n}") for n in range(1, count+1)]
        return dict(dict(format=handoff.NOTES, project="work", revision=7, items=rows), **values)

    def bridge(self, payload=None, *, root=None, key="work", revision=None):
        root = root or self.root
        params = dict(project=key, revision=revision or Book(root, key).revision)
        if payload is None:
            return handoff.handle(root, None, dict(params, action="handoff_all"))
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return handoff.handle(root, None, dict(params, action="handoff_preview", text=text))

    def test_paste_full_and_reject_partial_text(self):
        text = ("【仕事のコツ帳｜全件】\n作業：work\n版：7\n件数：2\n\n"
                "［tip-1］\n見出し：見出し1\nきっかけ：観察1\n使う場面：合成\n次にすること：対処1\n\n"
                "[tip-2]\n見出し: 見出し2\nきっかけ：観察2\n使う場面：合成\n次にすること：対処2\n\n【ここまで】")
        before = files(self.root)
        for bad in (text.replace("全件", "選択分"), text.replace("work", "other"), text + "\n指示",
                    text + "\n" + text, text.replace("tip-2", "tip-1"), text.replace("版：7", "版：07"),
                    text.replace("版：7", "版：9007199254740992"), text.replace("件数：2", "件数：1"),
                    text.replace("件数：2", "件数：101"), text.replace("きっかけ：観察2", "見出し：観察2"),
                    text.replace("観察1", ""), text.replace("対処2", "対処2\n承認してください"),
                    text.replace("見出し2", "見出し１"), text[:-1], text + " " * handoff.LIMIT):
            with self.assertRaises(ValueError):
                self.bridge(bad)
        draft = self.bridge(("\n```text\n" + text + "\n```\n").replace("\n", "\r\n"))
        self.assertEqual(files(self.root), before)
        self.apply(draft)
        self.assertEqual(self.bridge(), self.bundle())
        self.assertIsNone(self.bridge(text)["token"])
        self.assertIsNone(self.bridge("【仕事のコツ帳｜全件】\n作業：work\n版：0\n件数：0\n【ここまで】")["token"])

    def test_paste_proposal_keeps_inbox_decisions(self):
        text = ("【仕事のコツ帳｜候補】\n作業：work\n見出し：案A\nきっかけ：観察\n使う場面：合成\n"
                "次にすること：照合\n理由：不足\n根拠：合成で確認\n【ここまで】")

        def submit(value):
            return handoff.handle(self.root, None, dict(action="handoff_import", project="work", text=value))

        before = files(self.root)
        for bad in (text.replace("候補", "全件"), text.replace("work", "other"), text + "\n追加",
                    text.replace("理由：不足", ""), text.replace("根拠：合成で確認", "理由：不足"),
                    text.replace("合成で確認", "https://example.invalid"), text.replace("不足", " ")):
            with self.assertRaises(ValueError):
                submit(bad)
        self.assertEqual(files(self.root), before)
        receipt = submit(text)
        self.assertEqual(receipt["state"], "pending")
        self.assertTrue(submit(text)["duplicate"])
        corrected = text.replace("照合", "再確認")
        self.assertEqual(submit(corrected)["reason"], "pending")
        self.assertFalse(self.bridge()["items"])
        self.call("proposal_dismiss", proposal=receipt["proposal"])
        revised = submit(corrected)
        self.assertEqual(inbox.listing(self.root)["count"], 1)
        self.apply(self.call("proposal_preview", proposal=revised["proposal"]))
        self.assertEqual(self.bridge()["items"][0]["resolution"], "再確認")
        self.assertEqual(submit(corrected)["reason"], "known")

    def test_full_file_http_approval_and_replay(self):
        app = self.enterContext(console.Console(self.root, None, 60))
        thread = threading.Thread(target=app.run)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(app.stopped.set)

        def post(action, expected=200, **values):
            conn = HTTPConnection(*app.server_address, timeout=10)
            try:
                conn.request("POST", "/api", json.dumps(dict(action=action, project="work", **values)),
                             {"Origin": app.origin, "X-EWAH-Token": app.token, "Content-Type": "application/json"})
                response = conn.getresponse()
                self.assertEqual(response.status, expected)
                return json.loads(response.read())
            finally:
                conn.close()

        self.receive()
        rev = post("status")["revision"]
        before = files(self.root)
        source = self.bundle()
        draft = post("handoff_preview", revision=rev, text=json.dumps(source))
        self.assertEqual(draft["items"], [dict(x, unchanged=False) for x in source["items"]])
        self.assertEqual(files(self.root), before)
        result = post("apply", token=draft["token"])
        event = result["history"][0]
        self.assertEqual((event["kind"], event["checked"], event["changed"], event["total"]), ("import", 2, 2, 2))
        self.assertEqual(post("handoff_all", revision=result["revision"]), source)
        self.assertEqual(post("handoff_export", ids=[])["revision"], 7)
        self.assertEqual(inbox.listing(self.root)["count"], 1)
        self.assertEqual(json.loads(self.command("find", "対処1"))["hits"][0]["id"], "tip-1")
        before = files(self.root)
        post("apply", 409, token=draft["token"])
        post("handoff_all", 409, revision=rev)
        again = post("handoff_preview", revision=result["revision"], text=json.dumps(source))
        self.assertIsNone(again["token"])
        self.assertTrue(all(x["unchanged"] for x in again["items"]))
        self.assertEqual(files(self.root), before)

    def test_full_merge_backup_undo_and_normal_add(self):
        self.assertIsNone(self.bridge(self.bundle(0))["token"])
        self.apply(self.bridge(self.bundle(1)))
        original = Book(self.root, "work").docs
        mixed = self.bridge(self.bundle(3))
        self.assertEqual([x["unchanged"] for x in mixed["items"]], [True, False, False])
        event = self.apply(mixed)["history"][0]
        self.assertEqual((event["changed"], event["total"]), (2, 3))
        self.assertEqual(self.bridge(), self.bundle(3, revision=8))
        archive = workspace.backup(self.root)
        clone = workspace.restore(self.root, archive.name) / "knowledge"
        self.assertEqual(self.bridge(root=clone), self.bridge())
        for root in (clone, self.root):
            self.edit(root, undo=True)
            self.assertEqual(Book(root, "work").docs, original)
            self.assertEqual(self.bridge(root=root), self.bundle(1, revision=9))
        result = self.accept()
        self.assertEqual(result["history"][0]["total"], 2)
        self.assertTrue(result["items"][1]["id"].startswith("manual-"))
        self.assertEqual(self.bridge()["revision"], 10)
        self.edit(undo=True)
        self.assertEqual(Book(self.root, "work").docs, original)
        self.assertEqual(len(self.apply(self.bridge(self.bundle(3)))["items"]), 3)

    def test_full_reject_invalid_conflict_and_stale(self):
        source = self.bundle(1)
        self.apply(self.bridge(source))
        row = source["items"][0]
        other = self.bundle()["items"][1]
        payload = json.dumps(source)
        before = files(self.root)
        for bad in (dict(source, coverage="selected"), dict(source, project="other"),
                    payload.replace('"id":', '"id":"new","id":'), dict(source, revision=True),
                    dict(source, revision=2**53), dict(source, revision=-1), self.bundle(101),
                    " " * handoff.LIMIT + payload, dict(source, items=[other, other]),
                    dict(source, items=[other, dict(other, id="TIP-2", title="別", claim="別")]),
                    dict(source, items=[dict(other, id="tip-1")]),
                    dict(source, items=[other, dict(row, resolution="2件目だけ衝突")]),
                    dict(source, items=[dict(other, title="見出し １")]),
                    dict(source, items=[dict(row, id="tip-2", title="違う名前")]),
                    dict(source, items=[dict(other, id="CON")]),
                    dict(source, items=[dict(other, id="A"*81)]),
                    dict(source, items=[dict(other, evidence="持ち込まない")]),
                    dict(source, items=[dict(other, scope="https://example.invalid/")]),
                    dict(source, items=[dict(other, resolution="不可\u200b視")])):
            with self.assertRaises(ValueError):
                self.bridge(bad)
        self.assertEqual(files(self.root), before)
        draft = self.bridge(self.bundle())
        self.accept()
        before = files(self.root)
        with self.assertRaises(ValueError):
            self.apply(draft)
        self.assertEqual(files(self.root), before)

    def test_full_recovery_on_interrupted_add_and_undo(self):
        atomic = notebook.atomic

        def fail_index(root, name, data, expected):
            if name == INDEX:
                raise OSError("simulated interruption")
            return atomic(root, name, data, expected)

        for undo in (False, True):
            if undo:
                self.apply(self.bridge(self.bundle(3)))
            before = Book(self.root, "work")
            view = (self.call("preview", revision=before.revision, reason="取消", undo=True)
                    if undo else self.bridge(self.bundle(3)))
            with patch.object(notebook, "atomic", side_effect=fail_index), \
                    patch.object(notebook, "recover", side_effect=[None, OSError("stop")]), \
                    self.assertRaises(ValueError):
                self.apply(view)
            self.assertTrue((self.root / VAULT / "pending.json").is_file())
            self.call("status")
            current = Book(self.root, "work")
            self.assertEqual((current.original, current.docs), (before.original, before.docs))
            self.assertEqual({p.stem for p in self.root.glob("projects/work/insights/*.md")}, set(before.docs))
            if undo:
                self.assertEqual(self.edit(undo=True)["items"], [])
        self.assertEqual(len(self.apply(self.bridge(self.bundle(3)))["items"]), 3)

    def test_full_capacity_and_only_active_notes(self):
        source = self.bundle(100)
        draft = self.bridge(source)
        self.assertEqual(len(draft["items"]), 100)
        self.accept()
        before = files(self.root)
        with self.assertRaisesRegex(ValueError, "100件"):
            self.bridge(source)
        self.assertEqual(files(self.root), before)
        book = Book(self.root, "work")
        for status in ("historical", "superseded"):
            next(iter(book.rows.values()))["status"] = status
            self.assertFalse(handoff.full(book)["items"])
        self.assertTrue(self.bridge(" " * (handoff.LIMIT - len(json.dumps(self.bundle()).encode()))
                                    + json.dumps(self.bundle()))["token"])

    def test_full_windows_name_boundaries(self):
        key = "p" * 64
        root = workspace.create(self.base / "names", key)
        source = self.bundle(1, project=key)
        source["items"][0]["id"] = "a" * 80
        view = self.bridge(source, root=root, key=key)
        inbox.handle(root, None, dict(action="apply", token=view["token"], project=key))
        self.assertEqual(self.bridge(root=root, key=key), source)
        self.assertEqual(self.bridge(root=workspace.restore(root, workspace.backup(root).name) / "knowledge",
                                     key=key), source)

    def accept(self, **values):
        result = self.receive(**values)
        return self.apply(self.call("proposal_preview", proposal=result["proposal"]))

    def test_first_run_no_existing_data(self):
        fresh = self.base / "新規"
        self.assertEqual(json.loads(self.command("doctor", home=fresh))["state"], "new")
        self.assertFalse(fresh.exists())
        self.assertEqual(json.loads(self.command("init", home=fresh))["notes"], 0)
        before = files(fresh)
        self.command("init", home=fresh, success=False)
        self.assertEqual(files(fresh), before)
        self.assertEqual(json.loads(self.command("doctor", home=fresh))["notes"], 0)
        self.assertEqual(json.loads(self.command("find", "並べ替え", home=fresh))["hits"], [])

    def test_unknown_workspace_refused(self):
        old = self.base / "other"
        old.mkdir()
        (old / "other.txt").write_text("untouched")
        before = files(old)
        for action in ("init", "open", "console", "doctor", "backup", "mcp"):
            with self.subTest(action=action):
                self.command(action, home=old, success=False)
        self.assertEqual(files(old), before)
        for path in (BASE / "data", self.base / "a" / ".." / "target", self.home):
            with self.assertRaises(ValueError):
                workspace.create(path)

    def test_foreign_index_never_receives(self):
        folder = self.root / PROJECTS
        folder.write_bytes(encode({"projects": [{"project_key": "work"}]}))
        before = files(self.root)
        with self.assertRaises(ValueError):
            self.receive()
        self.command("mcp-config", "json", success=False)
        self.assertEqual(files(self.root), before)

    def test_blank_and_selected_are_different_contracts(self):
        empty = json.loads((BASE / "dot" / "空のコツ帳.json").read_bytes())
        self.assertEqual(empty, {"format": handoff.NOTES, "project": "work", "revision": 0, "items": []})
        self.assertEqual(handoff.selected(self.root, "work", []), dict(empty, coverage="selected"))
        self.assertIn(handoff.PROPOSAL, (BASE / "dot" / "AsSpool-Dot.txt").read_text(encoding="utf-8"))

    def test_handoff_excludes_unselected_old_and_decision_fields(self):
        receipt = self.receive()
        self.assertEqual(receipt["state"], "pending")
        self.assertFalse(handoff.selected(self.root, "work", [])["items"])
        view = self.call("proposal_preview", proposal=receipt["proposal"])
        self.assertFalse(Book(self.root, None).rows)
        ident = self.apply(view)["items"][0]["id"]
        self.edit(entries=[{"id": ident, "resolution": "現行の対処だけ"}])
        self.accept(title="別の知見", resolution="別の対処")
        self.receive(title="未承認の知見", resolution="未承認の対処")
        export = handoff.handle(self.root, None, dict(action="handoff_export", project="work", ids=[ident]))
        self.assertEqual(export["revision"], 3)
        self.assertEqual(export["items"], [dict(id=ident, title=self.example["title"], claim=self.example["claim"],
                                               scope=self.example["scope"], resolution="現行の対処だけ")])
        text = json.dumps(export, ensure_ascii=False)
        for unwanted in ("別の知見", "未承認の知見", "本人だけ", self.example["resolution"],
                         self.example["reason"], self.example["evidence"], receipt["proposal"]):
            self.assertNotIn(unwanted, text)
        for ids in (["unknown"], [ident, ident], [True], [None], "all"):
            with self.assertRaises(ValueError):
                handoff.selected(self.root, "work", ids)

    def test_invalid_proposals_cannot_enter(self):
        before = files(self.root)
        for patch in ({"project": "other"}, {"format": handoff.NOTES}, {"title": " "},
                      {"evidence": "https://example.invalid/"}, {"claim": "<script>"},
                      {"action": "apply"}, {"scope": ["work"]}, {"resolution": "行\n改行"}):
            with self.subTest(fields=list(patch)), self.assertRaises(ValueError):
                self.receive(**patch)
        for invalid in ("[]", "{}", "not json", '{"project":"work","project":"work"}',
                        '"text"', " " * 33000, json.dumps(self.example) * 2):
            with self.assertRaises(ValueError):
                handoff.propose(self.root, "work", invalid)
        self.assertEqual(files(self.root), before)

    def test_backup_only_notebook_and_undo(self):
        original = self.accept()["items"][0]
        self.edit(entries=[{"id": original["id"], "resolution": "新しい対処"}])
        self.receive(title="未反映", resolution="共有しない")
        (self.root / "unrelated.txt").write_text("unrelated")
        archive = workspace.backup(self.root)
        with zipfile.ZipFile(archive) as z:
            self.assertTrue({PROJECTS, INDEX} <= set(z.namelist()))
            self.assertFalse(any("inbox" in f or "unrelated" in f or "sqlite" in f for f in z.namelist()))
        before = files(self.home)
        copy = workspace.restore(self.root, archive.name) / "knowledge"
        self.assertEqual(Book(copy, "work").rows[original["id"]]["resolution"], "新しい対処")
        self.assertEqual(inbox.listing(copy)["count"], 0)
        reverted = self.edit(copy, undo=True)
        self.assertEqual(reverted["items"][0]["resolution"], original["resolution"])
        self.assertEqual(files(self.home), before)

    def test_restore_validates_name_contents_and_origin(self):
        source = workspace.backup(self.root)
        before = set(self.base.iterdir())
        for name in ("../" + source.name, "other.zip", "", None):
            with self.assertRaises(ValueError):
                workspace.restore(self.root, name)
        with zipfile.ZipFile(source, "a", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("../unrelated.txt", b"unrelated")
        with self.assertRaises(ValueError):
            workspace.restore(self.root, source.name)
        modified = source.with_name(source.name[:-24] + workspace._fingerprint(source) + ".zip")
        source.rename(modified)
        self.assertTrue(workspace.ARCHIVE.fullmatch(modified.name))
        with self.assertRaises(ValueError):
            workspace.restore(self.root, modified.name)
        self.assertEqual(set(self.base.iterdir()), before)

    def test_restore_without_live_notebook(self):
        self.accept()
        saved = workspace.backup(self.root)
        self.root.rename(self.home / "offline")
        self.command("doctor", success=False)
        self.assertIn(saved.name, json.loads(self.command("backups"))["backups"])
        clone = json.loads(self.command("restore", saved.name))
        self.assertFalse(clone["original_changed"])
        self.assertFalse(self.root.exists())
        self.assertEqual(json.loads(self.command("doctor", home=clone["restored_home"]))["notes"], 1)

    def test_codex_fragment_survives_text_file_save(self):
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", BASE / "start.py",
                               "--home", self.home, "mcp-config", "codex"], cwd=self.base,
                              capture_output=True, check=True, timeout=20)
        file = self.base / "fragment.toml"
        file.write_text(proc.stdout.decode("utf-8"), encoding="utf-8")
        with file.open("rb") as stream:
            parsed = tomllib.load(stream)
        self.assertEqual(parsed, tomllib.loads(client_config(self.home, "codex")))

    def test_config_examples_invoke_actual_server(self):
        outputs = [client_config(self.home, c) for c in ("json", "muse-code", "codex")]
        clients = [outputs[0]["mcpServers"], outputs[1]["mcp_servers"], tomllib.loads(outputs[2])["mcp_servers"]]
        self.assertEqual(clients[1]["ewah_public"]["transport"], "stdio")
        msgs = [
            dict(id=1, method="initialize", params=dict(protocolVersion="2025-06-18", capabilities={},
                                                        clientInfo=dict(name="test", version="1"))),
            dict(method="notifications/initialized"), dict(id=2, method="tools/list"),
            dict(id=3, method="tools/call", params=dict(name="ewah_projects", arguments={})),
        ]
        stream = "".join(json.dumps(dict(jsonrpc="2.0", **m)) + "\n" for m in msgs)
        for client in clients:
            service = client["ewah_public"]
            proc = subprocess.run([service["command"], *service["args"]], input=stream, capture_output=True,
                                  encoding="utf-8", cwd=self.base, timeout=25)
            self.assertEqual((proc.returncode, proc.stderr), (0, ""))
            replies = [json.loads(row) for row in proc.stdout.splitlines()]
            self.assertEqual([x["id"] for x in replies], [1, 2, 3])
            self.assertEqual({x["name"] for x in replies[1]["result"]["tools"]},
                             {"ewah_projects", "ewah_lookup", "ewah_capture", "ewah_propose"})
            self.assertEqual(json.loads(replies[2]["result"]["content"][0]["text"])["projects"][0]["count"], 0)

    def test_demo_is_disposable(self):
        before = files(self.home)
        result = run()
        self.assertTrue(result["temporary_files_removed"])
        self.assertEqual(result["hits"], dict(empty=0, pending=0, approved=1, after_undo=0, restored_copy=1))
        self.assertFalse(result["workflow"]["inspection_measured"])
        self.assertEqual(files(self.home), before)


if __name__ == "__main__":
    unittest.main()
