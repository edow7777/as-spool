"""Exercise bundled code with neutral selections and a synthetic local catalog."""
import json
import subprocess
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ehlib.adapters import cards_list, cards_render, knowledge_summary
from ehlib import mcp
from ehlib.board import Board
from ehlib.contracts import code, note
from ehlib.demo import sample


class PrivacyTests(unittest.TestCase):
    def test_paths_and_normalized_labels(self):
        for value in ("「/etc/passwd」", "『~/sample』", "[../sample]", "path=/etc/passwd",
                      'path="/sample"', "【／sample】", "ａｐｉ＿ｋｅｙ：abc123", "ｃ：＼sample",
                      "token: 123", "パスワード: 短い", "cookie: 保存対象外 abc",
                      "token: 1000以上の出力で省略される\n", "prefix.cookie: 保存対象外",
                      "secret=x", "token=変更不要", "password: 保存対象外", "sk-sample"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as error:
                    note(value)
                self.assertNotIn(value, str(error.exception))

    def test_description_boundaries_and_mcp_input(self):
        args = dict(project="alpha", title="保存対象", scope="合成", claim="説明",
                    resolution="確認", reason="確認", evidence="合成試験")
        with patch.object(mcp, "invoke", return_value={"accepted": True}) as invoke:
            for value in ("max_token=1024", "設定は「max_token=1024」。", "max_token=1024 に制限",
                          "cookie: 保存対象外、token: 100以下で省略。",
                          "token: 4096以上は切り捨て。", "パスワード：変更不要",
                          "Cookie: 保存しない。認証情報：記録しない方針",
                          "出力条件　ＴＯＫＥＮ：１００以下で省略"):
                with self.subTest(value=value):
                    self.assertEqual(note(value), value)
                    params = dict(name="ewah_capture", arguments=dict(args, resolution=value))
                    self.assertFalse(mcp.call(None, params)["result"]["isError"])
                    self.assertEqual(invoke.call_args.args[-1]["resolution"], value)
            invoke.reset_mock()
            for value in ("認証情報：dummy-local-only", "sk-x", "max_token=1024x",
                          "cookie: 保存対象外、secret=x", "cookie: 保存しない dummy", "認証情報：記録しない方針、password=x", "token: 100以下で省略。ａｐｉ＿ｋｅｙ＝x",
                          "session_token: 100以下で省略", "token=max_token=1024", "max_token=1024 password=x"):
                with self.subTest(value=value):
                    with self.assertRaises(ValueError):
                        note(value)
                    params = dict(name="ewah_capture", arguments=dict(args, resolution=value))
                    reply = mcp.call(None, params)["result"]
                    self.assertTrue(reply["isError"])
                    self.assertNotIn(value, json.dumps(reply, ensure_ascii=False))
            invoke.assert_not_called()

    def test_tokens_in_notes_and_identifiers(self):
        for prefix in ("ghp_", "gho_", "ghs_", "github_pat_", "AKIA", "ASIA", "AIza", "xoxb-",
                       "eyJ" + "sample.payload."):
            value = prefix + "X" * 16
            for check in (code, note):
                with self.subTest(prefix=prefix, check=check.__name__), self.assertRaises(ValueError):
                    check(value)
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                note("合成例「" + value + "」")

    def test_rejected_input_never_reaches_journal_or_error(self):
        with TemporaryDirectory() as directory:
            state = Path(directory) / "state"
            board = Board(state)
            board.publish(sample())
            db = state / "exchange.sqlite3"
            before = db.read_bytes()
            for key, value in (("source", "ghp_" + "X" * 20),
                               ("goal", "ａｐｉ＿ｋｅｙ＝synthetic-sample")):
                with self.subTest(key=key):
                    data = dict(sample(), case="other", event="second")
                    data[key] = value
                    with self.assertRaises(ValueError) as error:
                        board.publish(data)
                    self.assertNotIn(value, str(error.exception))
                    self.assertNotIn("synthetic-sample", str(error.exception))
                    self.assertEqual(db.read_bytes(), before)

    def test_technical_text_stays_verbatim(self):
        for value in ("token: 1000以上の出力で省略される", "パスワード: 変更不要の方針",
                      "cookie: 保存対象外", "ＴＯＫＥＮ： ２０００以上で省略", "入力/出力", "ASIA-region"):
            with self.subTest(value=value):
                self.assertEqual(note(value), value)
        self.assertEqual(code("token-budget"), "token-budget")


class CardTests(unittest.TestCase):
    def test_catalog_and_unmeasured_plan(self):
        offered = cards_list()
        self.assertTrue({"001", "120", "D03"} <= offered.keys())
        self.assertTrue(all(isinstance(t, str) and t.strip() for t in offered.values()))
        selection = {"ids": ["001", "D03"], "omit": {"001": "原稿なし"},
                     "custom": ["変更前の条件を再現する"]}
        case = {"target": "試験\n# 見出し", "goal": "照合", "keep": "既存入力",
                "env": "合成", "change": "一覧", "before": "旧", "after": "新"}
        out = cards_render(selection, case)
        self.assertEqual(set(out), {"ids", "omit", "custom", "markdown"})
        self.assertEqual(out["ids"], ["D03"])
        self.assertEqual(out["omit"], selection["omit"])
        self.assertEqual(out["custom"], selection["custom"])
        self.assertEqual(selection["ids"], ["001", "D03"])
        self.assertIn("未確認 2件　対象外 1件", out["markdown"])
        for fragment in ("原稿なし", "既存入力", "変更前の条件を再現する",
                         "（対象外）", "（未確認）", "実測前", offered["D03"]):
            self.assertIn(fragment, out["markdown"])
        self.assertNotIn("\n# 見出し", out["markdown"])
        self.assertNotIn("（適合）", out["markdown"])

    def test_no_master_item(self):
        for ids, omit in [([], {}), (["001"], {"001": "不要"})]:
            request = dict(ids=ids, omit=omit)
            skipped = cards_render(dict(request, skip="適用条件なし"), {})
            self.assertEqual(skipped["ids"], [])
            self.assertIn("適用条件なし", skipped["markdown"])
            custom = cards_render(dict(request, custom=["別条件で確認"]), {})
            self.assertIn("未確認 1件", custom["markdown"])
            self.assertIn("別条件で確認", custom["markdown"])

    def test_invalid_replies(self):
        for bad in ({}, [], {"ids": "001"}, {"ids": [1]}, {"ids": ["001", "001"]},
                    {"ids": ["9999"]}, {"ids": ["9999"], "omit": {"9999": "外"}, "skip": "なし"},
                    {"ids": ["001"], "omit": {"D03": "外"}}, {"ids": ["001"], "omit": []},
                    {"ids": ["001"], "omit": {"001": " "}, "skip": "無"},
                    {"ids": ["001"], "omit": {"001": "外"}}, {"ids": ["001"], "out": "file"},
                    {"ids": ["001"], "skip": "無"}, {"ids": [], "skip": None},
                    {"ids": [], "custom": ["a", " a"]}, {"ids": [], "custom": ["\n"]},
                    {"ids": [], "custom": ["条件"], "skip": "無"}, {"ids": []}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cards_render(bad, {})
        with self.assertRaises(ValueError):
            cards_render({"ids": ["001"]}, {"target": 123})


class SummaryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.inventory = self.root / "inventory/projects.json"
        self.catalog = self.root / "index/insights.json"
        self.inventory.parent.mkdir()
        self.catalog.parent.mkdir()
        projects = [{"project_key": key, "label": key.upper()} for key in ("a", "b", "c")]
        self.inventory.write_text(json.dumps({"format": "ewah-public-v1", "projects": projects, "recall_groups": [["a", "b"]]}),
                                  encoding="utf-8")
        self.items = [dict(id=str(n), project_key=key, title="ticket", keywords=["alpha"],
                           claim="negative condition", resolution="inspect", status="historical",
                           scope="target only", unknowns=["current state"], observed_at="2026-01-01",
                           evidence_level="recorded", markdown_path="private-file.md",
                           source_thread_ids=["private-channel"], raw="private-log")
                      for n, key in enumerate(("a", "b", "c", "a", "b"))]
        self.save()

    def save(self):
        self.catalog.write_text(json.dumps({"items": self.items, "updated_at": "2026-01-02"}),
                                encoding="utf-8")

    def test_bad_groups_or_catalog_fail_without_returning_private_data(self):
        inventory = json.loads(self.inventory.read_text(encoding="utf-8"))
        for groups in (["a-b"], [{"a": 1, "c": 1}], [["a", "private-unknown"]], "abc"):
            self.inventory.write_text(json.dumps(dict(inventory, recall_groups=groups)), encoding="utf-8")
            with self.subTest(groups=groups), self.assertRaises(ValueError) as error:
                knowledge_summary(self.root, "a", ["alpha"])
            self.assertNotIn("private", str(error.exception))
        self.inventory.write_text(json.dumps(inventory), encoding="utf-8")
        self.items[-1]["keywords"] = "alpha"
        self.save()
        with self.assertRaises(ValueError):
            knowledge_summary(self.root, "a", ["alpha"])

    def test_checker_rejects_invalid_catalog_before_opening_markdown(self):
        scripts = Path(__file__).resolve().parents[1] / "knowledge/scripts"
        self.items = [dict(self.items[0], failed_attempts=[], evidence=[], related_ids=[],
                           supersedes=[], reviewed_at="2026-01-02")]
        self.save()
        (self.root / "private-file.md").write_text("0 negative condition inspect private-channel",
                                                   encoding="utf-8")

        def check(status):
            proc = subprocess.run([sys.executable, "-B", "-X", "utf8", scripts / "check-index.py",
                                   "--root", self.root, "--query", "alpha"], capture_output=True, encoding="utf-8", timeout=20)
            self.assertEqual(proc.returncode, status)
            self.assertEqual(proc.stderr, "")
            result = json.loads(proc.stdout)
            self.assertEqual(result["ok"], status == 0)
            if status:
                self.assertEqual(result["error"]["code"], "invalid_catalog")
                self.assertEqual(result["queries"], [])
                self.assertNotIn("private", proc.stdout)
                self.assertNotIn(str(self.root), proc.stdout)
            return result

        self.assertEqual(len(check(0)["queries"][0]["hits"]), 1)
        original = self.inventory.read_text(encoding="utf-8")
        self.inventory.write_text(json.dumps(dict(json.loads(original), recall_groups=["a-b"])),
                                  encoding="utf-8")
        check(1)
        self.inventory.write_text(original, encoding="utf-8")
        for field, value in [("claim", ["private"]), ("keywords", "alpha"), ("evidence", [1])]:
            with self.subTest(field=field), patch.dict(self.items[0], {field: value}):
                self.save()
                check(1)

    def test_scoped_summary_and_data_only(self):
        (self.root / "scripts").mkdir()
        (self.root / "scripts/recall.py").write_text("raise AssertionError()", encoding="utf-8")
        reads = []
        read = Path.read_text

        def limited(path, *args, **kwargs):
            self.assertIn(path, [self.inventory, self.catalog])
            reads.append(path)
            return read(path, *args, **kwargs)

        with patch.object(Path, "read_text", limited):
            out = knowledge_summary(self.root, "A", ["TICKET alpha", "alternate"])
        self.assertEqual(reads, [self.inventory, self.catalog])
        self.assertEqual(set(out), {"hits", "total_match_count", "updated_at"})
        self.assertEqual(out["total_match_count"], 4)
        self.assertEqual([h["id"] for h in out["hits"]], ["0", "1", "3"])
        self.assertEqual(out["hits"][0]["unknowns"], ["current state"])
        self.assertEqual(out["hits"][0]["claim"], "negative condition")
        self.assertTrue(all(h["source_rechecked"] is False for h in out["hits"]))
        self.assertNotIn("private-", json.dumps(out))
        self.assertEqual(knowledge_summary(self.root, "a", ["absent"])["hits"], [])

    def test_superseded_primary_cannot_hide_in_scope_current_match(self):
        for i in (0, 1, 3):
            self.items[i]["status"] = "superseded"
        self.items[4].update(status="current", keywords=[], scope="except restore")
        self.save()
        out = knowledge_summary(self.root, "a", ["alpha", "restore"])
        self.assertEqual(out["total_match_count"], 4)
        self.assertEqual([(h["id"], h["status"]) for h in out["hits"]],
                         [("4", "current"), ("0", "superseded"), ("1", "superseded")])
        self.assertEqual(out["hits"][0]["scope"], "except restore")
        self.assertTrue(all(h["source_rechecked"] is False for h in out["hits"]))
        self.assertEqual([h["id"] for h in knowledge_summary(self.root, "a", ["alpha"])["hits"]],
                         ["0", "1", "3"])

    def test_missing_and_sensitive_values(self):
        self.items[0].update(claim=r"C:\private\path", resolution="Authorization: Bearer private-key",
                             title="private-person@example.invalid", unknowns=["user_id=private-id"])
        self.items[1].update(scope="00000000-0000-0000-0000-000000000000", resolution=None)
        self.save()
        out = knowledge_summary(self.root, "a", ["alpha"])
        self.assertNotIn("private", json.dumps(out))
        self.assertIsNone(out["hits"][1]["scope"])
        self.assertEqual(out["hits"][0]["summary_missing_fields"], [])
        self.assertEqual(out["hits"][0]["suppressed_fields"], {
            key: "privacy_filter" for key in ("claim", "resolution", "title", "unknowns")})
        self.assertEqual(out["hits"][1]["summary_missing_fields"], ["resolution"])
        self.assertEqual(out["hits"][1]["suppressed_fields"], {"scope": "privacy_filter"})

    def test_suppression_per_field_preserves_catalog_and_safe_text(self):
        self.items[0].update(claim="cookie: 保存対象外", resolution="「/private」",
                             unknowns=["safe", "ａｐｉ＿ｋｅｙ＝private"])
        self.catalog.write_text(json.dumps({"items": self.items, "updated_at": "path=/private"}),
                                encoding="utf-8")
        original = self.catalog.read_bytes()
        out = knowledge_summary(self.root, "a", ["alpha"])
        self.assertEqual(self.catalog.read_bytes(), original)
        self.assertNotIn("private", json.dumps(out, ensure_ascii=False))
        self.assertIsNone(out["updated_at"])
        self.assertEqual(out["suppressed_fields"], {"updated_at": "privacy_filter"})
        hit = out["hits"][0]
        self.assertEqual(hit["claim"], self.items[0]["claim"])
        self.assertIsNone(hit["unknowns"])
        self.assertIsNone(hit["resolution"])
        self.assertEqual(hit["summary_missing_fields"], [])
        self.assertEqual(hit["suppressed_fields"], {"resolution": "privacy_filter",
                                                    "unknowns": "privacy_filter"})

    def test_invalid_scope_query_or_catalog_does_not_echo_root(self):
        for project, queries in [("", ["test"]), ("?", ["a"]), ("a", ["x", "y", "z"]),
                                 ("a", [" "]), ("a", []), ("a", "a"), ("a", [None])]:
            with self.subTest(project=project, queries=queries), self.assertRaises(ValueError):
                knowledge_summary(self.root, project, queries)
        self.catalog.write_text("{", encoding="utf-8")
        for root in [self.root, self.root / "missing"]:
            with self.assertRaises(ValueError) as err:
                knowledge_summary(root, "a", ["test"])
            self.assertNotIn(str(self.root), str(err.exception))


if __name__ == "__main__":
    unittest.main()
