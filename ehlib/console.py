"""One ephemeral loopback origin per explicitly opened component window."""
import base64
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import socket
from socketserver import TCPServer
import subprocess
import threading
import time

from .contracts import require, unpack
from .notebook import NotebookError, public_root
from .store import plain, directory


PAGE = Path(__file__).resolve().parents[1] / "ui" / "console.html"
MAX_INPUT = 1024 * 1024
LOCAL = "127.0.0.1"
HANDOFF = ("handoff_import", "handoff_export", "handoff_preview", "handoff_all")


def edge_command(home):
    require(os.name == "nt", "独立窓はWindows版のMicrosoft Edgeで利用できます")
    for name in ("ProgramFiles(x86)", "ProgramFiles"):
        base = Path(os.environ.get(name, ""))
        edge = base / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        if base.is_absolute() and edge.is_file():
            break
    else:
        raise ValueError("Microsoft Edgeが見つかりません。--appを外して開いてください")
    profile = directory(home) / "browser"
    plain(profile)
    profile.mkdir(exist_ok=True)
    directory(profile)
    return [str(edge), "--user-data-dir=" + str(profile), "--no-first-run",
            "--no-default-browser-check", "--disable-sync", "--disable-extensions",
            "--disable-background-mode", "--disable-background-networking"]


def policy(page):
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script>", page.decode("utf-8").replace("\r\n", "\n"),
                         re.DOTALL | re.IGNORECASE)
    hashes = ["'sha256-" + base64.b64encode(sha256(js.encode()).digest()).decode() + "'" for js in scripts]
    require(hashes, "画面のファイルを確認してください")
    return ("default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
            "connect-src 'self'; style-src 'unsafe-inline'; script-src " + " ".join(hashes))


class Console(ThreadingHTTPServer):
    # Allow a second browser connection while the first is preconnected but idle.
    # Never abandon an in-flight update during a normal shutdown.
    daemon_threads = False
    allow_reuse_address = False

    def __init__(self, root, state, idle_seconds):
        self.recovery_only = False
        try:
            self.root = public_root(root)
        except NotebookError:
            from .workspace import check_home
            require(check_home(root.parent) == root, "専用の作業場所を確認してください。")
            self.root = root
            self.recovery_only = True
        self.state = state
        plain(PAGE.parent)
        plain(PAGE)
        self.page = PAGE.read_bytes()
        self.policy = policy(self.page)
        self.token = secrets.token_urlsafe(32)
        self.launch_path = None
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.idle_seconds = idle_seconds
        self.touch()
        super().__init__((LOCAL, 0), Request)
        self.timeout = 0.4
        self.host = f"{LOCAL}:{self.server_port}"
        self.origin = "http://" + self.host

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def handle_error(self, request, client_address):
        # Suppress request data and paths even if a client disconnects mid-response.
        pass

    def touch(self):
        self.until = time.monotonic() + self.idle_seconds
        self.wall_until = time.time() + self.idle_seconds

    def expired(self):
        # A monotonic clock may exclude suspend time on some systems.
        return time.monotonic() >= self.until or time.time() >= self.wall_until

    def open_app(self):
        from .workspace import check_home
        require(not self.recovery_only, "復元には --app を外して管理画面を開いてください。")
        require(check_home(self.root.parent) == public_root(self.root), "専用の作業場所を確認してください。")
        command = edge_command(self.root.parent)
        # Only the short-lived, single-use startup ticket appears in process listings.
        self.launch_path = "/launch/" + secrets.token_urlsafe(32)
        self.until = time.monotonic() + 45
        self.wall_until = time.time() + 45
        self.browser = subprocess.Popen([*command, "--app=" + self.origin + self.launch_path],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)

    def run(self):
        while not self.stopped.is_set():
            self.handle_request()
            if self.expired():
                with self.lock:
                    if self.expired():
                        self.stopped.set()
        require(not self.launch_path, "独立窓を開けませんでした。--appを外して開いてください")

    def dispatch(self, data):
        with self.lock:
            if self.stopped.is_set() or self.expired():
                self.stopped.set()
                return 410, {"error": "セッションが終了しました。管理画面を開き直してください。"}
            if data == {"action": "close"}:
                self.stopped.set()
                return 200, {"closed": True}
            action = data.get("action")
            if action in ("environment_status", "environment_backup", "environment_restore"):
                from .environment import handle
            elif action in ("care_status", "care_scan", "care_set"):
                from .care import handle
            elif action in HANDOFF:
                from .handoff import handle
            elif action in ("status", "preview", "apply", "inbox", "proposal_preview", "proposal_dismiss"):
                from .inbox import handle
            else:
                return 400, {"error": "操作を確認してください。"}
            try:
                if action in ("environment_status", "environment_restore"):
                    # Both handlers validate the workspace even if the notebook is unavailable.
                    result = handle(self.root, self.state, data)
                    result["recovery_only"] = self.recovery_only
                else:
                    if self.recovery_only:
                        return 409, {"error": "コツ帳を開けません。保存先とバックアップから復元してください。"}
                    result = handle(public_root(self.root), self.state, data)
            except NotebookError as error:
                return 409, {"error": str(error)}
            except (OSError, ValueError):
                if action in HANDOFF:
                    return 409, {"error": "手渡し用の書式、対象、選択したコツを確認してください。"}
                raise
            if action not in ("inbox", "care_status", "environment_status"):
                self.touch()
            return 200, result


class Request(BaseHTTPRequestHandler):
    timeout = 6

    def log_message(self, *args):
        pass

    def reply(self, status, data, *, location=None):
        html = isinstance(data, bytes)
        body = data if html else json.dumps(data, allow_nan=False).encode("utf-8")
        self.close_connection = True
        self.send_response_only(status)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", self.server.policy)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        self.reply(code, {"error": "リクエストを確認してください。"})
        # Closing with an upload still in flight can reset the connection on
        # Windows before the client receives the rejection. Send FIN first,
        # then discard raw bytes without interpreting any framing or payload.
        try:
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
            deadline = time.monotonic() + 0.25
            budget = MAX_INPUT
            while budget:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.connection.settimeout(remaining)
                chunk = self.connection.recv(min(budget, 16384))
                if not chunk:
                    break
                budget -= len(chunk)
        except OSError:
            pass  # Timeout or the peer has already closed.

    def single(self, field):
        values = self.headers.get_all(field, [])
        return values[0] if len(values) == 1 else ""

    def route(self, path):
        return (self.single("Host") == self.server.host and self.path == path
                and self.requestline.split()[1] == path)

    def do_GET(self):
        if self.route("/"):
            return self.reply(200, self.server.page)
        # A link or redirect from another site must never bootstrap a session.
        if (self.single("Sec-Fetch-Site") == "none" and self.single("Sec-Fetch-Mode") == "navigate"
                and self.single("Sec-Fetch-Dest") == "document"
                and "Origin" not in self.headers and "Referer" not in self.headers):
            with self.server.lock:
                if (self.server.launch_path and self.route(self.server.launch_path)
                        and not self.server.expired() and not self.server.stopped.is_set()):
                    self.server.launch_path = None
                    self.server.touch()
                    return self.reply(303, b"", location="/#" + self.server.token)
        self.send_error(404)

    def do_POST(self):
        token = self.single("X-EWAH-Token")
        if (not self.route("/api") or self.single("Origin") != self.server.origin
                or not token.isascii() or not secrets.compare_digest(token, self.server.token)):
            return self.send_error(403)
        if (not re.fullmatch(r"application/json(?:\s*;\s*charset=utf-8)?",
                             self.single("Content-Type"), re.IGNORECASE)
                or "Content-Encoding" in self.headers or "Transfer-Encoding" in self.headers):
            return self.send_error(415)
        size = self.single("Content-Length")
        if not re.fullmatch(r"[1-9][0-9]{0,6}", size) or int(size) > MAX_INPUT:
            return self.send_error(413)
        try:
            body = self.rfile.read(int(size))
            data = unpack(body.decode("utf-8"))
            require(len(body) == int(size) and isinstance(data, dict), "invalid input")
        except (ValueError, RecursionError):
            return self.send_error(400)
        try:
            status, result = self.server.dispatch(data)
            self.reply(status, result)
        except Exception:
            self.reply(500, {"error": "処理結果を確認できません。再読み込みして現在の状態を確認してください。"})


def serve(root, state=None, *, no_open=False, app=False, idle_minutes=60):
    require(not (no_open and app), "--no-openと--appは同時に指定できません")
    require(1 <= idle_minutes <= 1440, "終了までの分数は1～1440の範囲で指定してください")
    with Console(root, state, idle_minutes * 60) as server:
        url = server.origin + "/#" + server.token
        if app:
            server.open_app()
        elif no_open:
            print(json.dumps({"url": url}), flush=True)
        else:
            if os.name == "nt":
                os.startfile(url)
            else:
                import webbrowser
                require(webbrowser.open(url), "ブラウザを開けませんでした")
        try:
            server.run()
        except KeyboardInterrupt:
            server.stopped.set()
    return {"closed": True}
