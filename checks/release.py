"""Small, explicit release list. No Git calls, timestamps from disk or user folders."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
import zipfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ehlib.brand import FILE_STEM
from ehlib.release_rules import VERSION
from ehlib.contracts import require
from ehlib.store import plain, directory

MANIFEST = "manifest/files.json"
DOT = {"dot/" + name for name in (FILE_STEM + "-Dot.txt", "コツ帳.html", "はじめに.txt", "提案例.json", "空のコツ帳.json")}
SHARED = {"LICENSE", "THIRD_PARTY_NOTICES.md"}
BASE = set("""
.gitattributes .gitignore README.md はじめに.html AGENTS.md start.py Start.cmd Start-App.cmd eh.py
docs/local.md docs/mcp.md docs/director.md docs/release.md
knowledge/__init__.py knowledge/initial.py knowledge/scripts/recall.py
knowledge/scripts/test-recall.py knowledge/scripts/check-index.py
installer/build.py installer/Setup.cs
registry/components.json cards/cards.py ui/console.html checks/suite.py checks/release.py checks/browser_notes.py
""".split())
MODULES = """
__init__ adapters board brand care case_rules claims console contracts contrast demo director environment
handoff holdout inbox knowledge_privacy learning mcp notebook observations probe registry release_rules
routing routing_log sampling status_line store study study_quality trial verification walkthrough work_review workspace
""".split()
TESTS = """
adapters board capture care case_rules console contrast director environment holdout inbox independence influence
journal mcp notebook parallel probe public_catalog public_flow public_release registry routing sampling scope status_line
study trial verification work_review
""".split()


def paths():
    required = BASE | DOT | SHARED
    required.update("ehlib/" + n + ".py" for n in MODULES)
    required.update("checks/test_" + n + ".py" for n in TESTS)
    for role in ("operator", "audit", "quality", "knowledge", "explore", "evolution"):
        prefix = "operator/" if role == "operator" else "departments/" + role + "/"
        skill = prefix + ".agents/skills/eh-" + role + "/"
        required.update((prefix + "AGENTS.md", skill + "SKILL.md", skill + "agents/openai.yaml"))
        if role != "operator":
            required.add(prefix + "department.json")
    return required


def tree(base=ROOT):
    directory(base)
    allowed = paths() | {MANIFEST}
    folders = {p.as_posix() for name in allowed for p in Path(name).parents}
    files = {}
    stack = [base]
    while stack:
        parent = stack.pop()
        for p in parent.iterdir():
            if parent == base and p.name == ".git":
                continue  # Never traverse or package repository history.
            plain(p)
            rel = p.relative_to(base).as_posix()
            if p.is_dir():
                require(rel in folders, "配布対象外のフォルダがあります。空の展開先で検査してください。")
                stack.append(p)
            else:
                require(rel in allowed and p.is_file() and p.stat().st_size < 4 * 1024 * 1024,
                        "対象外またはサイズ超過のファイルが含まれています。")
                data = p.read_bytes()
                text = data.decode("utf-8")
                require(text.strip() and "\0" not in text and not text.startswith("\ufeff"),
                        "文字コードまたは空のファイルを確認してください。")
                # Match .gitattributes before hashing. Never mask a changed byte
                # by normalizing the file on behalf of the verifier.
                lf = data.replace(b"\r\n", b"\n")
                expected = lf.replace(b"\n", b"\r\n") if rel.endswith(".cmd") else lf
                require(b"\r" not in lf and data == expected,
                        f"改行を確認してください（.cmd は CRLF、それ以外は LF）。対象 {rel}")
                files[rel] = data
    require(paths() <= files.keys(), "必要な配布ファイルが不足しています。")
    return files


def record(files):
    hashes = {key: sha256(files[key]).hexdigest() for key in sorted(paths())}
    data = {"format": "ewah-release-v1", "version": VERSION, "files": hashes}
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def verify(base=ROOT):
    files = tree(base)
    require(files.get(MANIFEST) == record(files), "公開版の版番号、内容または一覧が一致しません。")
    return files


def refresh(base=ROOT):
    files = tree(base)
    contents = record(files)
    target = base / MANIFEST
    target.parent.mkdir(exist_ok=True)
    directory(target.parent)
    plain(target)
    target.write_bytes(contents)
    return verify(base)


def bundle(files, starter=False):
    if starter:
        return {FILE_STEM + "-Dot/" + Path(k).name: files[k] for k in DOT | SHARED}
    return {FILE_STEM + "/" + k: files[k] for k in paths() | {MANIFEST}}


def write_archive(target, contents):
    plain(target)
    with zipfile.ZipFile(target, "x") as out:
        for name, data in sorted(contents.items()):
            entry = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o644) << 16
            out.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(target) as incoming:
        require(incoming.namelist() == sorted(contents) and incoming.testzip() is None
                and all(incoming.read(n) == b for n, b in contents.items()), "ZIPの再照合に失敗しました。")
    return sha256(target.read_bytes()).hexdigest()


def build(folder, base=ROOT):
    folder = directory(folder)
    require(not folder.is_relative_to(base) and not any(folder.iterdir()),
            "アプリの外にある空の出力先を指定してください。")
    files = verify(base)
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z]+\.[0-9]+)?", VERSION), "版番号を確認してください。")
    checksums = {}
    for label, starter in ((FILE_STEM, False), (FILE_STEM + "-Dot", True)):
        target = folder / f"{label}-{VERSION}.zip"
        checksums[target.name] = write_archive(target, bundle(files, starter))
    with (folder / "SHA256SUMS.txt").open("x", encoding="ascii", newline="\n") as out:
        for name, digest in checksums.items():
            out.write(f"{digest}  {name}\n")
    return checksums


def main():
    parser = argparse.ArgumentParser(description="配布するファイルと照合値を確認します。")
    verbs = parser.add_subparsers(dest="action", required=True)
    verbs.add_parser("verify", help="配布するファイルと一覧を照合")
    verbs.add_parser("refresh", help="開発者用。確認したソースの一覧を作り直す")
    verbs.add_parser("build", help="開発者用。空の出力先にZIPを作る").add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "build":
            result = build(args.folder.absolute())
        else:
            files = verify() if args.action == "verify" else refresh()
            result = dict(version=VERSION, files=len(files), manifest=sha256(files[MANIFEST]).hexdigest())
        print(json.dumps(result, sort_keys=True))
        return 0
    except (OSError, ValueError, zipfile.BadZipFile) as e:
        print(str(e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
