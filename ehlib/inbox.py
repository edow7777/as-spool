"""A local, persistent proposal inbox. Only the authenticated window can decide."""
from contextlib import contextmanager
import re
import secrets
import sqlite3
from .adapters import _load, _RECALL
from .care import options, normalize
from .contracts import digest, pack, unpack
from .notebook import public_root, writer, preview, handle as notebook_handle, BROKEN, Book, check, clean, hashed, safe_key, stamp, NotebookError, STALE
from .store import check_sqlite_files, directory as checked_directory, plain

GONE = "この案は処理済みか、現在の受信箱にありません。再読み込みしてください。"
LIMIT = 80


def folder(root):
    return public_root(root) / "index" / ".ewah-console" / "inbox"


@contextmanager
def queue(root, *, create=False):
    """One short transaction serializes submission and decisions across processes."""
    try:
        directory = folder(root)
        for p in (*reversed(directory.parents), directory):
            plain(p)
        db = directory / "proposals.sqlite3"
        check_sqlite_files(db)
        if not create and not db.exists():
            yield None
            return
        directory.mkdir(parents=True, exist_ok=True)
        checked_directory(directory)
        con = sqlite3.connect(db, timeout=4, isolation_level=None)
        try:
            con.execute("PRAGMA trusted_schema=OFF")
            con.execute("""CREATE TABLE IF NOT EXISTS proposals (
                    request TEXT PRIMARY KEY, hash TEXT NOT NULL, proposal TEXT UNIQUE NOT NULL,
                    state TEXT NOT NULL, body TEXT)""")
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.commit()
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        raise NotebookError("受信箱を開けません。再読み込みして反映結果を確認してください。") from None


@contextmanager
def submission(root):
    # Same lock order as approval. A successful pause cannot race a later INSERT.
    with writer(root, wait=4):
        enabled = options(root)[0]["automatic"]
        with queue(root, create=enabled) as con:
            yield con, enabled


def revision(book, row):
    return digest([book.key, book.shared, label(book), row, hashed(book.docs[row["id"]])])


def label(book):
    return next(x["label"] for x in book.projects if x["key"] == book.key)


def current(book, data):
    if data.get("source") == "completion":
        if not eligible(book):
            return False
        if data["kind"] == "add":
            return (data["revision"] == new_revision(book) and data["label"] == label(book)
                    and not known(book, data["title"], data["after"]))
    row = book.rows.get(data["id"])
    return bool(row and data["revision"] == revision(book, row) and data["before"] == row["resolution"]
                and data["title"] == row["title"] and data["label"] == label(book))


def done(book):
    # The notebook index is the commit point. If the app exited before a queue
    # receipt was saved, never offer that transaction for approval a second time.
    return {h["proposal"] for h in book.history if h.get("proposal")}


def finish(con, number, state):
    changed = con.execute("UPDATE proposals SET state=?, body=NULL WHERE proposal=? AND state IN ('pending','captured')",
                          (state, number))
    check(changed.rowcount == 1, GONE)


def eligible(book):
    meta = next(x for x in book.inv["projects"] if x["project_key"] == book.key)
    return meta.get("scope") != "metadata_only_until_selected" and meta.get("status") not in (
        "metadata_only", "lookup_alias_only", "not_started")


def new_revision(book):
    return digest([book.key, label(book), book.shared, eligible(book)])


def known(book, title, after):
    return any((title and normalize(row["title"]) == normalize(title))
               or normalize(row["resolution"]) == normalize(after) for row in book.rows.values())


def capture(root, args):
    """Completion proposals are separate from explicit submissions and never edit a notebook."""
    common = {"project", "resolution", "reason", "evidence"}
    addition = args.keys() == common | {"title", "claim", "scope"}
    check(addition or args.keys() == common | {"id", "revision"})
    skip = lambda why: dict(state="skipped", reason=why)
    public_root(root)
    if not options(root)[0]["automatic"]:
        return skip("disabled")
    key = safe_key(args["project"])
    for field in ("resolution", "reason", "evidence"):
        clean(args[field])
    if addition:
        for field in ("title", "claim", "scope"):
            clean(args[field], 120 if field == "title" else 1200)
    else:
        safe_key(args["id"])
    if normalize(args["evidence"]) in ("未確認", "なし", "不明", "推測", "unknown", "none"):
        return skip("insufficient_evidence")
    book = Book(root, key)
    if not eligible(book):
        return skip("restricted_project")
    title = args.get("title", "")
    ident = args.get("id", "")
    after = args["resolution"]
    if known(book, title, after):
        return skip("known")
    if addition:
        rev, before = new_revision(book), ""
    else:
        row = book.rows.get(ident)
        check(row and args["revision"] == revision(book, row), STALE)
        rev, before, title = args["revision"], row["resolution"], row["title"]
    # Preserve exact retries. A corrected fact or limitation is a different proposal,
    # even when the short title and proposed resolution have not changed.
    request = "capture:" + digest(args)
    with submission(root) as (con, enabled):
        if not enabled:
            return skip("disabled")
        old = con.execute("SELECT proposal,state FROM proposals WHERE request=?", (request,)).fetchone()
        if old:
            if old[1] == "captured" and old[0] not in done(book):
                return dict(proposal=old[0], state="pending", duplicate=True)
            return skip("processed")
        pending = con.execute("SELECT body FROM proposals WHERE state IN ('pending','captured')").fetchall()
        for (raw,) in pending:
            prior = unpack(raw)
            if (prior["project"] == key and (prior["id"] == ident or addition)
                    and (normalize(prior["after"]) == normalize(after)
                         or (addition and normalize(prior["title"]) == normalize(title)))):
                return dict(state="skipped", reason="pending", conflict=prior["proposal"],
                            note="内容の異なる案が確認待ちです。旧案を残しました。本人が旧案を確認し、却下後に訂正版を再送できます。")
        check(len(pending) < LIMIT, "受信箱がいっぱいです。管理画面で確認してください。")
        number = secrets.token_hex(16)
        data = dict(proposal=number, project=key, label=label(book), id=ident, title=title,
                    revision=rev, before=before, after=after, at=stamp(), source="completion",
                    kind="add" if addition else "update", reason=args["reason"], evidence=args["evidence"])
        if addition:
            data.update(scope=args["scope"], claim=args["claim"])
        con.execute("INSERT INTO proposals VALUES (?,?,?,'captured',?)", (request, digest(data), number, pack(data)))
        return dict(proposal=number, state="pending", duplicate=False)


def tool(root, name, args):
    """Only the following four tools are accessible to an MCP client."""
    check(type(args) is dict)
    if name == "ewah_capture":
        return capture(root, args)
    if name == "ewah_projects":
        check(not args)
        return {"projects": Book(root, None).projects}
    if name == "ewah_lookup":
        check(args.keys() == {"project", "query"})
        book = Book(root, safe_key(args["project"]))
        query = clean(args["query"])
        exact = book.rows.get(query)
        rows = [exact] if exact else list(_load(_RECALL).matching_items(list(book.rows.values()), [query]))
        hits = []
        for row in rows[:6]:
            fields = {key: row[key] for key in ("id", "title", "status", "resolution", "claim", "scope", "evidence_level")}
            hits.append(dict(**fields, revision=revision(book, row)))
        return dict(project=book.key, label=label(book), hits=hits, total=len(rows))
    check(name == "ewah_propose" and args.keys() == {
        "project", "id", "revision", "resolution", "reason", "evidence", "request_id"})
    request = args["request_id"]
    check(type(request) is str and re.fullmatch(r"[A-Za-z0-9_-]{8,80}", request))
    key, ident = safe_key(args["project"]), safe_key(args["id"])
    for k in ("reason", "evidence", "resolution"):
        clean(args[k])
    fingerprint = digest({k: v for k, v in args.items() if k != "request_id"})
    book = Book(root, key)
    with submission(root) as (con, enabled):
        if con is None:
            return dict(state="skipped", reason="disabled")
        prior = con.execute("SELECT hash, proposal, state FROM proposals WHERE request=?", (request,)).fetchone()
        if prior:
            check(prior[0] == fingerprint, "この送信IDは別の内容に使われています。")
            status = "applied" if prior[1] in done(book) else prior[2]
            receipt = dict(proposal=prior[1], state=status, duplicate=True)
            if status == "applied":
                row = book.rows.get(ident)
                receipt.update(current_resolution_matches=bool(row and row["resolution"] == args["resolution"]),
                               note="過去の反映記録です。今回は変更していません。現行内容は再検索してください。")
            return receipt
        if not enabled:
            return dict(state="skipped", reason="disabled")
        row = book.rows.get(ident)
        check(row and args["revision"] == revision(book, row), STALE)
        check(args["resolution"] != row["resolution"], "対処の内容が現在と同じです。")
        pending = con.execute("SELECT count(*) FROM proposals WHERE state IN ('pending','captured')").fetchone()[0]
        check(pending < LIMIT, "受信箱がいっぱいです。管理画面で確認待ちの案を整理してください。")
        number = secrets.token_hex(16)
        data = dict(proposal=number, project=key, label=label(book), id=ident, title=row["title"],
                    revision=args["revision"], before=row["resolution"], after=args["resolution"],
                    reason=args["reason"], evidence=args["evidence"], at=stamp())
        con.execute("INSERT INTO proposals VALUES (?,?,?,'pending',?)", (request, fingerprint, number, pack(data)))
        return dict(proposal=number, state="pending", duplicate=False)


def load(con, number, project):
    check(con is not None and type(number) is str and re.fullmatch("[a-f0-9]{32}", number), GONE)
    row = con.execute("SELECT body,hash,state FROM proposals WHERE proposal=? AND state IN ('pending','captured')", (number,)).fetchone()
    check(row, GONE)
    data = unpack(row[0])
    check(data["proposal"] == number and data["project"] == project, GONE)
    if row[2] == "captured":
        check(data.get("source") == "completion" and row[1] == digest(data))
        return data
    check("source" not in data and "kind" not in data)
    check(row[1] == digest(dict(project=project, revision=data["revision"], id=data["id"],
                                resolution=data["after"], reason=data["reason"], evidence=data["evidence"])))
    return data


def listing(root):
    items = []
    with queue(root) as con:
        if con is not None:
            rows = con.execute("SELECT proposal,body FROM proposals WHERE state IN ('pending','captured') ORDER BY rowid DESC").fetchall()
            books = {}
            for number, raw in rows:
                project = unpack(raw)["project"]
                item = load(con, number, project)
                if project not in books:
                    try:
                        books[project] = Book(root, project)
                    except NotebookError:
                        books[project] = None
                book = books[project]
                if book and number in done(book):
                    finish(con, number, "applied")
                    continue
                item["stale"] = not book or not current(book, item)
                del item["revision"]
                items.append(item)
    return dict(proposals=items, count=len(items))


def decision(root, data):
    check(data.keys() == {"action", "proposal", "project"})
    key, number = safe_key(data["project"]), data["proposal"]
    with queue(root) as con:
        item = load(con, number, key)
        if data["action"] == "proposal_dismiss":
            finish(con, number, "dismissed")
        else:
            book = Book(root, key)
            check(number not in done(book) and current(book, item), STALE)
            params = dict(action="preview", project=key, revision=book.revision, reason=item["reason"],
                          entries=[dict(id=item["id"], resolution=item["after"])])
            if item.get("kind") == "add":
                del params["entries"]
                params["add"] = dict(title=item["title"], claim=item["claim"], scope=item["scope"],
                                     resolution=item["after"])
            return preview(book, params, item)
    return listing(root)


@contextmanager
def approval(root, book, item):
    with queue(root) as con:
        number = item["proposal"]
        check(load(con, number, book.key) == item and current(book, item) and number not in done(book), STALE)
        yield
        finish(con, number, "applied")

def handle(root, state, data):
    """The authenticated console enters here. MCP dispatch never invokes this route."""
    try:
        if data["action"] == "inbox":
            check(data.keys() == {"action"})
            return listing(root)
        if data["action"] in ("proposal_preview", "proposal_dismiss"):
            return decision(root, data)
        return notebook_handle(root, state, data, approval=approval)
    except NotebookError:
        raise
    except (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
        raise NotebookError(BROKEN) from None
