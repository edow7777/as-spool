"""Small, single-machine journal. A command commits every change or none of it."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
import ntpath
from pathlib import Path
import re
import sqlite3
import stat
import time
from tempfile import NamedTemporaryFile

from .contracts import code, digest, note, pack, require, stamp, unpack


@dataclass(frozen=True)
class Scope:
    project: str
    parent: str
    case: str

    def __post_init__(self):
        note(self.project, 160)
        require(self.project.strip() == self.project and isinstance(self.parent, str)
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", self.parent),
                "プロジェクトと親の識別子を確認してください")
        code(self.case)

    @property
    def space(self):
        return "S" + digest([self.project, self.parent])

    def key(self, name):
        require(code(name) == self.case, "指定した案件と一致しません")
        return "@" + self.space + ":" + self.case


def owner(name, scope):
    return scope.key(name) if scope else code(name)


SCHEMA = (
    "CREATE TABLE cases (id TEXT PRIMARY KEY, data TEXT NOT NULL)",
    "CREATE TABLE events (source TEXT, id TEXT, hash TEXT NOT NULL, PRIMARY KEY(source,id))",
    "CREATE TABLE requests (id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES cases(id))",
    "CREATE TABLE lessons (id TEXT PRIMARY KEY, data TEXT NOT NULL)",
)
APP = 0x45574148
INITIALIZED = b"ewah-exchange-v1\n"
HISTORY_HEAD = "@case-history.1"  # Reserved; never a publisher's source.


def plain(path, *, file_only=False, rollback_journal=False):
    for attempt in range(3):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        regular = stat.S_ISREG(info.st_mode)
        # On Windows a concurrent SQLite COMMIT can unlink the rollback journal
        # during lstat. Recheck that name only. Never accept a zero-link result.
        if (rollback_journal and not reparse and regular
                and info.st_nlink == 0 and attempt < 2):
            time.sleep(0.001)
            continue
        require(not reparse and ((not file_only and stat.S_ISDIR(info.st_mode))
                                 or (regular and info.st_nlink == 1)),
                "リンクや共有実体を状態の保存先に使えません")
        return


def check_sqlite_files(db):
    for suffix in ("", "-journal", "-wal", "-shm"):
        plain(db.with_name(db.name + suffix), file_only=True, rollback_journal=suffix == "-journal")


def directory(path):
    require(path.is_absolute() and not str(path).startswith(("\\\\", "//"))
            and ".." not in path.parts and not any(ntpath.isreserved(p) for p in path.parts[1:]),
            "このPCの知見フォルダを絶対パスで指定してください")
    if os.name == "nt":
        import ctypes
        require(ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) in (2, 3, 6),
                "共有ドライブは使用できません")
    # Check the original path at every level before any resolution or reading.
    for part in (*reversed(path.parents), path):
        plain(part)
        require(part.is_dir(), "指定した知見フォルダが見つかりません")
    return path


def location(path):
    path = Path(path).absolute()
    require(".." not in path.parts and not str(path).startswith(("//", "\\\\")),
            "状態は同じPCの独立したフォルダに置きます")
    for parent in [*reversed(path.parents), path]:
        plain(parent)
    file = path / "exchange.sqlite3"
    marker = path / ".exchange-created"
    plain(marker)
    if marker.exists():
        plain(file)
        require(marker.is_file() and file.is_file(),
                "使用済みの状態DBがありません。案件・切替の記録を復旧してください")
    return file


def _check_database(con, file, marker, *, allow_empty=False):
    appid = con.execute("PRAGMA application_id").fetchone()[0]
    version = con.execute("PRAGMA user_version").fetchone()[0]
    schema = {row[0] for row in con.execute(
        "SELECT sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'")}
    plain(marker)
    if marker.exists():
        require(marker.is_file() and marker.read_bytes() == INITIALIZED and appid == APP,
                "使用済みの状態DBか初期化記録が壊れています。復旧が必要です")
    elif allow_empty and not appid and not version and not schema and file.stat().st_size == 0:
        # An interrupted schema transaction can leave a rollback journal.
        require(all(p.name in (file.name, file.name + "-journal") for p in file.parent.iterdir()),
                "専用の空フォルダに最初の案件を発行してください")
        return False
    require(appid == APP and version == 1 and schema == set(SCHEMA),
            "この版の状態ファイルではありません")
    return True


def _publish_marker(marker):
    # Writers hold BEGIN IMMEDIATE. Never reuse a partial file from a killed
    # process. Windows rename in the same directory refuses an existing target.
    with NamedTemporaryFile(dir=marker.parent, prefix=".exchange-pending-", delete=False) as f:
        f.write(INITIALIZED)
        f.flush()
        os.fsync(f.fileno())
    plain(marker)
    require(not marker.exists(), "初期化記録が変更されました。復旧が必要です")
    os.rename(f.name, marker)


@contextmanager
def transaction(path, *, create=False, write=True):
    file = location(path)
    if create:
        file.parent.mkdir(exist_ok=True)
    check_sqlite_files(file)
    # Use a dedicated empty state directory. Never initialize
    # over an unrelated DB or silently treat missing state as an empty inbox.
    if not file.is_file():
        require(create and (not any(file.parent.iterdir()) or file.is_file()),
                "専用の空フォルダに最初の案件を発行してください")
    elif not file.stat().st_size:
        # SQLite can discard sidecars before we get a transaction. A new
        # rollback-mode DB cannot own WAL files. Its journal starts with
        # zeroes before sync, then the SQLite rollback journal magic.
        require(not any(file.with_name(file.name + s).exists() for s in ("-wal", "-shm")),
                "空の状態DBと付随ファイルを確認してください")
        try:
            with file.with_name(file.name + "-journal").open("rb") as journal:
                header = journal.read(8)
        except FileNotFoundError:  # Another writer may have just committed.
            pass
        else:
            require(bytes(8).startswith(header) or bytes.fromhex("d9d505f920a163d7").startswith(header),
                    "空の状態DBに不明な付随ファイルがあります")
    con = sqlite3.connect(file.as_uri() + ("?mode=rwc" if create else "?mode=rw"),
                          uri=True, timeout=15, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA trusted_schema=OFF")
        con.execute("PRAGMA foreign_keys=ON")
        if not write:
            con.execute("PRAGMA query_only=ON")
        con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        marker = file.parent / ".exchange-created"
        if not _check_database(con, file, marker, allow_empty=create and write):
            for sql in SCHEMA:
                con.execute(sql)
            con.execute(f"PRAGMA application_id={APP}")
            con.execute("PRAGMA user_version=1")
            # Only the schema may commit without the witness. A second writer
            # can win the lock between transactions, so validate again.
            con.commit()
            con.execute("BEGIN IMMEDIATE")
            _check_database(con, file, marker)
        yield con
        if write and not marker.exists():
            _publish_marker(marker)
        con.commit()
    finally:
        con.close()


def apply_ceiling(case):
    """The desk's published ordinal applies to every open objection, including older revisions."""
    if case.get("desk_count", 0) >= 5:
        for job in case["jobs"].values():
            if job.get("uses_desk") and job["state"] == "disputed":
                job["state"] = "limit"
    return case


def checked_record(con, key, raw):
    """A legacy writer may extend the journal, but not discard an observed prefix."""
    head = con.execute("SELECT hash FROM events WHERE source=? AND id=?",
                       (HISTORY_HEAD, key)).fetchone()
    error = "案件履歴の末尾または照合記録が不整合です。書き込みを止めて復旧してください"
    if raw is None:
        require(not head, error)
        return None
    data = unpack(raw)
    history = data.get("history")
    require(isinstance(history, list) and history and all(
        isinstance(entry, dict) and type(entry.get("seq")) is int and entry["seq"] == i
        for i, entry in enumerate(history, 1)), error)
    require(head or not data.get("history_checked"), error)
    if head:
        point = unpack(head[0])
        require(isinstance(point, list) and len(point) == 2 and type(point[0]) is int
                and 0 < point[0] <= len(history)
                and point[1] == digest([key, history[:point[0]]]), error)
    return data


def find(con, case, optional=False, *, scope=None):
    key = owner(case, scope)
    row = con.execute("SELECT data FROM cases WHERE id=?", (key,)).fetchone()
    data = checked_record(con, key, row[0] if row else None)
    require(row or optional, "案件を確認できません")
    # Also normalise legacy records in memory. A read never rewrites the stored history.
    if not row:
        return None
    apply_ceiling(data)
    if data["current"].get("directed"):
        binding = data.pop("binding", None)
        require(scope and "space" not in data and binding in (
                {"contract": 2, "space": scope.space}, {"contract": 3, "space": scope.space},
                {"contract": 4, "space": scope.space}, {"contract": 5, "space": scope.space}),
                "この案件の所属または確認手順の版が一致しません")
        if binding["contract"] >= 3:
            data["ordered_handoff"] = True
        if binding["contract"] >= 4:
            data["bound_evidence"] = True
        if binding["contract"] >= 5:
            data["observations_required"] = True
        data["space"] = scope.space
    require(data["current"]["case"] == case and data.get("space") == (scope.space if scope else None)
            and (not scope or data["current"]["project"] == scope.project), "記録の所属が一致しません")
    return data


def by_request(con, key, *, scope=None):
    row = con.execute("SELECT owner FROM requests WHERE id=?", (code(key),)).fetchone()
    require(row and (row[0] == scope.key(scope.case) if scope else not row[0].startswith("@")),
            "この案件の受け渡し番号を確認できません")
    case = find(con, scope.case if scope else row[0], scope=scope)
    return case, case["jobs"][key]


def save(con, case, action, request=None, **details):
    apply_ceiling(case)
    events = case["history"]
    events.append(dict(seq=len(events) + 1, at=stamp(), rev=case["current"]["rev"],
                       action=action, request=request, **details))
    stored = dict(case, history_checked=True)
    if case["current"].get("directed"):
        # v1 only accepts a plain space. Bind the new contract to the same owner
        # so a rolled-back writer cannot bypass measurements by issuing a new
        # revision. Claims remain visible to both versions' collision checks.
        require("space" in case, "新しい確認手順には所属が必要です")
        # A limited reader understands contract 2 only. Never let it issue the full view
        # of a protected case after a rollback. Unchanged legacy work can resume.
        contract = 3 if stored.pop("ordered_handoff", False) else 2
        # Older readers resolve a custom retest by position and allow
        # replayed evidence. Fence affected writes, not reads or plain publish.
        if stored.pop("bound_evidence", False) or action in (
                "publish", "accept", "already", "measure", "candidate", "follow-up"):
            contract = 4
        # A permissive reader accepts unbacked passes. Fence affected cases on the first
        # write, including a new plan or a revision carrying a stale check.
        if stored.pop("observations_required", False) or (
                "quality" in case["current"]["required"] or action in ("expect", "measure")
                or any("inspection" in job for job in case["jobs"].values())):
            contract = 5
        stored["binding"] = {"contract": contract, "space": stored.pop("space")}
    key = ("@" + case["space"] + ":" if "space" in case else "") + case["current"]["case"]
    con.execute("INSERT INTO cases VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                (key, pack(stored)))
    con.execute("INSERT INTO events VALUES(?,?,?) ON CONFLICT(source,id) DO UPDATE SET hash=excluded.hash",
                (HISTORY_HEAD, key, pack([len(events), digest([key, events])])))
