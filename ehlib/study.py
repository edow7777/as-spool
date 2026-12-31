"""A small, scoped, offline comparison record. No scheduling, case writes or promotion."""
from collections import Counter
import re

from .contracts import code, count, digest, fields, instant, note, require, stamp
from .holdout import holdout
from . import study_quality


_CHECKS = ("assignment", "regression", "disclosure")
_COSTS = ("inspect", "setup", "reopen")
_COMMON = ("event", "study", "at", "ref")
_OBSERVATION = ("group", "version", "conditions", "checks")


def _fingerprint(value):
    require(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value),
            "評価群と条件には事前に確認した照合値を使ってください")
    return value


def _schedule(scope, plan):
    extra = ("schema", "minimum", "exclusions") if type(plan) is dict and "schema" in plan else ()
    fields(plan, ("space", "case", "rev", "hypothesis", "ref", "baseline", "candidate", "rule", "revisit",
                  "until", "pool", "pairs") + extra, ("atom",))
    require(scope and scope.space == plan["space"] and scope.case == plan["case"],
            "試行を始めた親・プロジェクト・案件が必要です")
    count(plan["rev"])
    code(plan["hypothesis"])
    code(plan["ref"])
    require(code(plan["baseline"]) != code(plan["candidate"]), "現行と提案を別々に指定してください")
    note(plan["rule"], 300)
    note(plan["revisit"], 300)
    instant(plan["until"])
    if "atom" in plan:
        fields(plan["atom"], ("signal", "condition", "check", "counterexample", "timing"))
        for value in plan["atom"].values():
            note(value, 300)
        require(plan["atom"]["timing"] in ("now", "later"), "介入の時点を確認してください")
    pool = holdout(plan["pool"])
    eligible = {row["group"]: row for row in pool["evaluation"]}
    pairs = plan["pairs"]
    require(type(pairs) is list and len(pairs) <= 2, "試行前に最大2群を固定してください")
    expectations = study_quality.validate_plan(plan) if extra else None
    schedule, groups, inputs = [], set(), set()
    for pair in pairs:
        if not extra:
            fields(pair, ("group", "conditions"))
        group = _fingerprint(pair["group"])
        conditions = _fingerprint(pair["conditions"])
        require(group in eligible and group not in groups, "未見の異なる評価群を指定してください")
        require(conditions not in inputs, "同じ入力と条件の組を別の評価群として数えられません")
        groups.add(group)
        inputs.add(conditions)
        for arm in study_quality.arms(pair) if extra else ("baseline", "candidate"):
            schedule.append(dict(group=group, version=plan[arm], conditions=conditions))
    return pool["cohort"], schedule, expectations


def _validate_event(event, binding, expectations):
    require(type(event) is dict, "観測記録を確認してください")
    observation = "checks" in event
    if observation:
        optional = ("work", "stop", "retry_of", "fix_ref")
        fields(event, _COMMON + _OBSERVATION, optional + (("actual",) if expectations is not None else ()))
        _fingerprint(event["group"])
        if expectations is not None:
            study_quality.validate_actual(event, expectations)
        _fingerprint(event["conditions"])
        code(event["version"])
        fields(event["checks"], _CHECKS)
        require(all(v in ("pass", "fail", "unknown", "error") for v in event["checks"].values()),
                "誤一致・回帰・開示の結果を分けてください")
        for k in ("retry_of", "fix_ref"):
            if k in event:
                code(event[k])
    else:
        fields(event, _COMMON + ("stop",))
    if "stop" in event:
        reasons = event["stop"]
        require(type(reasons) is list and 0 < len(reasons) <= 3
                and all(r in ("owner", "scope", "budget") for r in reasons)
                and len(set(reasons)) == len(reasons), "停止理由を確認してください")
    code(event["event"])
    code(event["ref"])
    instant(event["at"])
    require(event["study"] == binding, "同じ試行の記録が必要です")


def _costs(event):
    work = event.get("work")
    if (type(work) is not dict or work.keys() != set(_COSTS)
            or not all(type(v) is int and 0 <= v <= 1_000_000 for v in work.values())):
        return None
    return work


# At most five observations contribute to a comparison. Only non-reconstructible
# entries need extra receipts. Bound those across calls to keep the CLI JSON readable
# by read_data (256 KiB), even with the longest allowed notes and all three alerts.
_MAX_REPLAY = 512
_ALERT_LABELS = {"assignment":"誤一致", "regression":"既存検査の後退", "disclosure":"担当外への開示"}


def _identity(binding, item):
    return digest([binding, item["event"]])


def _proof(item):
    failed = sorted(k for k, value in item.get("checks", {}).items() if value == "fail")
    return dict(fingerprint=digest(item), failed=failed)


def _failures(values):
    require(type(values) is list and all(v in _CHECKS for v in values) and values == sorted(set(values)),
            "重大違反の申告内容を確認してください")
    return set(values)


def _restore_replay(before, binding, history, overrun, reasons, expectations):
    # Do not seed the index with a redacted event as if that were the original input.
    extra = before.get("replay", {})
    require(type(extra) is dict and len(extra) <= _MAX_REPLAY, "再送の照合記録を確認してください")
    for key, proof in extra.items():
        _fingerprint(key)
        fields(proof, ("fingerprint", "failed"))
        _fingerprint(proof["fingerprint"])
        _failures(proof["failed"])
    reports = _failures(before.get("conflicting_critical", []))
    require(not reports or "conflicting_id" in reasons, "番号の衝突記録がありません")
    seen, hidden = {}, 0
    for item in history:
        _validate_event(item, binding, expectations)
        key = _identity(binding, item)
        require(key not in seen, "保存した観測番号が重複しています")
        if "checks" in item and "work" not in item and (expectations is None or key in extra):
            hidden += 1
            saved = extra.get(key)
            require("replay" not in before or saved and saved["failed"] == _proof(item)["failed"],
                    "非表示項目の照合記録が一致しません")
            # A legacy writer discarded the cost before saving. A change to the visible
            # fields still proves a conflict, even if the original cost is lost.
            seen[key] = saved or dict(fingerprint=None, visible=digest(item), failed=_proof(item)["failed"])
        else:
            require(key not in extra, "同じ観測番号の照合記録が重複しています")
            seen[key] = _proof(item)
    legacy_gap = "replay" not in before and bool(overrun or hidden)
    require(legacy_gap or len(extra) == overrun + hidden, "保存した照合記録の件数が異なります")
    seen.update(extra)
    return dict(extra), seen, reports, legacy_gap


def _previous(before, plan, now):
    require(type(before) is dict and before.get("receipt") == digest(
        {k: v for k, v in before.items() if k != "receipt"}), "直前の試行記録が一致しません")
    require(before.get("plan") == digest(plan) and instant(before.get("started")) <= now
            and type(before.get("history")) is list and len(before["history"]) <= 5,
            "試行計画や親・版が変わりました。旧結果とは分けてください")
    if "schema" in plan or "schema" in before:
        require(before.get("schema") == plan.get("schema") == "study-2"
                and before.get("design") == plan["pairs"] and before.get("exclusions") == plan["exclusions"]
                and digest(before.get("minimum")) == digest(plan["minimum"]),
                "開始時の比較条件と試行形式を確認してください")
    return before["started"]


def study(scope, plan, before=None, events=None):
    """Fold observations into the last sealed record. Accept the same event once, including after closure."""
    cohort, schedule, expectations = _schedule(scope, plan)
    quality_mode = expectations is not None
    costs = study_quality.costs if quality_mode else _costs
    require((before is None) == (events is None), "事前記録と観測一覧を対で指定してください")
    now_text = stamp()
    now, until = instant(now_text), instant(plan["until"])
    started = now_text if before is None else _previous(before, plan, now)
    binding = digest([plan.get("schema", "study-1"), digest(plan), cohort, schedule, started])
    if before is None:
        history, events = [], []
        prior_reasons = []
        duplicates = overrun = 0
    else:
        require(before.get("study") == binding and type(events) is list and len(events) <= 128,
                "同一試行の観測を128件以内で指定してください")
        history = before["history"]
        prior_reasons = before.get("reasons", [])
        duplicates, overrun = before.get("duplicates", 0), before.get("overrun", 0)
        require(type(prior_reasons) is list and all(code(r) for r in prior_reasons)
                and type(duplicates) is int and duplicates >= 0 and type(overrun) is int and overrun >= 0,
                "直前の結果を確認してください")

    prior_reasons = set(prior_reasons) - {"insufficient_groups"}
    extra, seen, reports, legacy_gap = _restore_replay(before or {}, binding, history, overrun, prior_reasons,
                                                       expectations)
    reasons, accepted, measured = set(), [], []
    retry = None
    errors = 0
    work = Counter()
    last = instant(started)
    if not schedule:
        reasons.add("no_groups")
    if last >= until:
        reasons.add("expired")
    # Rebuild measured costs from the sealed observations. Extra entries cannot replace
    # a group or re-open a halted run. Preserve simultaneous reasons even on bad costs.
    for idx, item in enumerate([*history, *events]):
        if idx == len(history):
            reasons.update(prior_reasons)
            if len(measured) < len(schedule) and now >= until:
                reasons.add("expired")
        replaying = idx < len(history)
        if replaying:
            require(not reasons and len(measured) < len(schedule), "終了後の記録が測定履歴に入っています")
        else:
            try:
                # Do not attach a report from an unrelated study to a local event ID.
                _validate_event(item, binding, expectations)
                key, proof = _identity(binding, item), _proof(item)
            except (ValueError, RecursionError, OverflowError):
                reasons.add("invalid_event")
                continue
            first = seen.get(key)
            if first is not None:
                if (first["fingerprint"] is None and costs(item) is None
                        and first["visible"] == digest({k:v for k,v in item.items() if k != "work"})):
                    reasons.add("replay_incomplete")
                elif first["fingerprint"] == proof["fingerprint"]:
                    duplicates += 1
                else:
                    reasons.add("conflicting_id")
                    reports.update(first["failed"])
                    reports.update(proof["failed"])
                continue
            if legacy_gap:
                reasons.add("replay_incomplete")
                continue
            if len(extra) >= _MAX_REPLAY:
                reasons.add("replay_limit")
                continue
            seen[key] = proof
            if reasons or len(measured) == len(schedule):
                extra[key] = proof
                overrun += 1
                reasons.add("overrun")
                continue
        at = instant(item["at"])
        if not last <= at <= now:
            reasons.add("invalid_time")
        if at >= until:
            reasons.add("expired")
        last = at
        reasons.update(item.get("stop", []))
        if "checks" not in item:
            accepted.append(item)
            continue

        checks = item["checks"]
        reasons.update(k for k in _CHECKS if checks[k] == "fail")
        if "unknown" in checks.values():
            reasons.add("unconfirmed")
        error = "error" in checks.values()
        if error:
            errors += 1
            if errors > 1:
                reasons.add("error_limit")
        expected = schedule[len(measured)]
        if any(item[k] != expected[k] for k in expected):
            reasons.add("changed_basis")
        if retry:
            if item.get("retry_of") != retry or not item.get("fix_ref"):
                reasons.add("unverified_retry")
        elif "retry_of" in item or "fix_ref" in item:
            reasons.add("unsolicited_retry")
        effort = costs(item)
        if quality_mode and replaying and _identity(binding, item) in extra:
            effort = None
        if effort is None:
            reasons.add("missing_work")
            # An invalid cost object may contain private text. It must never be echoed.
            if not replaying:
                extra[key] = proof
            item = {k: v for k, v in item.items() if k != "work"}
        accepted.append(item)
        if reasons:
            if error:
                reasons.add("execution_error")
            continue
        if quality_mode:
            study_quality.accumulate(work, effort)
        else:
            work.update(effort)
        if error:
            retry = item["event"]
        else:
            if quality_mode:
                measured.append(dict(expected, work=dict(work), ref=item["ref"],
                                     expected=expectations[item["group"]], actual=item.get("actual", {})))
            else:
                measured.append(dict(expected, work=dict(work), total=sum(work.values()), ref=item["ref"]))
            work.clear()
            retry = None

    reasons.update(prior_reasons)
    if len(measured) < len(schedule) and now >= until:
        reasons.add("expired")
    pairs = []
    if not quality_mode:
        for i in range(0, len(measured)-1, 2):
            a, b = measured[i:i+2]
            pairs.append(dict(group=a["group"], baseline=a["total"], candidate=b["total"],
                              difference=b["total"]-a["total"]))
    effect = "unknown"
    if reasons:
        state = "stopped"
    elif len(measured) == len(schedule):
        state = "closed"
        if not quality_mode and len(pairs) == 2:
            deltas = [p["difference"] for p in pairs]
            effect = "extra_work" if max(deltas) > 0 else "improved" if min(deltas) < 0 else "unchanged"
        elif not quality_mode:
            reasons.add("insufficient_groups")
    else:
        state = "retry" if retry else "running" if measured else "ready"
    pending = schedule[len(measured):]
    result = dict(state=state, effect=effect, study=binding, plan=digest(plan), started=started,
                  space=scope.space, case=plan["case"], rev=plan["rev"], hypothesis=plan["hypothesis"],
                  rule=plan["rule"], until=plan["until"], cohort=cohort,
                  reasons=sorted(reasons), critical=sorted(reasons.intersection(_CHECKS)), history=accepted,
                  duplicates=duplicates, overrun=overrun, errors=errors, retry_of=retry if state == "retry" else None,
                  measured=measured, pairs=pairs, remaining=len(pending),
                  next=pending[0] if pending and not reasons else None,
                  ref=plan["ref"], revisit=plan["revisit"], automatic_adoption=False)
    if quality_mode:
        study_quality.summarize(plan, result)
    if extra:
        result["replay"] = extra
    if reports:
        # This is a contested report, separate from findings in the accepted history.
        result["conflicting_critical"] = sorted(reports)
        labels = "・".join(_ALERT_LABELS[k] for k in sorted(reports))
        result["warning"] = f"同じ番号で報告が衝突。重大違反の申告あり（{labels}）。原記録を照合してください"
    if reasons.intersection(("replay_incomplete", "replay_limit")):
        result["replay_notice"] = "照合記録が不足しています。未照合分を新規・再送・衝突のいずれにも数えていません"
    if "atom" in plan:
        result["atom"] = plan["atom"]
        result["atom_id"] = digest(plan["atom"])
    return dict(result, receipt=digest(result))
