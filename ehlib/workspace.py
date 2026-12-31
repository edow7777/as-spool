"""A new public notebook lives outside the software. Only explicit content is backed up."""
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import ntpath
import os
import re
import secrets
import tempfile
import zipfile
import zlib

from .contracts import require, unpack
from .notebook import (Book, HISTORY, INDEX, PROJECTS, body_of, doc_name, hashed, public_root,
                       safe_key, vault, writer)
from .store import directory, plain

CODE = Path(__file__).resolve().parents[1]
MARKER = ".ewah-workspace"
SIGNATURE = b"ewah-public-workspace-v1\n"
ARCHIVE = re.compile(r"notes-\d{8}-\d{6}-[a-f0-9]{6}-([a-f0-9]{20})\.zip")
DAMAGED = "控えの形式や整合性を確認できません。元のコツ帳は変更していません。"
LIMIT = 256 * 1024 * 1024
SINGLE = 48 * 1024 * 1024


def _destination(home):
    require(isinstance(home, Path) and home.is_absolute() and home.name and ".." not in home.parts,
            "このPCの保存先を指定してください。")
    directory(home.parent)
    require(not ntpath.isreserved(home.name), "保存先に使えない名前です。")
    plain(home)
    require(not home.is_relative_to(CODE), "コツ帳はアプリの外に保存してください。")
    require(not home.exists(), "保存先がすでにあります。新しい名前を指定してください。既存の内容は変更しません。")


def _stage(base):
    home = Path(base)
    directory(home)
    for name in ("knowledge", "state", "backups"):
        (home / name).mkdir()
    with (home / MARKER).open("xb") as out:
        out.write(SIGNATURE)
    return home / "knowledge"


def create(home, project="work"):
    """Create in a sibling first. A failed initialization never adopts an existing folder."""
    from knowledge.initial import initialize
    _destination(home)
    require(isinstance(project, str) and re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,63}", project),
            "プロジェクト名は英数字から始まる英数字・ハイフン・下線の64文字以内です。")
    with tempfile.TemporaryDirectory(dir=home.parent, prefix=".ewah-new-") as tmp:
        root = _stage(tmp)
        initialize(root, project)
        require(not Book(root, project).rows, "空のコツ帳を準備できませんでした。")
        _destination(home)
        os.rename(tmp, home)
    return home / "knowledge"


def check_home(home):
    directory(home)
    marker = home / MARKER
    plain(marker)
    require(not home.is_relative_to(CODE) and marker.is_file() and marker.stat().st_size == len(SIGNATURE)
            and marker.read_bytes() == SIGNATURE, "公開版の保存先を確認してください。初めての場合は init を実行します。")
    return home / "knowledge"


def _backups(root):
    require(check_home(root.parent) == root, "指定した保存先が一致しません。")
    return directory(root.parent / "backups")


def info(root):
    folder = _backups(root)
    names = []
    for item in folder.iterdir():
        if ARCHIVE.fullmatch(item.name):
            plain(item)
            if item.is_file():
                names.append(item.name)
    return {"home": str(root.parent), "backups": sorted(names, reverse=True)}


def _plan(inventory, catalog):
    """Live documents and only the material needed to undo the most recent edit."""
    inv, cat = unpack(inventory), unpack(catalog)
    require(inv["format"] == "ewah-public-v1", DAMAGED)
    keys = {safe_key(x["project_key"]) for x in inv["projects"]}
    require(keys and len(keys) == len(inv["projects"]), DAMAGED)
    names = {INDEX: None, PROJECTS: None}
    for row in cat["items"]:
        key = row["project_key"]
        name = doc_name(key, row["id"])
        require(key in keys and name == row["markdown_path"] and name not in names, DAMAGED)
        names[name] = None
    seen = set()
    for event in cat.get(HISTORY, []):
        key = event["project"]
        require(key in keys, DAMAGED)
        if key in seen or not event["changed"]:
            continue
        seen.add(key)
        if event["kind"] == "restore":
            continue
        prefix = vault(event["tx"])
        names[prefix + "/catalog.json"] = event["backup"]
        for ident, expected in event["before"].items():
            if expected is not None:
                names[prefix + "/" + safe_key(ident) + ".md"] = expected
    require(len(names) <= 10000 and len({name.casefold() for name in names}) == len(names), DAMAGED)
    return keys, names


def _fingerprint(path):
    with path.open("rb") as src:
        result = sha256()
        for block in iter(lambda: src.read(1024 * 1024), b""):
            result.update(block)
        return result.hexdigest()[:20]


def _check_files(plan, reader):
    size = 0
    for name, expected in plan.items():
        data = reader(name)
        require(data is not None and len(data) <= SINGLE, DAMAGED)
        size += len(data)
        require(size <= LIMIT, "控えの展開サイズは256 MiBまでです。")
        if expected is not None:
            require(expected == hashed(data), DAMAGED)
        yield name, data


def backup(root):
    """The inbox, case DB, settings, unrelated files and browser profile stay behind."""
    parent = _backups(root)
    public_root(root)
    with writer(root), tempfile.TemporaryDirectory(dir=parent, prefix=".creating-") as tmp:
        inventory, catalog = body_of(root, PROJECTS), body_of(root, INDEX)
        keys, plan = _plan(inventory, catalog)
        for key in keys:
            Book(root, key)
        target = Path(tmp) / "notes.zip"
        with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in _check_files(plan, lambda n: body_of(root, n)):
                archive.writestr(name, data)
        require(body_of(root, INDEX) == catalog and body_of(root, PROJECTS) == inventory,
                "作成中に変更されました。もう一度お試しください。")
        date = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        final = parent / f"notes-{date}-{secrets.token_hex(3)}-{_fingerprint(target)}.zip"
        plain(final)
        require(not final.exists(), "同じ名前の控えがあります。もう一度お試しください。")
        os.rename(target, final)
    return final


def _restore(root, name):
    found = ARCHIVE.fullmatch(name) if type(name) is str else None
    require(found, DAMAGED)
    source = _backups(root) / name
    plain(source)
    require(source.is_file() and source.stat().st_size <= LIMIT + 16 * 1024 * 1024
            and _fingerprint(source) == found.group(1), DAMAGED)
    parent = root.parent.parent
    from .brand import FILE_STEM
    new = parent / (FILE_STEM + "-restored-" + secrets.token_hex(5))
    _destination(new)
    with tempfile.TemporaryDirectory(dir=parent, prefix=".ewah-restore-") as tmp:
        dest = _stage(tmp)
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
            require(2 <= len(entries) <= 10000 and sum(x.file_size for x in entries) <= LIMIT
                    and all(x.file_size <= SINGLE and not x.is_dir() and x.filename == x.orig_filename
                            and x.compress_type == zipfile.ZIP_DEFLATED for x in entries), DAMAGED)
            keys, plan = _plan(archive.read(PROJECTS), archive.read(INDEX))
            require(len(entries) == len(plan) and set(archive.namelist()) == set(plan), DAMAGED)
            # Only paths derived from the validated catalog, never archive.extractall().
            for rel, data in _check_files(plan, archive.read):
                target = dest.joinpath(*rel.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                directory(target.parent)
                with target.open("xb") as out:
                    out.write(data)
        for key in keys:
            Book(dest, key)
        require(_fingerprint(source) == found.group(1), DAMAGED)
        _destination(new)
        os.rename(tmp, new)
    return new


def restore(root, name):
    """Recovery is possible even when the current knowledge folder is missing."""
    try:
        return _restore(root, name)
    except (OSError, EOFError, zipfile.BadZipFile, zlib.error, ValueError, KeyError, TypeError,
            AttributeError, IndexError, RecursionError, RuntimeError, OverflowError):
        raise ValueError(DAMAGED) from None
