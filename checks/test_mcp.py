"""MCP stdio boundary tests. No live notebook, user profile or network."""
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "checks")]
import test_notebook
from ehlib import mcp


def packet(method, ident=None, **params):
    msg = dict(jsonrpc="2.0", method=method, params=params)
    if ident is not None:
        msg["id"] = ident
    return json.dumps(msg, ensure_ascii=False).encode() + b"\n"


INIT = packet("initialize", 0, protocolVersion="2025-06-18", capabilities={},
              clientInfo=dict(name="synthetic", version="1"))
READY = packet("notifications/initialized")
PROPOSAL = dict(project="alpha", revision="b" * 64, id="one", resolution="提案内容",
                reason="再確認したため", evidence="合成試験で確認", request_id="retry-001")
COMMON = {k: PROPOSAL[k] for k in ("project", "resolution", "reason", "evidence")}
NEW = dict(COMMON, title="再確認手順", claim="再現した条件", scope="合成試験内")
EXISTING = dict(COMMON, id="one", revision=PROPOSAL["revision"])


class MCPTests(unittest.TestCase):
    def setUp(self):
        self.case = test_notebook.NotebookTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.root = self.case.root

    def exchange(self, payload):
        with patch.object(sys, "stdin") as source, patch.object(sys, "stdout") as target:
            source.buffer = io.BytesIO(payload)
            target.buffer = io.BytesIO()
            mcp.serve(self.root)
            raw = target.buffer.getvalue()
        return [json.loads(line) for line in raw.splitlines()]

    def test_empty_work_capture_over_stdio_requires_owner(self):
        from ehlib import inbox
        self.root = self.root.parent / "fresh"
        self.case.write(self.root / "inventory/projects.json", {
            "format": "ewah-public-v1", "projects": [{"project_key": "work", "label": "work"}]})
        index = self.root / "index/insights.json"
        self.case.write(index, {"items": [], "updated_at": "2026-01-02T00:00:00Z"})
        before = index.read_bytes()
        calls = [("ewah_projects", {}), ("ewah_capture", dict(NEW, project="work")),
                 ("ewah_lookup", dict(project="work", query=NEW["title"]))]
        messages = INIT + READY + b"".join(packet("tools/call", i, name=n, arguments=a)
                                          for i, (n, a) in enumerate(calls, 1))
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT / "eh.py"),
                               "mcp", "--index", str(self.root)], input=messages, capture_output=True, timeout=15, cwd=ROOT, check=True)
        results = [json.loads(line)["result"] for line in proc.stdout.splitlines()][1:]
        self.assertTrue(all(not item["isError"] for item in results), results)
        projects, receipt, search = [json.loads(item["content"][0]["text"]) for item in results]
        self.assertEqual(projects["projects"], [{"key": "work", "label": "work", "count": 0}])
        self.assertEqual(receipt["state"], "pending")
        self.assertEqual(search["hits"], [])
        self.assertEqual(before, index.read_bytes())
        self.assertFalse((self.root / "projects").exists())
        self.assertEqual(inbox.listing(self.case.root)["count"], 0)
        preview = inbox.handle(self.root, None, dict(action="proposal_preview", project="work",
                                                     proposal=receipt["proposal"]))
        self.assertEqual(before, index.read_bytes())
        inbox.handle(self.root, None, dict(action="apply", project="work", token=preview["token"]))
        item, = inbox.tool(self.root, "ewah_lookup", calls[2][1])["hits"]
        self.assertEqual(item["resolution"], NEW["resolution"])
        self.assertEqual(inbox.listing(self.root)["count"], 0)

    def test_stdio_process_lists_only_proposal_and_readers(self):
        payload = INIT + READY + packet("tools/list", "list") + packet("ping", 2)
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT / "eh.py"),
                               "mcp", "--index", str(self.root)],
                              input=payload, capture_output=True, timeout=15, cwd=ROOT, check=True)
        init, listing, pong = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(init["result"]["capabilities"], {"tools": {}})
        server = init["result"]["serverInfo"]
        self.assertEqual(server["name"], "ewah")
        self.assertEqual(server["title"], "A’s Spool 公開版")
        self.assertEqual(listing["id"], "list")
        self.assertEqual(pong, dict(jsonrpc="2.0", id=2, result={}))
        tools = listing["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["ewah_projects", "ewah_lookup", "ewah_propose", "ewah_capture"])
        for tool in tools:
            schema = tool["inputSchema"]
            self.assertFalse(schema["additionalProperties"])
            if tool["name"] == "ewah_capture":
                self.assertEqual(set(schema["required"]), set(COMMON))
                self.assertEqual(set(schema["properties"]), NEW.keys() | EXISTING.keys())
                self.assertEqual(schema["properties"]["title"]["maxLength"], 120)
                self.assertEqual(schema["properties"]["revision"]["pattern"], mcp.REVISION)
            else:
                self.assertEqual(set(schema["required"]), set(schema["properties"]))
            self.assertEqual(tool["annotations"]["readOnlyHint"], tool["name"] in ("ewah_projects", "ewah_lookup"))
        self.assertEqual(set(tools[2]["inputSchema"]["required"]), set(PROPOSAL))

    @patch.object(mcp, "invoke")
    def test_capture_skipped_then_new_or_existing(self, invoke):
        values = [NEW, dict(NEW, title="題" * 120, claim="文" * 1200), EXISTING]
        invoke.side_effect = [{"skipped": True}, {"state": "確認待ち"}, {"state": "確認待ち"}]
        body = b"".join(packet("tools/call", i, name="ewah_capture", arguments=args)
                        for i, args in enumerate(values, 1))
        replies = self.exchange(INIT + READY + body)[1:]
        self.assertEqual([r["result"]["isError"] for r in replies], [False] * 3)
        self.assertTrue(json.loads(replies[0]["result"]["content"][0]["text"])["skipped"])
        self.assertEqual([c.args for c in invoke.call_args_list],
                         [(self.root, "ewah_capture", args) for args in values])

    @patch.object(mcp, "invoke")
    def test_capture_rejects_incomplete_mixed_extra_or_unsafe_fields(self, invoke):
        bad = [COMMON, PROPOSAL, {**NEW, **EXISTING}, dict(NEW, title="題" * 121),
               dict(NEW, scope="文" * 1201), dict(NEW, claim="行\n行"), dict(NEW, title=" "),
               dict(NEW, scope="https://example.invalid/"), dict(NEW, action="apply"),
               dict(EXISTING, revision="A" * 64), dict(EXISTING, revision="b" * 63)]
        for case, other in ((NEW, EXISTING), (EXISTING, NEW)):
            bad.extend({k: v for k, v in case.items() if k != missing} for missing in case)
            bad.extend({**case, k: other[k]} for k in other.keys() - case.keys())
        body = b"".join(packet("tools/call", i, name="ewah_capture", arguments=args)
                        for i, args in enumerate(bad, 1))
        replies = self.exchange(INIT + READY + body)[1:]
        self.assertEqual(len(replies), len(bad))
        for reply in replies:
            self.assertTrue("error" in reply or reply["result"]["isError"], reply)
        invoke.assert_not_called()

    @patch.object(mcp, "invoke")
    def test_calls_preserve_arguments_and_notifications_cannot_submit(self, invoke):
        values = [("ewah_projects", {}), ("ewah_lookup", {"project": "alpha", "query": "照合"}),
                  ("ewah_propose", PROPOSAL)]
        invoke.side_effect = [{"project": "alpha"}, {"revision": PROPOSAL["revision"]}, {"state": "確認待ち"}]
        body = b"".join(packet("tools/call", i, name=name, arguments=args, _meta={})
                        for i, (name, args) in enumerate(values, 1))
        notify = packet("tools/call", name="ewah_propose", arguments=PROPOSAL)
        replies = self.exchange(INIT + READY + notify + body)[1:]
        self.assertEqual([r["id"] for r in replies], [1, 2, 3])
        self.assertEqual([c.args for c in invoke.call_args_list],
                         [(self.root, name, args) for name, args in values])
        self.assertEqual(json.loads(replies[-1]["result"]["content"][0]["text"]), {"state": "確認待ち"})
        self.assertFalse(replies[-1]["result"]["isError"])

    @patch.object(mcp, "invoke")
    def test_no_arbitrary_paths_actions_or_extra_fields(self, invoke):
        bad = [("ewah_" + name, PROPOSAL) for name in ("apply", "approve", "reject", "restore")]
        bad.extend([("ewah_projects", {"root": "elsewhere"}), ("ewah_lookup", {"project": "alpha", "query": ""}),
                    ("ewah_lookup", {"project": "..", "query": "照合"}), ("ewah_propose", [])])
        bad.extend(("ewah_propose", {k: v for k, v in PROPOSAL.items() if k != missing}) for missing in PROPOSAL)
        for update in (dict(reason=" "), dict(evidence="a\nb"), dict(revision="Z" * 64), dict(id="../other"),
                       dict(request_id="short"), dict(request_id="a" * 81), dict(request_id="sample/001"),
                       dict(action="apply"), dict(project=False), dict(resolution="文" * 1201),
                       dict(reason="Authorization: Bearer " + "x" * 35)):
            bad.append(("ewah_propose", {**PROPOSAL, **update}))
        payload = b"".join(packet("tools/call", i, name=name, arguments=args)
                           for i, (name, args) in enumerate(bad, 1))
        replies = self.exchange(INIT + READY + payload)[1:]
        self.assertEqual(len(replies), len(bad))
        for reply in replies:
            self.assertTrue("error" in reply or reply["result"]["isError"], reply)
        invoke.assert_not_called()

    @patch.object(mcp, "invoke")
    def test_safe_errors_and_recovery(self, invoke):
        invoke.side_effect = [mcp.NotebookError("再検索してください。"), OSError("private-path"), {"ok": True}]
        payload = b"".join(packet("tools/call", i, name="ewah_projects", arguments={}) for i in range(1, 4))
        first, second, third = self.exchange(INIT + READY + payload)[1:]
        self.assertTrue(first["result"]["isError"])
        self.assertEqual(first["result"]["content"][0]["text"], "再検索してください。")
        self.assertTrue(second["result"]["isError"])
        self.assertNotIn("private-path", str(second))
        self.assertFalse(third["result"]["isError"])

    @patch.object(mcp, "invoke")
    def test_framing_and_initialization(self, invoke):
        request = packet("tools/call", 9, name="ewah_propose", arguments=PROPOSAL)
        malformed = b'\xff\n{"id":1,"id":2}\n[]\n' + b" " * (mcp.MAX_LINE + 1) + request
        replies = self.exchange(request + INIT + request + READY + malformed +
                                packet("apply", 3) + packet("ping", "alive"))
        self.assertEqual([r.get("error", {}).get("code") for r in replies],
                         [-32002, None, -32002, -32700, -32700, -32600, -32600, -32601, None])
        self.assertEqual(replies[-1]["id"], "alive")
        invoke.assert_not_called()


if __name__ == "__main__":
    unittest.main()
