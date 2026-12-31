"""Run an isolated public notebook without installing software or editing client settings."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

sys.dont_write_bytecode = True
from ehlib.brand import DISPLAY_NAME, FILE_STEM

ENTRY = Path(__file__).resolve()
SERVER = "ewah_public"


def parser():
    root = argparse.ArgumentParser(description=DISPLAY_NAME + " 公開版 ｜ 仕事のコツ帳", allow_abbrev=False)
    root.add_argument("--home", type=Path, help="保存先の絶対パス。新規はホーム直下の AsSpool-Notebook。旧版の既存庫は引き継ぎます")
    commands = root.add_subparsers(dest="action", required=True)

    def add(action, text):
        return commands.add_parser(action, help=text, description=text, allow_abbrev=False)

    add("demo", "一時領域で、失敗の再現からコツの再利用・復元まで試す")
    add("doctor", "動作環境と保存先を確認する。新しいコツ帳は作らない")
    add("init", "未使用の場所に知見0件のコツ帳を作る").add_argument("--project", default="work")
    for command, message in (("console", "既存のコツ帳を開く"), ("open", "初回だけコツ帳を作成して開く")):
        ui = add(command, message)
        launch = ui.add_mutually_exclusive_group()
        launch.add_argument("--app", action="store_true", help="WindowsのEdgeを独立窓で開く")
        launch.add_argument("--no-open", action="store_true", help="ブラウザを開かず一時URLを出力する。共有しないこと")
        ui.add_argument("--idle-minutes", type=int, default=60)
    add("mcp", "ローカルMCPを標準入出力で起動する")
    add("mcp-config", "接続設定例を表示する。ファイルは書き換えない").add_argument(
        "client", choices=["muse-code", "codex", "json"])
    search = add("find", "このコツ帳の項目を探す")
    search.add_argument("query")
    proposal = add("receive", "提案1件のJSONを受信箱に入れる。反映には画面での確認が必要")
    proposal.add_argument("file", type=Path)
    export = add("share", "指定したコツだけをAIに手渡す形式で出力する。指定なしは0件")
    export.add_argument("ids", nargs="*")
    for cmd in (search, proposal, export):
        cmd.add_argument("--project", help="既定は初期化時のプロジェクト")
    add("backup", "採用したコツ帳の控えを作成する")
    add("backups", "保存した控えの名前を表示する")
    add("restore", "控えを新しい保存先に復元する。今のコツ帳は変更しない").add_argument("name")
    return root


def client_config(home, client):
    # No inherited credentials, client-specific paths or calls to external programs.
    command = str(Path(sys.executable).resolve())
    args = ["-B", "-X", "utf8", str(ENTRY), "--home", str(home), "mcp"]
    service = {"command": command, "args": args}
    if client == "muse-code":
        return {"mcp_servers": {SERVER: dict(transport="stdio", mode="optional", **service)}}
    if client == "codex":
        quote = lambda obj: json.dumps(obj, ensure_ascii=False)
        return f"[mcp_servers.{SERVER}]\ncommand = {quote(command)}\nargs = {quote(args)}"
    return {"mcpServers": {SERVER: service}}


def default_home(user):
    """Never silently switch an existing user to an empty notebook."""
    previous = user / "EWAH-Notebook"
    current = user / (FILE_STEM + "-Notebook")
    if os.path.lexists(previous):
        if os.path.lexists(current):
            raise ValueError("旧版と新版のコツ帳が両方あります。--home で使う保存先を指定してください。")
        return previous
    return current


def run(args):
    from ehlib import workspace
    from ehlib.contracts import require
    from ehlib.notebook import Book, public_root
    from ehlib.release_rules import VERSION
    from ehlib.store import directory, plain
    cmd = args.action
    if cmd == "demo":
        from ehlib.walkthrough import run as walkthrough
        return walkthrough()
    home = args.home if args.home is not None else default_home(Path.home())
    require(home.is_absolute() and ".." not in home.parts, "保存先は絶対パスで指定してください。")
    directory(home.parent)
    if cmd == "doctor":
        from ehlib.registry import registry
        from ehlib.adapters import cards_list
        data = registry()
        status = {"version": VERSION, "python": sys.version.split()[0], "platform": sys.platform,
                  "home": str(home), "departments": len(data["departments"]), "cards": len(cards_list()),
                  "connection": "外部接続の設定・試行は行いません"}
        plain(home)
        if not home.exists():
            workspace._destination(home)
            return dict(status, state="new", next="open")
        root = workspace.check_home(home)
        try:
            book = Book(root, None)
            directory(home / "state")
            return dict(status, state="ready", projects=len(book.projects), notes=len(book.cat["items"]),
                        backups=len(workspace.info(root)["backups"]))
        except (ValueError, KeyError, TypeError, OSError, AttributeError, RecursionError):
            raise ValueError("コツ帳を確認できません。backups で控えを調べ、restore で別の場所へ復元できます。") from None
    if cmd == "init":
        workspace.create(home, args.project)
        return {"home": str(home), "project": args.project, "notes": 0, "next": "console"}
    if cmd == "open" and not home.exists():
        workspace.create(home)
    root = workspace.check_home(home)
    if cmd == "backups":
        return workspace.info(root)
    if cmd == "restore":
        return {"restored_home": str(workspace.restore(root, args.name)), "original_changed": False}
    if cmd in ("console", "open"):
        from ehlib.console import serve
        return serve(root, home / "state", no_open=args.no_open, app=args.app, idle_minutes=args.idle_minutes)
    public_root(root)
    if cmd == "backup":
        return {"saved": str(workspace.backup(root))}
    if cmd == "mcp":
        from ehlib.mcp import serve
        return serve(root)
    if cmd == "mcp-config":
        return client_config(home, args.client)
    from ehlib.handoff import propose, selected
    from ehlib.inbox import tool
    key = args.project if args.project is not None else Book(root, None).key
    if cmd == "find":
        return tool(root, "ewah_lookup", {"project": key, "query": args.query})
    if cmd == "share":
        return selected(root, key, args.ids)
    if cmd == "receive":
        f = args.file.absolute()
        directory(f.parent)
        plain(f)
        require(f.is_file() and f.stat().st_size <= 131072, "提案1件の小さなJSONファイルを指定してください。")
        return propose(root, key, f.read_text(encoding="utf-8-sig"))
    raise ValueError("操作を確認してください。")


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", newline="\n")
    args = parser().parse_args()
    if sys.platform != "win32" or sys.version_info < (3, 13):
        print("このローカル版はWindowsとPython 3.13以降向けです。Dot用ファイルは単独で使えます。",
              file=sys.stderr)
        return 2
    try:
        value = run(args)
        if args.action != "mcp":
            print(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2))
        return 0
    except (OSError, sqlite3.Error, RecursionError, UnicodeError, KeyError, IndexError, TypeError,
            AttributeError, OverflowError, json.JSONDecodeError):
        print("入力形式、保存場所の内容と権限を確認してください。", file=sys.stderr)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
