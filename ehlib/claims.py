"""Coordinate cooperating writers without storing paths or exposing other cases."""
import os
from pathlib import Path
from uuid import uuid4

from .contracts import code, count, digest, require, unpack
from .store import find, save, transaction


def _key(raw):
    require(isinstance(raw, str) and raw.strip() == raw and 0 < len(raw) < 4096,
            "同じ出力先の絶対パスか name:共通名 を指定してください")
    if raw.startswith("name:"):
        return {"id": digest(["name", code(raw[5:]).casefold()]), "parents": []}
    path = Path(raw)
    require(path.is_absolute() and not str(path).startswith(("//", "\\\\"))
            and ":" not in raw[len(path.drive):], "同じPCの絶対パスを指定してください")
    p = path.resolve(strict=False)
    require(p != p.parent and not str(p).startswith(("//", "\\\\"))
            and all(not s.endswith((" ", ".")) for s in p.parts[1:]),
            "出力先をファイルまたは対象のディレクトリに絞ってください")
    if p.is_file():
        require(p.stat().st_nlink == 1, "共有実体を持つファイルには共通の name: を使ってください")
    def key(q):
        return digest(["local", os.path.normcase(str(q)).casefold()])
    return {"id": key(p), "parents": [key(q) for q in p.parents if q != q.parent]}


def claim(board, rev, targets):
    require(board.scope and isinstance(targets, list) and 0 < len(targets) <= 64,
            "案件と1～64件の書込先を指定してください")
    wanted = {item["id"]: item for item in map(_key, targets)}
    with transaction(board.path) as con:
        case = find(con, board.scope.case, scope=board.scope)
        board._guard(case, rev)
        owner = board.scope.key(board.scope.case)
        for (raw,) in con.execute("SELECT data FROM cases WHERE id<>?", (owner,)):
            other = unpack(raw)
            if other["state"] != "open":
                continue
            for prev in other.get("claims", {}).values():
                require(not any(prev["id"] == cur["id"] or prev["id"] in cur["parents"]
                                or cur["id"] in prev["parents"] for cur in wanted.values()),
                        "別案件が同じ書込先を使用中です。対象を変更せず、解放後に再照合してください")
        claims = case.setdefault("claims", {})
        new = wanted.keys() - claims.keys()
        if new:
            claims.update(wanted)
            case["claim_id"] = uuid4().hex
            save(con, case, "claim", added=len(new))
        return {"held": len(claims), "added": len(new), "claim_id": case["claim_id"]}


def release(board, rev, claim_id):
    require(board.scope, "案件を指定してください")
    with transaction(board.path) as con:
        case = find(con, board.scope.case, scope=board.scope)
        # Expiry ends access to the record but does not prove a writer stopped.
        # Allow an explicit release, with no view of case contents.
        require(case["current"]["rev"] == count(rev), "対象版が異なります")
        require(case.get("claim_id") == code(claim_id), "書込先の確保が更新されています")
        size = len(case.pop("claims", {}))
        if size:
            case.pop("claim_id")
            save(con, case, "release", removed=size)
        return {"released": size}
