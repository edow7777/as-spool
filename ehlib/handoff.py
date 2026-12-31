"""Manual text and JSON exchange. No network, automatic adoption or history export."""
import ntpath
import re
from unicodedata import normalize

from .contracts import pack, unpack
from .inbox import eligible, tool
from .mcp import valid
from .notebook import Book, NotebookError, STALE, check, clean, preview, safe_key

PROPOSAL = "ewah.proposal.v1"
NOTES = "ewah.notes.v1"
FIELDS = {"title", "claim", "scope", "resolution", "evidence", "reason"}
INVALID = "「【仕事のコツ帳｜候補】」から「【ここまで】」までの1件か、提案1件のJSONを貼ってください。作業名と必須の欄も確認してください。"
LIMIT = 500 * 1024
MAX_REVISION = 2**53 - 1
CAPACITY = "全件版は100件、UTF-8で500 KiBまでです。"
BAD_FILE = "「【仕事のコツ帳｜全件】」から「【ここまで】」までの文章か、全件版のJSONを確認してください。選択分や別の作業の内容は使えません。"
CONFLICT = "同じIDで内容が違うか、見出しまたは内容が重複しています。元のコツ帳で整理してください。"
BODY = ("claim", "scope", "resolution")
NOTE = ("id", "title", *BODY)
LABELS = dict(title="見出し", claim="きっかけ", scope="使う場面", resolution="次にすること")


def decode(text, *, candidate=False):
    """Accept one complete block. Never extract a partial match from a conversation."""
    error = INVALID if candidate else BAD_FILE
    text = text.strip().removeprefix("\ufeff").strip().replace("\r\n", "\n").replace("\r", "\n")
    fence = "```"
    if text.startswith(fence):
        header, _, body = text.partition("\n")
        check(header[3:].rstrip(" \t").lower() in ("", "text", "txt", "json")
              and body.endswith("\n" + fence), error)
        text = body[:-4].strip()
    if text.startswith("{"):
        return unpack(text)
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    start = "【仕事のコツ帳｜候補】" if candidate else "【仕事のコツ帳｜全件】"
    check(len(lines) >= 5 and lines[0] == start and lines[-1] == "【ここまで】", error)
    fields = iter(lines[1:-1])

    def take(label):
        line = next(fields, "")
        check(line.startswith((label + "：", label + ":")), error)
        return line[len(label)+1:].strip()

    def number(label):
        value = take(label)
        check(re.fullmatch("0|[1-9][0-9]{0,15}", value) and int(value) <= MAX_REVISION, error)
        return int(value)

    def content():
        return {field: take(label) for field, label in LABELS.items()}

    project = take("作業")
    if candidate:
        check(len(lines) == 9, error)
        return dict(format=PROPOSAL, project=project, **content(), reason=take("理由"), evidence=take("根拠"))
    version, count = number("版"), number("件数")
    check(count <= 100, CAPACITY)
    check(len(lines) == 5 + count * 5, "件数と内容が一致しません。省略のない全件版を確認してください。")
    items = []
    for _ in range(count):
        head = next(fields)
        check(re.fullmatch(r"［[A-Za-z0-9-]+］|\[[A-Za-z0-9-]+\]", head), error)
        items.append(dict(id=head[1:-1], **content()))
    return dict(format=NOTES, project=project, revision=version, items=items)


def revision(book):
    value = 0
    for event in reversed(book.history):
        if event["changed"]:
            value = max(value + 1, event.get("source_revision", 0))
    check(value <= MAX_REVISION, "版番号が全件版に保存できる上限を超えています。")
    return value


def normalized(value):
    return "".join(normalize("NFKC", value).lower().split())


def signature(item):
    return normalized(item["title"]), tuple(normalized(item[k]) for k in BODY)


def validate(data, key):
    check(type(data) is dict and data.keys() == {"format", "project", "revision", "items"}
          and data["format"] == NOTES and data["project"] == key
          and re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,63}", key)
          and type(data["revision"]) is int and 0 <= data["revision"] <= MAX_REVISION
          and type(data["items"]) is list, BAD_FILE)
    check(len(data["items"]) <= 100, CAPACITY)
    ids, titles, bodies = set(), set(), set()
    for item in data["items"]:
        check(type(item) is dict and item.keys() == set(NOTE), BAD_FILE)
        ident = item["id"]
        check(type(ident) is str and re.fullmatch("[A-Za-z0-9][A-Za-z0-9-]{0,79}", ident)
              and not ntpath.isreserved(ident) and ident.lower() not in ids,
              "IDが重複するか、Windowsで使えない名前です。")
        ids.add(ident.lower())
        for field in NOTE[1:]:
            value = clean(item[field], 120 if field == "title" else 1200)
            check(not re.search(r"[\x80-\x9f\u200b-\u200f\u2028-\u202e\ufeff]", value)
                  and not re.search(r"[<>\\]|://|(?:password|secret|token|api[_ -]?key|パスワード|秘密鍵)\s*[:=：]"
                                    r"|\b(?:sk-|ghp_|github_pat_|AKIA)[A-Za-z0-9_-]{8,}",
                                    normalize("NFKC", value), re.I), BAD_FILE)
        title, body = signature(item)
        check(title not in titles and body not in bodies, CONFLICT)
        titles.add(title)
        bodies.add(body)
    check(len(pack(data).encode()) <= LIMIT, CAPACITY)
    return data


def active(book):
    return [{k: row.get(k) for k in NOTE} for row in book.rows.values()
            if row["status"] in ("current", "unresolved")]


def full(book, incoming=None):
    items = active(book)
    version = revision(book)
    if incoming:
        items.extend(incoming["items"])
        version = max(version + 1, incoming["revision"])
    return validate(dict(format=NOTES, project=book.key, revision=version, items=items), book.key)


def migration(book, text):
    check(type(text) is str, BAD_FILE)
    try:
        check(len(text.encode()) <= LIMIT, CAPACITY)
        data = decode(text)
    except NotebookError:
        raise
    except (ValueError, RecursionError):
        raise NotebookError(BAD_FILE) from None
    validate(data, book.key)
    occupied = {row["id"].casefold() for row in book.cat["items"]}
    existing = {row["id"]: row for row in active(book)}
    additions, display = [], []
    for item in data["items"]:
        ident = item["id"]
        unchanged = existing.get(ident) == item
        if not unchanged:
            check(ident.casefold() not in occupied, CONFLICT)
            additions.append(item)
        display.append(dict(item, unchanged=unchanged))
    result = dict(token=None, names=[], changes=[])
    if additions:
        # Check the merged book too, so it can still make the reverse trip.
        full(book, dict(items=additions, revision=data["revision"]))
        result = preview(book, dict(action="handoff_preview", project=book.key, revision=book.revision,
                                    reason="全件版から本人が確認して追加", migration=additions,
                                    source_revision=data["revision"]))
    added = len(additions)
    summary = (f"全{len(display)}件中、追加 {added}件、一致 {len(display)-added}件。"
               f"保存済みの内容は上書き・削除しません。反映後は {len(existing)+added}件です。")
    return dict(result, project=book.key, revision=data["revision"], items=display, summary=summary)


def propose(root, project, text):
    check(type(text) is str and 0 < len(text) <= 32768, INVALID)
    try:
        data = decode(text, candidate=True)
    except (ValueError, RecursionError):
        raise NotebookError(INVALID) from None
    check(type(data) is dict and data.keys() == FIELDS | {"format", "project"}
          and data.pop("format") == PROPOSAL and data["project"] == safe_key(project), INVALID)
    check(valid("ewah_capture", data), INVALID)
    return tool(root, "ewah_capture", data)


def selected(root, project, ids):
    check(type(ids) is list and len(ids) <= 100 and all(type(i) is str for i in ids)
          and len(ids) == len(set(ids)), "重複のないコツを一度に100件まで選べます。")
    book = Book(root, safe_key(project))
    items = []
    for ident in ids:
        row = book.rows.get(safe_key(ident))
        check(row is not None, "選択したコツが見つかりません。もう一度選んでください。")
        item = {"id": ident}
        for key in ("title", "claim", "scope", "resolution"):
            item[key] = clean(row[key], 120 if key == "title" else 1200)
        items.append(item)
    return {"format": NOTES, "coverage": "selected", "project": book.key, "revision": revision(book), "items": items}


def handle(root, state, data):
    if data.get("action") in ("handoff_preview", "handoff_all"):
        reading = data["action"] == "handoff_preview"
        check(data.keys() == {"action", "project", "revision"} | ({"text"} if reading else set()), BAD_FILE)
        book = Book(root, safe_key(data["project"]))
        check(eligible(book), "この作業では全件版を利用できません。")
        check(book.revision == data["revision"], STALE)
        return migration(book, data["text"]) if reading else full(book)
    if data.get("action") == "handoff_import" and data.keys() == {"action", "project", "text"}:
        return propose(root, data["project"], data["text"])
    if data.get("action") == "handoff_export" and data.keys() == {"action", "project", "ids"}:
        return selected(root, data["project"], data["ids"])
    raise NotebookError(INVALID)
