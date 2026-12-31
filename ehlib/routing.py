"""One per-machine path for new handoffs. No external calls or authority changes."""
from . import board
from .contracts import digest, require, stamp, unpack, pack
from .registry import ROOT, registry
from .routing_log import HEAD, SOURCE, admit, entries
from .store import find, location, transaction

DIRECT = {
    "audit": "親が独立点検を手配し、未解決の異議を確認する。",
    "quality": "cards の一覧から必要な検査だけを選ぶ。",
    "knowledge": "許可された索引から対象プロジェクトに絞って要約を読む。",
    "evolution": "親が候補と根拠を照合する。自動採用なし。",
    "explore": "親が必要な別案を検討する。",
}


def switch(path, department, mode, expected):
    departments = registry()["departments"]
    require(department in departments and mode in ("standard", "direct"), "部門と切替先を確認してください")
    require(type(expected) is int and expected >= 0, "guide が示した generation を指定してください")
    with transaction(path, create=True) as con:
        generation, changes, previous = entries(con)
        require(expected == generation, "別の切替が先に完了しました。guide で現在の経路を再確認してください")
        changed = changes.get(department, "standard") != mode
        if changed:
            generation += 1
            event = dict(seq=generation, at=stamp(), department=department, mode=mode)
            marker = digest([previous, event])
            con.execute("INSERT INTO events VALUES(?,?,?)", (SOURCE, pack(event), marker))
            con.execute("DELETE FROM events WHERE source=?", (HEAD,))
            con.execute("INSERT INTO events VALUES(?,?,?)", (HEAD, str(generation), marker))
        pinned = sum(board.live(case) and department in case["current"]["audience"]
                     for (raw,) in con.execute("SELECT data FROM cases") for case in [unpack(raw)])
        return dict(generation=generation, department=department, mode=mode, changed=changed,
                    existing_assignments=pinned, applies="new-assignments")


def guide(path, names=(), *, scope=None):
    departments = registry()["departments"]
    chosen = list(names or sorted(departments))
    require(all(isinstance(name, str) and name in departments for name in chosen)
            and len(chosen) == len(set(chosen)), "部門名の重複または未登録です")
    generation, changes, existing = 0, {}, set()
    file = location(path)
    state = "new" if scope else "unscoped"
    if file.is_file():
        with transaction(path, write=False) as con:
            generation, changes, _ = entries(con)
            if scope:
                case = find(con, scope.case, optional=True, scope=scope)
                if case:
                    require(board.live(case), "終了または期限切れです")
                    state = "open"
                    existing = set(case["current"]["audience"])
                    if not names:
                        chosen = sorted(existing)
    elif file.parent.exists():
        require(not any(file.parent.iterdir()), "専用領域の状態を確認してください")
    routes = {}
    for name in chosen:
        pinned = name in existing
        mode = "standard" if pinned else changes.get(name, "standard")
        row = dict(mode=mode, existing=pinned)
        if mode == "standard":
            row["instructions"] = str(ROOT / "departments" / name / "AGENTS.md")
        else:
            row["instructions"] = DIRECT.get(name, "この部門への新規の受け渡しを停止する。")
        routes[name] = row
    return dict(generation=generation, operator=str(ROOT / "operator" / "AGENTS.md"),
                space=scope.space if scope else None, case=scope.case if scope else None, state=state,
                director={"instructions": str(ROOT / "docs" / "director.md"),
                          "intake": "単純なら直接。支援が必要なら plan で条件を確認し、受け渡しは direct で開始",
                          "external": False},
                routes=routes, authority="local-advice-only",
                audit="点検は助言のみ。外部への送信なし。")
