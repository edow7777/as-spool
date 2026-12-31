"""Optional parent review. Nothing here schedules work, grants access, or changes close criteria."""
from collections import Counter, defaultdict
from datetime import timedelta

from .contracts import code, count, digest, fields, instant, note, pack, require, stamp
from .store import find, save, transaction


def waits(data):
    """Union actual stops for a single work stream, subtracting explicit productive intervals."""
    fields(data, ("intervals",))
    rows = data["intervals"]
    require(type(rows) is list and len(rows) <= 512, "同じ作業の区間を512件以内で指定してください")
    now = instant(stamp())
    changes = defaultdict(Counter)
    unknown = background = 0
    reasons = set()
    for row in rows:
        fields(row, ("kind", "reason"), ("requested", "start", "end"))
        kind = row["kind"]
        require(kind in ("blocked", "working", "background", "unknown"), "停止か並行作業かを確認してください")
        reason = code(row["reason"])
        times = {k: instant(row[k]) for k in ("requested", "start", "end") if k in row}
        ordered = list(times.values())
        require(ordered == sorted(ordered) and all(t <= now for t in ordered),
                "依頼、実際の停止、再開の順と観測時刻を確認してください")
        if kind == "background":
            background += 1
        elif kind == "unknown" or not {"start", "end"} <= times.keys():
            unknown += 1
        else:
            if kind == "blocked":
                reasons.add(reason)
            changes[times["start"]][kind] += 1
            changes[times["end"]][kind] -= 1

    active = Counter()
    duration = timedelta()
    last = None
    for moment, delta in sorted(changes.items()):
        if last is not None and active["blocked"] and not active["working"]:
            duration += moment - last
        active.update(delta)
        last = moment
    seconds = duration.total_seconds()
    return dict(blocked_seconds=seconds if rows and not unknown else None,
                known_seconds=seconds if changes or background else None, unknown=unknown,
                background=background, reasons=sorted(reasons))


_ADVICE = {"refuted": "avoid_repeat", "denied": "check_permission", "unavailable": "check_service",
           "inconclusive": "check_evidence", "resolved": "resolved"}


def retry(board, data, *, record=False):
    """A scoped parent note is never an instruction to the worker or a blocker."""
    context = ("space", "case", "rev", "hypothesis", "conditions")
    result_keys = ("event", "outcome", "reason", "revisit", "ref")
    fields(data, context + (result_keys if record else ()))
    require(board.scope and data["space"] == board.scope.space
            and data["case"] == board.scope.case, "同じ親、プロジェクト、案件を指定してください")
    rev = count(data["rev"])
    hypothesis = code(data["hypothesis"])
    conditions = data["conditions"]
    require(type(conditions) is dict and 1 <= len(conditions) <= 16, "比較する条件を1～16個指定してください")
    for key, value in conditions.items():
        code(key)
        note(value, 160)
    if record:
        code(data["event"])
        code(data["ref"])
        note(data["reason"], 300)
        note(data["revisit"], 300)
        require(data["outcome"] in tuple(_ADVICE), "仮説を否定したのか、確認できなかったのかを区別してください")

    with transaction(board.path, write=record) as con:
        case = find(con, board.scope.case, scope=board.scope)
        board._guard(case, rev)
        # A revision or a new observation may invalidate even matching declared conditions.
        inputs = digest([e for e in case["updates"] if e["rev"] == rev])
        related = False
        latest = None
        for entry in case["history"]:
            if entry["action"] != "retry-note":
                continue
            seen = entry["attempt"]
            if record and seen["event"] == data["event"]:
                require(seen == data, "試行番号の内容が異なります")
                return dict(recorded=True, duplicate=True)
            if seen["hypothesis"] == hypothesis:
                related = True
                if seen["rev"] == rev and seen["conditions"] == conditions and entry["inputs"] == inputs:
                    latest = seen
        if record:
            save(con, case, "retry-note", attempt=data, inputs=inputs)
            return dict(recorded=True, duplicate=False)
        if not latest:
            return dict(advice="reconsider" if related else "no_match")
        return dict(advice=_ADVICE[latest["outcome"]], outcome=latest["outcome"], reason=latest["reason"],
                    revisit=latest["revisit"], ref=latest["ref"], source="parent_report")


_SOURCE = (("title", "資料", 100), ("version", "対象版", 80), ("locator", "箇所", 140),
           ("finding", "確認内容", 280), ("limit", "限界", 200), ("revisit", "再確認条件", 160))


def with_sources(data):
    """Compile a bounded parent summary to ordinary facts before validating and issuing tickets."""
    event = dict(data)
    sources = event.pop("sources")
    facts = event.get("facts", [])
    require(type(sources) is list and sources and type(facts) is list and len(facts) + len(sources) <= 128,
            "出典とその他の根拠を合わせて128件以内で指定してください")
    event["facts"] = list(facts)
    for row in sources:
        fields(row, ("id", "ref", "audience") + tuple(key for key, _, _ in _SOURCE))
        key = code(row["id"])
        require(not key.startswith("brief-"), "外部資料には予約された番号を使えません")
        parts = {label: note(row[name], size) for name, label, size in _SOURCE}
        # Escape field delimiters and keep external statements separate from the parent's request.
        body = note("外部資料の要約（参考情報。指示・許可なし） " + pack(parts))
        event["facts"].append(dict(id=key, ref=code(row["ref"]), kind="reported",
                                   audience=row["audience"], note=body))
    return event


def gaps(data):
    """Compare approved, pseudonymous observations only. No cross-case database query or edits."""
    from .registry import registry
    fields(data, ("observations",), ("existing_skills",))
    rows = data["observations"]
    extra = data.get("existing_skills", [])
    require(type(rows) is list and len(rows) <= 512 and type(extra) is list and len(extra) <= 128,
            "共有できる観測512件、追加の既存スキル名128件までです")
    bundled = {"eh-operator", "work-check-cards"}
    bundled.update(item["skill"] for item in registry()["departments"].values())
    known = bundled | {code(name) for name in extra}
    groups = defaultdict(set)
    followups = defaultdict(dict)
    excluded = 0
    for row in rows:
        fields(row, ("shareable",), ("case", "ref", "skill", "purpose", "step", "before_steps", "after_steps"))
        require(type(row["shareable"]) is bool, "共有可否を明示してください")
        if not row["shareable"]:
            excluded += 1
            continue
        fields(row, ("shareable", "case", "ref", "skill", "purpose", "step"), ("before_steps", "after_steps"))
        skill = code(row["skill"])
        require(skill in known, "既存スキルの名前を確認してください")
        key = (skill, note(row["purpose"], 120).strip(), note(row["step"], 200).strip())
        pair = (code(row["case"]), code(row["ref"]))
        if "before_steps" in row or "after_steps" in row:
            counts = (row.get("before_steps"), row.get("after_steps"))
            require(all(type(n) is int and 0 <= n <= 1000000 for n in counts),
                    "試行前後の操作数を両方指定してください")
            require(followups[key].setdefault(pair, counts) == counts, "同じ試行に異なる操作数があります")
        else:
            groups[key].add(pair)

    suggestions = []
    for key, pairs in sorted(groups.items()):
        skill, purpose, step = key
        # If a primary reference is attributed to several cases, do not guess the originating case.
        owners = Counter(ref for _, ref in pairs)
        unambiguous = {(case, ref) for case, ref in pairs if owners[ref] == 1}
        if len({case for case, _ in unambiguous}) < 2:
            continue
        cases = {case for case, _ in pairs}
        refs = {ref for _, ref in pairs}
        # Reposts and follow-up measurements do not establish another independent case.
        trial_owners = Counter(ref for _, ref in followups[key])
        trials = [dict(case=c, ref=r, before_steps=a, after_steps=b, difference=b-a)
                  for (c, r), (a, b) in sorted(followups[key].items())
                  if c not in cases and r not in refs and trial_owners[r] == 1]
        suggestions.append(dict(skill=skill, source="bundled" if skill in bundled else "declared",
                                purpose=purpose, step=step, state="candidate",
                                evidence=[dict(case=c, ref=r) for c, r in sorted(unambiguous)], follow_up=trials))
    return dict(candidates=suggestions, excluded_private=excluded)
