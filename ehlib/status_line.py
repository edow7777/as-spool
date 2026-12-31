"""Read-only summary of the public status fields. Never decides whether to close."""
from collections import defaultdict


_RUNTIME = "親が実機確認の根拠を照合"
_RELEASE = "書き手の停止と確保番号を確認後に解放"


def _checks(status):
    """Describe the existing verification summary, without inferring a runtime result."""
    unknown = ("品質検査は不明", [])
    if "verification" not in status:
        return unknown  # A legacy publication has no verification contract.
    result = status["verification"]
    if result is None:
        required = status.get("direction", {}).get("required")
        if isinstance(required, list) and "quality" not in required:
            return "品質検査は必須対象外", []
        return unknown

    if not {"state", "counts", "missing_retests", "remeasure"} <= result.keys() or not (
            {"pass", "fail", "unknown"} <= result["counts"].keys()):
        return unknown
    state = result["state"]
    counts = result["counts"]
    missing = len(result["missing_retests"])
    remeasure = len(result["remeasure"])
    if state == "verified":
        return f"現版の必須検査{counts['pass']}件合格", []

    parts = []
    if counts["fail"]:
        parts.append(f"不合格{counts['fail']}件")
    if counts["unknown"]:
        detail = f"（うち要再測定{remeasure}件）" if remeasure else ""
        parts.append(f"判定保留{counts['unknown']}件{detail}")
    if counts["pass"]:
        parts.append(f"合格{counts['pass']}件")
    if state == "unplanned":
        parts.append("必須検査は未計画")
    if missing:
        parts.append(f"再検査未選定{missing}件")
    # Failures, legacy remeasurements and missing retests can coexist.
    actions = []
    if result.get("unplanned_results"):
        parts.append(f"条件未登録{result['unplanned_results']}件")
        actions.append(("親が次版で条件を登録し再測定後に旧票と照合", "次版で再測定"))
    if state == "failed":
        actions.append(("不合格の条件を確認", "不合格確認"))
    if remeasure:
        actions.append(("該当する検査を再測定", "再測定"))
    if missing:
        actions.append(("不足する再検査を選定", "再検査選定"))
    if state == "pending" and not actions:
        actions.append(("必須検査の結果を確認", "検査結果の確認"))
    return "、".join(parts) or unknown[0], actions


def _answers(rows, offered, shared):
    # Use the same short worker names as the detail rows. Never print reply text,
    # draft content, request tokens, or an unbounded list of identifiers.
    names = sorted(f"{r['department']}/{r['worker']}" if r["worker"] in shared else r["worker"]
                   for r in rows)
    if len(names) <= 2 and len(set(names)) == len(names) and sum(map(len, names)) <= 24:
        subject = "・".join(names) + "の回答"
    else:
        subject = f"回答{len(rows)}件"
    return f"親が{subject}を照合" if offered else f"{subject}が未登録"


def _next(status, check_actions, runtime_pending):
    # The board owns the distinction between required departments and open
    # tickets, including old disputes and optional work. Do not recompute it.
    groups = defaultdict(list)
    unresolved = set(status["unresolved"])
    missing = set(status["required_missing"])
    optional = False
    for row in status["jobs"]:
        state = row["state"]
        if row["request"] not in unresolved:
            if row["current"] and state in ("pulled", "drafted"):
                optional = True
            continue
        if row["current"]:
            missing.discard(row["department"])
        elif state != "limit":
            state = "old"
        groups[state].append(row)

    # Pair each instruction with its short label so overflow keeps the
    # action type without parsing human-readable text or listing every ticket.
    hints = []
    if groups["limit"]:
        hints.append(("本人の裁定待ち", "本人裁定"))
    pending = groups["pulled"] + groups["drafted"]
    offered = groups["offered"]
    shared = {r["worker"] for r in offered} & {r["worker"] for r in pending}
    if offered:
        hints.append((_answers(offered, True, shared), "親の回答照合"))
    if pending:
        hints.append((_answers(pending, False, shared), "回答未登録"))
    if groups["old"]:
        hints.append(("親が旧版の未解決票を確認", "旧版照合"))
    if groups["disputed"]:
        hints.append(("異議は担当の再判定待ち", "担当の異議再判定"))
    if groups["deferred"]:
        hints.append(("親が保留した回答を再検討", "親の保留分"))
    if groups["queued"]:
        hints.append(("節目で保留票を再照合", "節目の再照合"))
    hints.extend(check_actions)
    if missing:
        names = "・".join(sorted(missing))
        subject = names if len(names) <= 24 else "必須部門"
        hints.append((f"親が{subject}の未回答を確認", f"{subject}の未回答"))
    if not hints:
        if unresolved:
            hints.append(("親が未解決の内訳を確認", "未解決票"))
        elif (status.get("verification") or {}).get("state") == "unplanned":
            hints.append(("親が必須検査の計画を確認", "検査計画"))
    if runtime_pending:
        hints.append((_RUNTIME, "実機照合"))
    if status["held"] and (not hints or runtime_pending):
        hints.append((_RELEASE, "解放は書き手の停止と確保番号の確認後"))
    if not hints:
        return "必須票は処理済み。任意の担当に未提出あり" if optional else "親が依頼範囲と成果を照合"
    details = [instruction for instruction, _ in hints[:3]]
    if len(hints) > 3:
        kinds = "、".join(kind for _, kind in hints[3:])
        details.append(f"ほかは内訳を確認（{kinds}）")
    return "。".join(details)


def status_line(status, *, runtime_pending=False):
    """Summarize one snapshot. The optional caller note is transient and negative only."""
    state = status.get("state")
    held = status.get("held")
    reserved = f"・出力先{held}件確保中" if held else ""
    if state == "stopped":
        return "再開しない ｜ 受付中止 ｜ 検査情報は非開示"
    if state == "expired" or status.get("expired"):
        if state == "complete":
            return "新たな依頼は不要 ｜ 受付終了・期限切れ ｜ 検査情報は非開示"
        action = "書き手の停止と確保の所有者を確認" if held else "参照期限を確認"
        return f"{action} ｜ 期限切れ{reserved} ｜ 検査情報は非開示"
    if state not in ("open", "complete") or held is None or any(
            not isinstance(status.get(k), list) for k in ("jobs", "required_missing", "unresolved")):
        return "必要な情報を確認 ｜ 受付の内訳は不明 ｜ 品質検査は不明"

    checks, check_actions = _checks(status)
    if runtime_pending:
        checks += "・実機未確認（申告）"
    elif (status.get("verification") or {}).get("state") == "verified":
        checks += "・実機の確認状況は不明"
    if state == "complete":
        action = _RUNTIME if runtime_pending else "新たな依頼は不要"
        return f"{action} ｜ 受付終了 ｜ {checks}"

    action = _next(status, check_actions, runtime_pending)
    missing = len(status["required_missing"])
    departments = f"・必須{missing}部門が未決" if missing else ""
    return f"{action} ｜ 受付中{departments}・未解決{len(status['unresolved'])}票{reserved} ｜ {checks}"
