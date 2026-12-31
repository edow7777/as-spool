"""Local knowledge editor. Only explicit, previewed single-project changes are writable."""
from collections import Counter, OrderedDict
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import ntpath
import os
from pathlib import Path
import re
import secrets
import sqlite3
import tempfile
import time

from .adapters import _load, _RECALL
from .contracts import digest, note, unpack
from .release_rules import VERSION
from .store import checked_record, directory, location, plain, transaction

INDEX = "index/insights.json"
PROJECTS = "inventory/projects.json"
VAULT = "index/.ewah-console"
HISTORY = "ewah_console_v1"
PENDING = OrderedDict()
STALE = "表示後に資料が変わりました。再読み込みして差分を確認してください。"
BROKEN = "索引・本文・控えの整合性を確認できません。書き込みを停止しました。"


class NotebookError(ValueError):
    """Only constant, non-sensitive messages may reach the browser."""


def check(ok, why=BROKEN):
    if not ok:
        raise NotebookError(why)


def safe_key(value):
    check(isinstance(value, str) and re.fullmatch(r"[\w.-]{1,180}", value)
          and value not in (".", "..") and not ntpath.isreserved(value))
    return value


def path(root, name):
    p = root
    for part in name.split("/"):
        p = p / safe_key(part)
        plain(p)
        if p.exists() and p != root / name:
            check(p.is_dir())
    return p


def body_of(root, name):
    p = path(root, name)
    if not p.exists():
        return None
    check(p.is_file() and p.stat().st_size <= 48 * 1024 * 1024)
    return p.read_bytes()


def public_root(root):
    """Check the selected catalog before looking for locks, receipts or recovery data."""
    try:
        directory(root)
        raw = body_of(root, PROJECTS)
        check(raw and unpack(raw).get("format") == "ewah-public-v1")
        return root
    except (AttributeError, OSError, ValueError, TypeError, RecursionError):
        raise NotebookError("公開版で初期化した知見フォルダを絶対パスで指定してください。") from None


def hashed(raw):
    return sha256(raw).hexdigest() if raw is not None else None


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def clean(value, limit=1200):
    try:
        check(type(value) is str and value == value.strip() and not re.search(
            r"\]\s*[\[(]|[<>]|\r|\n|[\u202a-\u202e\u2066-\u2069]", value))
        return note(value, limit)
    except ValueError:
        raise NotebookError("各欄は空白を除いた短い一行で、秘密情報・リンク・パス・タグを含めずに入力してください。") from None


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def doc_name(key, ident):
    return "projects/" + safe_key(key) + "/insights/" + safe_key(ident) + ".md"


def atomic(root, name, data, expected):
    dest = path(root, name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    path(root, name)
    with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".ewah-", delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    temp = Path(f.name)
    try:
        check(hashed(body_of(root, name)) == expected, STALE)
        if expected is None and os.name == "nt":
            os.rename(temp, dest)
        else:
            os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def writer(root, *, wait=0):
    import msvcrt
    public_root(root)
    folder = path(root, VAULT)
    folder.mkdir(exist_ok=True)
    with path(root, VAULT + "/write.lock").open("a+b") as f:
        f.seek(0)
        deadline = time.monotonic() + wait
        while True:
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise NotebookError("別の処理が更新中です。少し待ってから再読込してください。") from None
                time.sleep(0.025)
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def vault(tx):
    check(type(tx) is str and re.fullmatch("[a-f0-9]{32}", tx))
    return VAULT + "/" + tx


def recover(root):
    """Index is committed last. Restore only files still matching this interrupted batch."""
    public_root(root)
    marker = VAULT + "/pending.json"
    saved = body_of(root, marker)
    if saved is None:
        return
    tx = unpack(saved)
    prefix = vault(tx["id"])
    ix = hashed(body_of(root, INDEX))
    check(ix in (tx["old"], tx["new"]))
    for entry in tx["docs"]:
        name = doc_name(tx["key"], entry["id"])
        current = hashed(body_of(root, name))
        check(current in (entry["from"], entry["to"]))
        if ix == tx["new"]:
            check(current == entry["to"])
        elif current != entry["from"]:
            if entry["from"] is None:
                # Only our exact, newly created document. Retain the interrupted bytes.
                ident = entry["id"]
                check(ident.startswith("manual-") or (
                    tx.get("kind") == "import" and re.fullmatch("[A-Za-z0-9][A-Za-z0-9-]{0,79}", ident)))
                os.rename(path(root, name), path(root, prefix + "/interrupted-" + ident + ".md"))
            else:
                original = body_of(root, prefix + "/" + entry["id"] + ".md")
                check(hashed(original) == entry["from"])
                atomic(root, name, original, current)
    path(root, marker).unlink()


def commit(root, original, catalog, changes, event, inventory_hash):
    """Save recovery material outside the live files before replacing any of them."""
    tx = event["tx"]
    prefix = vault(tx)
    path(root, prefix).mkdir()
    new = encode(catalog)
    check(len(new) <= 48 * 1024 * 1024, "索引の保存上限を超えるため、変更できません。")
    meta = dict(id=tx, kind=event["kind"], key=event["project"], old=hashed(original), new=hashed(new), docs=[])
    atomic(root, prefix + "/catalog.json", original, None)
    for ident, (old, content) in changes.items():
        if old is not None:
            atomic(root, prefix + "/" + ident + ".md", old, None)
        meta["docs"].append(dict(id=ident, **{"from": hashed(old), "to": hashed(content)}))
    check(hashed(body_of(root, PROJECTS)) == inventory_hash and body_of(root, INDEX) == original, STALE)
    atomic(root, VAULT + "/pending.json", encode(meta), None)
    try:
        for ident, (old, content) in changes.items():
            name = doc_name(meta["key"], ident)
            if content is None:
                check(old is not None and event["kind"] == "restore" and body_of(root, name) == old, STALE)
                os.rename(path(root, name), path(root, prefix + "/withdrawn-" + ident + ".saved"))
            else:
                atomic(root, name, content, hashed(old))
            check(body_of(root, name) == content)
        check(hashed(body_of(root, PROJECTS)) == inventory_hash, STALE)
        atomic(root, INDEX, new, meta["old"])
        check(body_of(root, INDEX) == new)
    finally:
        recover(root)


def roles(state):
    summaries = [
        ("director", "司令塔", "依頼の条件から支援を選び、次の対応を整理します。"),
        ("knowledge", "知見庫", "過去の知見を参照して、やり直しを防ぐ手がかりにします。"),
        ("explore", "探索", "別案や小さく比較できる方法を探します。"),
        ("quality", "品質検査", "合格条件と実測の根拠を照合します。"),
        ("audit", "監査", "見逃しや異議を記録し、未解決のまま完了するのを防ぎます。"),
        ("evolution", "改善", "次回に使える候補を整理します。自動で採用しません。")]
    detail = {}
    try:
        if state and location(state).is_file():
            count, accepted, effects = Counter(), Counter(), Counter()
            with transaction(state, write=False) as con:
                for key, raw in con.execute("SELECT id,data FROM cases"):
                    case = checked_record(con, key, raw)
                    if case["current"].get("directed"):
                        count["director"] += 1
                    for job in case["jobs"].values():
                        dept = job["department"]
                        count[dept] += 1
                        if job["state"] in ("accepted", "verifying"):
                            accepted[dept] += 1
                for row in con.execute("SELECT data FROM lessons"):
                    for item in unpack(row[0])["evidence"]:
                        effects[(item.get("follow_up") or [item])[-1]["effect"]] += 1
            for name, _, _ in summaries:
                detail[name] = (f"台帳全体で担当票 {count[name]}件、受理・検査中 {accepted[name]}件。"
                                "担当票は独立性や効果の証明にはなりません。")
            detail["director"] = f"台帳全体で現在の版が担当選定を経た案件 {count['director']}件。"
            detail["evolution"] += (f" 改善候補の根拠 {sum(effects.values())}件中、"
                                     f"成果に変化ありの記録 {effects['changed']}件、未確認 {effects['unknown']}件。")
    except (OSError, ValueError, KeyError, IndexError, TypeError, sqlite3.Error):
        detail = {name: "案件台帳を照合できません。実績は不明です。" for name, _, _ in summaries}
    return [dict(id=k, name=n, description=s, detail=detail.get(k, "案件台帳の記録なし。"))
            for k, n, s in summaries]


class Book:
    def __init__(self, root, key):
        self.root = root
        public_root(root)
        check(not path(root, VAULT + "/pending.json").exists(),
              "前回の保存が中断されています。管理画面を再起動して復旧してください。")
        inventory = body_of(root, PROJECTS)
        self.inventory_hash = hashed(inventory)
        self.original = body_of(root, INDEX)
        check(inventory and self.original)
        self.inv, self.cat = _load(_RECALL).load_catalog(root)
        check(self.original == body_of(root, INDEX) and inventory == body_of(root, PROJECTS), STALE)
        sizes = Counter(x["project_key"] for x in self.cat["items"])
        self.projects = [dict(key=safe_key(x["project_key"]), label=x.get("label") or x["project_key"],
                              count=sizes[x["project_key"]]) for x in self.inv["projects"]]
        keys = {x["key"]: x["label"] for x in self.projects}
        if key is None:
            key = next((x["key"] for x in self.projects if x["count"]), next(iter(keys), None))
        check(key in keys, "対象プロジェクトが見つかりません。")
        self.key = key
        self.shared = sorted({keys[k] for group in self.inv.get("recall_groups", [])
                              if key in group for k in group if k != key})
        self.rows = {x["id"]: x for x in self.cat["items"] if x["project_key"] == key}
        self.docs = {}
        for ident, row in self.rows.items():
            name = doc_name(key, ident)
            check(name == row["markdown_path"])
            data = body_of(root, name)
            check(data is not None)
            text = data.decode("utf-8-sig")
            check(all(s in text for s in (ident, row["claim"], row["resolution"])))
            self.docs[ident] = data
        self.revision = digest([self.inventory_hash, hashed(self.original), key,
                                {k: hashed(v) for k, v in self.docs.items()}])
        self.history = [x for x in self.cat.get(HISTORY, []) if x["project"] == key]
        self.previous = next((e for e in self.history if e["changed"]), None)

    def status(self, state):
        items = []
        for row in self.rows.values():
            item = {k: row[k] for k in ("id", "title", "claim", "resolution", "status", "evidence_level", "reviewed_at")}
            scope = row.get("scope") or ""
            item["scope"] = "、".join(scope) if isinstance(scope, list) else scope
            item["updated_at"] = row.get("console_updated_at", "")
            items.append(item)
        history = [{k: r[k] for k in ("at", "kind", "total", "checked", "changed", "names", "reason", "changes",
                                      "proposal", "evidence") if k in r}
                   for r in self.history]
        return dict(version=VERSION, revision=self.revision, project=self.key, projects=self.projects,
                    total=len(self.cat["items"]), index_at=self.cat["updated_at"], coverage="登録された知見だけを表示します。会話履歴は収集しません。",
                    shared=self.shared, items=items, history=history, roles=roles(state),
                    can_restore=bool(self.previous and self.previous["kind"] != "restore"))

    def prepare(self, data):
        check(data.get("revision") == self.revision, STALE)
        why = clean(data["reason"])
        options = data.keys() - {"project", "revision", "reason", "action"}
        now = stamp()
        changes, names, docs = [], [], {}
        def append_note(ident, entry):
            check(entry.keys() == {"title", "claim", "scope", "resolution"})
            title = clean(entry["title"], 120)
            check(not any(x["title"].casefold() == title.casefold() for x in self.rows.values()),
                  "このプロジェクトに同名の知見があります。")
            name = doc_name(self.key, ident)
            check(body_of(self.root, name) is None)
            claim, scope, resolution = [clean(entry[k]) for k in ("claim", "scope", "resolution")]
            row = dict(id=ident, project_key=self.key, title=title, claim=claim, scope=scope, resolution=resolution,
                       observed_at=now, reviewed_at=now, console_updated_at=now, keywords=[title],
                       related_ids=[], supersedes=[], evidence_level="recorded",
                       evidence=[dict(kind="manual", path_or_url=name, locator="本人の記録", note=why)],
                       failed_attempts=[], unknowns=["独立した検証は未実施"], status="unresolved", markdown_path=name)
            self.cat["items"].append(row)
            text = (f"# {title}\n\n{ident}\n\n{claim}\n\n## 適用範囲\n\n{scope}\n\n## 対処\n\n{resolution}\n\n"
                    f"## 本人の記録\n\n{now}　{why}\n\n記録のみ。独立した検証は未実施。\n")
            docs[ident] = (None, text.encode())
            changes.append(dict(id=ident, title=title, before="", after=resolution))
            names.append(title)
        if options == {"add"}:
            append_note("manual-" + secrets.token_hex(12), data["add"])
            kind = "add"
        elif options == {"migration", "source_revision"} and data["action"] == "handoff_preview":
            # Only the full-file validator creates this in-memory preview.
            for item in data["migration"]:
                append_note(item["id"], {k: v for k, v in item.items() if k != "id"})
            kind = "import"
        elif options == {"undo"}:
            last = self.previous
            check(data["undo"] is True and last and last["kind"] in ("update", "add", "reference", "import"),
                  "このプロジェクトには復元できる直前の変更がありません。")
            prefix = vault(last["tx"])
            raw = body_of(self.root, prefix + "/catalog.json")
            check(hashed(raw) == last["backup"])
            old = {x["id"]: x for x in unpack(raw)["items"] if x["project_key"] == self.key}
            for change in last["changes"]:
                ident = change["id"]
                current = self.rows[ident]
                check(last["after"][ident] == digest([current, hashed(self.docs[ident])]), STALE)
                prior = old.get(ident)
                names.append(current["title"])
                if prior is None:
                    check((last["kind"] == "add" and ident.startswith("manual-")) or
                          (last["kind"] == "import" and last["before"][ident] is None
                           and re.fullmatch("[A-Za-z0-9][A-Za-z0-9-]{0,79}", ident)))
                    check(not any(ident in x.get("related_ids", []) + x.get("supersedes", [])
                                  for x in self.cat["items"]), "他の知見が参照しているため復元できません。")
                    self.cat["items"].remove(current)
                    docs[ident] = (self.docs[ident], None)
                    after = "追加前に戻す（本文は控えに退避）"
                else:
                    previous = body_of(self.root, prefix + "/" + ident + ".md")
                    check(previous and hashed(previous) == last["before"][ident])
                    docs[ident] = (self.docs[ident], previous)
                    current.clear()
                    current.update(prior, console_updated_at=now)
                    after = current["resolution"]
                changes.append(dict(id=ident, title=current["title"], before=change["after"], after=after))
            kind = "restore"
        else:
            check(options == {"entries"} and isinstance(data["entries"], list) and data["entries"],
                  "確認する知見を選択してください。")
            seen = set()
            for entry in data["entries"]:
                check(entry.keys() == {"id", "resolution"})
                ident = entry["id"]
                check(ident in self.rows and ident not in seen, "対象外または重複した知見があります。")
                seen.add(ident)
                row = self.rows[ident]
                names.append(row["title"])
                old, new = row["resolution"], entry["resolution"]
                if old == new:
                    continue
                clean(new)
                changes.append(dict(id=ident, title=row["title"], before=old, after=new))
                row.update(resolution=new, reviewed_at=now, console_updated_at=now)
                text = f"\n\n## 管理画面での追記　{now}\n\n現行の対処　{new}\n\n本人の記録　{why}\n"
                docs[ident] = (self.docs[ident], self.docs[ident] + text.encode())
            kind = "update" if changes else "review"
        total = len(self.rows) + (len(changes) if kind in ("add", "import") else 0)
        event = dict(at=now, tx=secrets.token_hex(16), project=self.key, kind=kind, total=total,
                     checked=len(names), changed=len(changes), names=names, reason=why, changes=changes,
                     backup=hashed(self.original), before={i: hashed(pair[0]) for i, pair in docs.items()},
                     after={x["id"]: digest([x, hashed(docs[x["id"]][1])]) for x in self.cat["items"]
                            if x["id"] in docs})
        if kind == "import":
            event["source_revision"] = data["source_revision"]
        self.cat.setdefault(HISTORY, []).insert(0, event)
        if changes:
            self.cat["updated_at"] = now
        return docs, event


def preview(book, data, proposal=None):
    _, event = book.prepare(data)
    token = secrets.token_urlsafe(32)
    while len(PENDING) >= 12:
        PENDING.popitem(last=False)
    PENDING[token] = (book.root, deepcopy(data), time.monotonic() + 300, event, proposal)
    checked, total = event["checked"], event["total"]
    label = "全件" if checked == total else "一部"
    summary = f"{label}　{checked} / {total}件を確認・{event['changed']}件変更。対象外 {total-checked}件。"
    if event["kind"] == "add":
        summary = f"1件を追加。追加後は {total}件。全件確認の日時は変わりません。"
    if event["kind"] == "restore":
        summary = f"直前の変更 {checked}件を復元。全件確認の日時は変わりません。"
    return dict(token=token, names=event["names"], changes=event["changes"], summary=summary)


def handle(root, state, data, *, approval=None):
    try:
        public_root(root)
        action = data["action"]
        project = data.get("project")
        if action == "status":
            check(data.keys() <= {"action", "project"})
            if path(root, VAULT + "/pending.json").exists():
                with writer(root):
                    recover(root)
            return Book(root, project).status(state)
        check(project is not None)
        if action == "preview":
            book = Book(root, project)
            return preview(book, data)
        check(action == "apply" and data.keys() == {"action", "token", "project"})
        saved = PENDING.pop(data["token"], None)
        check(saved and saved[0] == root and saved[1]["project"] == project and time.monotonic() <= saved[2],
              "確認が無効または期限切れです。差分を再確認してください。")
        with writer(root):
            recover(root)
            book = Book(root, project)
            docs, event = book.prepare(saved[1])
            check(event["changes"] == saved[3]["changes"] or event["kind"] == "add", STALE)
            current = Book(root, project)
            check(current.revision == book.revision, STALE)
            proposal = saved[4]
            check(proposal is None or approval is not None)
            with approval(root, current, proposal) if proposal is not None else nullcontext():
                if proposal is not None:
                    event.update(proposal=proposal["proposal"], evidence=proposal["evidence"])
                    ident = event["changes"][0]["id"]
                    prior, updated = docs[ident]
                    extra = f"\n提案の根拠（未検証）　{proposal['evidence']}\n"
                    docs[ident] = prior, updated + extra.encode()
                    changed = next(x for x in book.cat["items"] if x["id"] == ident)
                    event["after"][ident] = digest([changed, hashed(docs[ident][1])])
                commit(root, book.original, book.cat, docs, event, book.inventory_hash)
            updated = Book(root, project)
            check(updated.history[0]["tx"] == event["tx"])
            return updated.status(state)
    except NotebookError:
        raise
    except (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
        raise NotebookError(BROKEN) from None
