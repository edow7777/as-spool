"""Loopback transport tests use a scratch notebook and no installed profile."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPResponse
import json
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ehlib import console


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "knowledge"
        self.root.mkdir()
        (self.root / "inventory").mkdir()
        (self.root / "inventory/projects.json").write_text('{"format":"ewah-public-v1"}', encoding="utf-8")
        page = self.root / "page.html"
        self.page = b"<html><script>void(1)</script></html>"
        page.write_bytes(self.page)
        self.enterContext(patch.object(console, "PAGE", page))
        self.handle = Mock(return_value={"ok": True})
        self.care = Mock(return_value={"care": True})
        self.expected = console.NotebookError
        self.enterContext(patch.dict(sys.modules, {"ehlib.inbox": SimpleNamespace(
            NotebookError=self.expected, handle=self.handle), "ehlib.care": SimpleNamespace(handle=self.care)}))
        self.state = self.root / "state"
        self.app = self.enterContext(console.Console(self.root, self.state, 60))
        self.worker = threading.Thread(target=self.app.run)
        self.worker.start()
        self.addCleanup(self.worker.join, 5)
        self.addCleanup(self.app.stopped.set)

    def request(self, method="POST", path="/api", payload=b'{"action":"status"}',
                override=None, extra=()):
        headers = {"Host": self.app.host, "Origin": self.app.origin, "X-EWAH-Token": self.app.token,
                   "Content-Type": "application/json", "Content-Length": str(len(payload))}
        headers.update(override or {})
        conn = HTTPConnection(*self.app.server_address, timeout=6)
        try:
            conn.putrequest(method, path, skip_host=True)
            for key, value in [*headers.items(), *extra]:
                if value is not None:
                    conn.putheader(key, value)
            conn.endheaders(payload)
            result = conn.getresponse()
            return result.status, result.headers, result.read()
        finally:
            conn.close()

    def test_reject_unmarked_folder_before_launch(self):
        (self.root / "inventory/projects.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            console.Console(self.root, self.state, 60)
        with patch.object(console, "edge_command") as command, self.assertRaises(ValueError):
            self.app.open_app()
        command.assert_not_called()

    def test_static_page_only_and_no_cache(self):
        self.assertEqual(self.app.server_address[0], "127.0.0.1")
        status, headers, body = self.request("GET", "/", b"", {"Origin": None, "X-EWAH-Token": None})
        self.assertEqual((status, body), (200, self.page))
        self.assertNotIn(self.app.token.encode(), body)
        self.assertNotIn(self.app.token, str(headers))
        self.assertIn("script-src 'sha256-", headers["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        for path in ("/api", "/index/insights.json", "/?query", "/other", "//"):
            self.assertEqual(self.request("GET", path, b"")[0], 404)
        self.assertEqual(self.request("GET", "/", b"", {"Host": "localhost"})[0], 404)
        self.handle.assert_not_called()

    def test_api_requires_exact_origin_host_and_session(self):
        for key, bad in (("Origin", "null"), ("Host", "localhost:80"), ("X-EWAH-Token", "expired")):
            for value in (None, bad):
                self.assertEqual(self.request(override={key: value})[0], 403)
            self.assertEqual(self.request(extra=[(key, bad)])[0], 403)
        for path in ("/api?test", "//api", "/", "/other"):
            self.assertEqual(self.request(path=path)[0], 403)
        status, headers, _ = self.request("OPTIONS")
        self.assertGreaterEqual(status, 400)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))
        self.handle.assert_not_called()

    def test_reject_ambiguous_input_before_dispatch(self):
        for key, value, status in (
            ("Content-Length", None, 413), ("Content-Length", str(console.MAX_INPUT + 1), 413),
            ("Content-Type", "text/plain", 415), ("Transfer-Encoding", "chunked", 415),
            ("Content-Encoding", "gzip", 415)
        ):
            self.assertEqual(self.request(override={key: value})[0], status)
        self.assertEqual(self.request(extra=[("Content-Length", "1")])[0], 413)
        for raw in (b"[]", b"null", b"\xff", b'{"action":"close","action":"apply"}',
                    b'{"action":"close","extra":1}', b'{"action":"unknown"}',
                    b'{"action":"preview","value":NaN}'):
            self.assertEqual(self.request(payload=raw)[0], 400)
        self.handle.assert_not_called()
        self.assertFalse(self.app.stopped.is_set())

    def test_duplicate_auth_rejected_even_when_body_arrives_after_headers(self):
        body = b'{"action":"care_set"}'
        with patch.object(console, "unpack") as decode:
            for key, bad in (("Origin", "null"), ("Host", "localhost"), ("X-EWAH-Token", "expired")):
                conn = HTTPConnection(*self.app.server_address, timeout=2)
                try:
                    conn.putrequest("POST", "/api")
                    conn.putheader("Origin", self.app.origin)
                    conn.putheader("X-EWAH-Token", self.app.token)
                    conn.putheader(key, bad)
                    conn.putheader("Content-Type", "application/json")
                    conn.putheader("Content-Length", len(body))
                    conn.endheaders()
                    time.sleep(.002)  # Separate writes reproduce the Windows close race.
                    conn.send(body)
                    with conn.getresponse() as response:
                        self.assertEqual(response.status, 403)
                        self.assertIn("error", json.loads(response.read()))
                finally:
                    conn.close()
            decode.assert_not_called()
        self.care.assert_not_called()
        self.handle.assert_not_called()

    def test_rejection_does_not_wait_for_body_or_hold_worker_indefinitely(self):
        done = threading.Event()
        finish = console.Request.finish
        def track(request):
            finish(request)
            done.set()
        with patch.object(console.Request, "finish", track), \
                socket.create_connection(self.app.server_address, timeout=2) as client:
            client.sendall((f"POST /api HTTP/1.1\r\nHost: {self.app.host}\r\n"
                            f"Content-Length: {console.MAX_INPUT}\r\n\r\n").encode())
            with HTTPResponse(client) as response:
                response.begin()
                self.assertEqual(response.status, 403)
                self.assertIn("error", json.loads(response.read()))
            # No body and no client FIN. A stalled sender cannot pin the worker.
            self.assertTrue(done.wait(2))
        self.care.assert_not_called()
        self.handle.assert_not_called()

    def test_care_routes_require_auth_and_only_status_preserves_idle_deadline(self):
        for action in ("care_status", "care_scan", "care_set"):
            data = {"action": action, "detail": "合成内容"}
            payload = json.dumps(data).encode()
            self.care.reset_mock()
            self.assertEqual(self.request(payload=payload, override={"X-EWAH-Token": None})[0], 403)
            self.care.assert_not_called()
            before = self.app.until, self.app.wall_until
            status, _, result = self.request(payload=payload)
            self.assertEqual((status, json.loads(result)), (200, {"care": True}))
            self.care.assert_called_once_with(self.root, self.state, data)
            if action == "care_status":
                self.assertEqual((self.app.until, self.app.wall_until), before)
            else:
                self.assertGreater(self.app.until, before[0])
        self.care.side_effect = self.expected("再確認")
        status, _, result = self.request(payload=payload)
        self.assertEqual((status, json.loads(result)), (409, {"error": "再確認"}))
        self.care.side_effect = RuntimeError("private")
        status, _, result = self.request(payload=payload)
        self.assertEqual(status, 500)
        self.assertNotIn(b"private", result)
        self.handle.assert_not_called()

    def test_dispatch_is_bound_to_cli_directories_and_errors_are_private(self):
        for action in ("status", "preview", "apply", "inbox", "proposal_preview", "proposal_dismiss"):
            data = {"action": action, "detail": "合成内容"}
            status, headers, body = self.request(payload=json.dumps(data).encode(),
                                                 override={"Content-Type": "application/json; charset=UTF-8"})
            self.assertEqual((status, json.loads(body)), (200, {"ok": True}))
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.handle.assert_called_with(self.root, self.state, data)
        self.handle.side_effect = self.expected("対象を再確認")
        status, _, body = self.request()
        self.assertEqual((status, json.loads(body)), (409, {"error": "対象を再確認"}))
        for error in (OSError, ValueError, RuntimeError):
            self.handle.side_effect = error("private-path")
            status, _, body = self.request()
            self.assertEqual(status, 500)
            self.assertNotIn("private-path", json.loads(body)["error"])

    def test_inbox_poll_does_not_reset_idle_deadline(self):
        before = self.app.until, self.app.wall_until
        self.assertEqual(self.request(payload=b'{"action":"inbox"}')[0], 200)
        self.assertEqual((self.app.until, self.app.wall_until), before)
        self.assertEqual(self.request()[0], 200)
        self.assertGreater(self.app.until, before[0])

    def test_app_single_use_navigation(self):
        with patch("ehlib.workspace.check_home", return_value=self.root), patch.object(console, "edge_command", return_value=["edge"]), \
                patch.object(console.subprocess, "Popen") as start:
            self.app.open_app()
        path = self.app.launch_path
        command = start.call_args.args[0]
        self.assertEqual(command, ["edge", "--app=" + self.app.origin + path])
        self.assertNotIn(self.app.token, str(command))
        headers = {"Origin": None, "X-EWAH-Token": None, "Sec-Fetch-Site": "none",
                   "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
        for bad in ({"Host": "localhost"}, {"Origin": "null"}, {"Referer": "http://localhost"},
                    {"Sec-Fetch-Site": None}, {"Sec-Fetch-Site": "cross-site"},
                    {"Sec-Fetch-Mode": "cors"}, {"Sec-Fetch-Dest": "iframe"}):
            status, meta, _ = self.request("GET", path, b"", headers | bad)
            self.assertEqual(status, 404)
            self.assertNotIn("Location", meta)
        self.assertEqual(self.request("GET", path + "x", b"", headers)[0], 404)
        status, meta, _ = self.request("GET", path, b"", headers)
        self.assertEqual(status, 303)
        self.assertEqual(meta["Location"], "/#" + self.app.token)
        self.assertEqual(meta["Cache-Control"], "no-store")
        self.assertEqual(self.request("GET", path, b"", headers)[0], 404)
        self.handle.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Windows Edge")
    @unittest.skipUnless(sys.platform == "win32", "Windows app window")
    def test_dedicated_profile_and_installed_edge(self):
        edge = self.root / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        edge.parent.mkdir(parents=True)
        env = {name: str(self.root) for name in ("ProgramFiles(x86)", "ProgramFiles")}
        with patch.dict(os.environ, env):
            with self.assertRaises(ValueError):
                console.edge_command(self.root)
            edge.touch()
            command = console.edge_command(self.root)
        profile = self.root / "browser"
        self.assertTrue(profile.is_dir())
        self.assertEqual(command[0], str(edge))
        for flag in ("--user-data-dir=" + str(profile), "--no-first-run", "--disable-sync",
                     "--disable-extensions"):
            self.assertIn(flag, command)

    def test_unsupported_actions(self):
        for action in ("care_register", "environment_setup", "environment_open_copy"):
            self.assertEqual(self.request(payload=json.dumps(dict(action=action)).encode())[0], 400)

    def test_concurrent_writes_are_serial(self):
        lock = threading.Lock()
        active = []
        def record(*args):
            with lock:
                active.append(1)
                n = len(active)
            time.sleep(.04)
            with lock:
                active.pop()
            return {"active": n}
        self.handle.side_effect = record
        with ThreadPoolExecutor(3) as executor:
            pending = [executor.submit(self.request, payload=b'{"action":"apply"}') for _ in range(3)]
            for result in pending:
                self.assertEqual(json.loads(result.result()[2]), {"active": 1})

    def test_close_and_idle_shutdown(self):
        status, _, body = self.request(payload=b'{"action":"close"}')
        self.assertEqual((status, json.loads(body)), (200, {"closed": True}))
        self.worker.join(3)
        self.assertFalse(self.worker.is_alive())
        self.assertEqual(self.app.dispatch({"action": "apply"})[0], 410)
        self.handle.assert_not_called()

    def test_wake_from_sleep_cannot_extend_session(self):
        self.app.wall_until = time.time() - 1
        self.assertEqual(self.app.dispatch({"action": "status"})[0], 410)
        self.worker.join(3)
        self.assertFalse(self.worker.is_alive())
        self.handle.assert_not_called()

    def test_idle_without_any_client(self):
        self.app.until = time.monotonic() - 1
        self.worker.join(3)
        self.assertFalse(self.worker.is_alive())
        self.handle.assert_not_called()

    def test_command_and_private_url(self):
        with patch.object(console.Console, "run"), patch("builtins.print") as output:
            self.assertEqual(console.serve(self.root, self.state, no_open=True, idle_minutes=5), {"closed": True})
        output.assert_called_once()
        self.assertTrue(output.call_args.kwargs["flush"])
        url = json.loads(output.call_args.args[0])["url"]
        self.assertRegex(url, r"^http://127\.0\.0\.1:\d+/#[-_A-Za-z0-9]{40,}$")
        for bad in (0, -1, 1441):
            with self.assertRaises(ValueError):
                console.serve(self.root, no_open=True, idle_minutes=bad)
        with self.assertRaises(ValueError):
            console.serve(self.root, no_open=True, app=True)
        for path in (Path("relative"), self.root / "sub" / "..", self.root / "missing",
                     Path("//example/share/index")):
            with self.assertRaises(ValueError):
                console.directory(path)
        self.assertFalse(self.state.exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows junction")
    def test_no_junction_ancestor(self):
        import _winapi
        target = self.root / "real"
        (target / "child").mkdir(parents=True)
        link = self.root / "alias"
        _winapi.CreateJunction(str(target), str(link))
        with self.assertRaises(ValueError):
            console.directory(link / "child")


if __name__ == "__main__":
    unittest.main()
