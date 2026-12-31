"""Optional checks on saved notes. Only the owner can review or apply edits."""
from collections import Counter
from datetime import datetime, timezone
import unicodedata

from .contracts import unpack, digest
from .notebook import (Book, NotebookError, public_root, STALE, VAULT, atomic, body_of,
                       check, encode, hashed, stamp, writer, INDEX, PROJECTS)

SETTINGS = VAULT + "/care.json"
LATEST = VAULT + "/inspection.json"
ERROR = "整理の設定または点検記録が読み取れません。内容を確認してください。"


def options(root):
    raw = body_of(root, SETTINGS)
    if raw is None:
        return dict(automatic=True), raw
    try:
        result = unpack(raw.decode("utf-8"))
        check(type(result) is dict and result.keys() == {"automatic"}
              and all(type(x) is bool for x in result.values()), ERROR)
        return result, raw
    except (ValueError, RecursionError):
        raise NotebookError(ERROR) from None


def normalize(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split()).rstrip("。.")


def inspect(root, project):
    book = Book(root, project)
    projects = {p["key"]: p["label"] for p in book.projects}
    issues = []
    rows = [x for x in book.cat["items"] if project is None or x["project_key"] == project]
    counts = Counter((x["project_key"], normalize(x["title"])) for x in rows)
    plans = Counter((x["project_key"], normalize(x["resolution"])) for x in rows)
    now = datetime.now(timezone.utc)
    for row in rows:
        key, ident = row["project_key"], row["id"]
        reasons = []
        if row["status"] == "unresolved":
            reasons.append("未解決")
        if counts[key, normalize(row["title"])] > 1:
            reasons.append("同じ題名")
        if plans[key, normalize(row["resolution"])] > 1:
            reasons.append("同じ対処")
        if not row.get("evidence"):
            reasons.append("根拠の記載なし")
        try:
            date = datetime.fromisoformat(row["reviewed_at"]).date()
            if (now.date() - date).days >= 90 and row["status"] == "current":
                reasons.append("確認日から90日以上")
        except (ValueError, TypeError):
            reasons.append("確認日不明")
        if reasons:
            issues.append(dict(project=key, label=projects[key], id=ident, title=row["title"],
                               reason="・".join(reasons)))
    check(body_of(root, INDEX) == book.original and hashed(body_of(root, PROJECTS)) == book.inventory_hash, STALE)
    return dict(at=stamp(), project=project, label=projects[project] if project else "全プロジェクト",
                checked=len(rows), total=len(book.cat["items"]), issues=issues, issue_count=len(issues),
                snapshot=hashed(book.original))


def status(root):
    settings, raw = options(root)
    latest = body_of(root, LATEST)
    last = unpack(latest) if latest else None
    if last is not None:
        check(type(last) is dict and type(last["issues"]) is list, ERROR)
        last["outdated"] = last["snapshot"] != hashed(body_of(root, INDEX))
    return dict(**settings, latest=last, revision=digest([hashed(raw)]))


def handle(root, state, data):
    try:
        public_root(root)
        if data == {"action": "care_status"}:
            return status(root)
        with writer(root):
            if data["action"] == "care_set":
                check(data.keys() == {"action", "revision", "setting", "enabled"})
                key = data["setting"]
                check(key == "automatic" and type(data["enabled"]) is bool)
                settings, raw = options(root)
                current = status(root)
                check(current["revision"] == data["revision"], STALE)
                settings[key] = data["enabled"]
                atomic(root, SETTINGS, encode(settings), hashed(raw))
            else:
                check(data["action"] == "care_scan" and data.keys() == {"action", "project"})
                prior = body_of(root, LATEST)
                result = inspect(root, data["project"])
                atomic(root, LATEST, encode(result), hashed(prior))
            return status(root)
    except NotebookError:
        raise
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError, RecursionError):
        raise NotebookError(ERROR) from None
