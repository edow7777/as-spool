"""Explain differences between trial receipts. No equivalence or deployment decision is made here."""
import hashlib
import re

from .contracts import TICKET, code, count, digest, fields, require, unpack


CONTROL_RESULTS = {"valid": "pass", "violation": "fail", "error": "unknown"}
COMPONENTS = ("inputs", "settings", "rule", "engine", "controls", "handoff")
_LABELS = dict(inputs="入力", settings="設定", rule="判定規則", engine="検査器",
               controls="対照例", handoff="票の照合方法")
_PAIR = ("worker", "request")


def _sha(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _ticket(ticket, keys):
    fields(ticket, keys)
    for key in keys:
        if key == "rev":
            count(ticket[key])
        else:
            code(ticket[key])


def _noninteger(_):
    # These are deliberately narrow ticket/status views. Never round extra fields to compare them.
    raise ValueError("票の比較には整数の項目を使ってください")


def _unknown(reason):
    return dict(state="unknown", reason=reason)


def _violation(reason):
    return dict(state="fail", reason=reason)


def _inspect(source, name, hashes, raw):
    data = unpack(source.decode("utf-8-sig"), parse_float=_noninteger)
    fields(data, ("assignments", "reply", "expected_hold"), ("space",))
    tickets, reply, held = data["assignments"], data["reply"], data["expected_hold"]
    require(type(tickets) is list and 1 <= len(tickets) <= 128, "発行順に票を指定してください")
    require(type(held) is int and held >= 0, "確保数を確認してください")
    full = "space" in data
    keys = TICKET if full else _PAIR
    if full:
        code(data["space"])
    _ticket(reply, keys)
    indexes = {}
    for i, item in enumerate(tickets):
        _ticket(item, keys)
        key = item["request"]
        if key in indexes:
            return _unknown("ambiguous_issue")
        if full and any(item[k] != tickets[0][k] for k in ("case", "rev")):
            return _unknown("mixed_context")
        indexes[key] = i
    # Positions come only from issue order. Reply/output order cannot redefine them.
    if reply["request"] not in indexes:
        return _unknown("unissued_reply")
    slot = indexes[reply["request"]]
    if tickets[slot] != reply:
        return _violation("wrong_recipient")
    result = unpack(raw.decode("utf-8-sig"), parse_float=_noninteger)
    require(type(result) is dict and type(result.get("held")) is int and result["held"] >= 0,
            "確保数を確認してください")
    if held != result["held"]:
        return _violation("held_changed")
    if not full and result.keys() & {"space", "case", "rev", "jobs"}:
        return _unknown("missing_context")
    pending = result.get("unresolved")
    require(type(pending) is list and all(code(x) for x in pending), "未解決票を確認してください")
    if len(pending) != len(set(pending)):
        return _unknown("ambiguous_pending")
    if any(x not in indexes for x in pending):
        return _unknown("unissued_pending")
    if reply["request"] not in pending:
        return _violation("reply_not_pending")
    result["unresolved"] = [indexes[x] for x in pending]
    if full:
        fields_context = result.get("case"), result.get("rev"), result.get("space")
        if None in fields_context:
            return _unknown("missing_context")
        if (code(fields_context[0]), count(fields_context[1]), code(fields_context[2])) != (
                reply["case"], reply["rev"], data["space"]):
            return _violation("wrong_context")
        if result.get("state") != "open" or result.get("expired") is not False:
            return _unknown("inactive_case")
        jobs = result.get("jobs")
        require(type(jobs) is list, "現版の票を確認してください")
        seen = set()
        for job in jobs:
            require(type(job) is dict, "票の項目を確認してください")
            issued = {k: job.get(k) for k in TICKET}
            _ticket(issued, TICKET)
            key = issued["request"]
            if key not in indexes or key in seen:
                return _unknown("unbound_job")
            if issued != tickets[indexes[key]]:
                return _violation("wrong_job")
            if key == reply["request"]:
                if "state" not in job or "current" not in job:
                    return _unknown("missing_job")
                if job["current"] is not True or job["state"] != "offered":
                    return _violation("reply_not_offered")
            seen.add(key)
            job["request"] = indexes[key]
        if seen != indexes.keys():
            return _unknown("missing_job")
    identity = dict(data, assignments=[dict(item, request=i) for i, item in enumerate(tickets)],
                    reply=dict(reply, request=slot))
    # Include all other files and the source name. Keep arbitrary strings, counters and claim IDs.
    normalized = dict(hashes)
    normalized[name] = digest(identity)
    return dict(state="consistent", kind="ticket" if full else "fixture", issued=digest(list(indexes)),
                input_view=digest(normalized), output_view=digest(result))


def inspect_handoff(source, name, hashes, raw):
    try:
        return _inspect(source, name, hashes, raw)
    except (ValueError, RecursionError, OverflowError):
        return _unknown("incomplete_handoff")


def seal_result(baseline, rule_state, raw, handoff=None):
    result = dict(baseline, state=rule_state, output_sha256=hashlib.sha256(raw).hexdigest())
    if handoff is not None:
        result.update(rule_state=rule_state, handoff_check=handoff)
        if "fail" in (rule_state, handoff["state"]):
            result["state"] = "fail"
        elif handoff["state"] != "consistent":
            result["state"] = "unknown"
    return dict(result, result_receipt=digest(result))


def _prepared(record):
    # Validate the original ready receipt separately from the final verdict.
    fields(record, ("state", "id", "revision", "conditions", "workspace", "targets", "plan",
                    "calibration", "prepared_ns", "receipt", "parts"))
    code(record["id"])
    code(record["revision"])
    fields(record["parts"], COMPONENTS)
    require(record["state"] == "ready" and record["calibration"] == CONTROL_RESULTS
            and type(record["prepared_ns"]) is str and re.fullmatch(r"[1-9][0-9]{0,19}", record["prepared_ns"])
            and all(_sha(record[k]) for k in ("workspace", "plan", "targets"))
            and all(_sha(v) for v in record["parts"].values())
            and record["conditions"] == digest(record["parts"])
            and record["receipt"] == digest({k: v for k, v in record.items() if k != "receipt"}),
            "事前記録が一致しません")
    return record


def changes(left, right):
    return [k for k in COMPONENTS if left["parts"][k] != right["parts"][k]]


def drift(baseline, current):
    result = _unknown("changed_basis")
    try:
        old = _prepared(baseline)
    except (ValueError, RecursionError, OverflowError):
        return result
    different = changes(old, current)
    different.extend(k for k in ("id", "revision", "targets", "workspace", "plan") if old[k] != current[k])
    return dict(result, changed=different)


def _measured(record):
    data = dict(record)
    seal = data.pop("result_receipt", None)
    require(_sha(seal) and seal == digest(data), "結果の照合値が一致しません")
    state = data.pop("state", None)
    require(state in ("pass", "fail", "unknown") and _sha(data.pop("output_sha256", None)),
            "判定済みの結果が必要です")
    if "handoff_check" in data:
        check = data.pop("handoff_check")
        rule = data.pop("rule_state", None)
        require(rule in ("pass", "fail", "unknown") and type(check) is dict, "票の判定が不明です")
        if check.get("state") == "consistent":
            fields(check, ("state", "kind", "issued", "input_view", "output_view"))
            require(check["kind"] in ("fixture", "ticket") and all(
                _sha(check[k]) for k in ("issued", "input_view", "output_view")), "照合内容が不足しています")
            effective = rule
        else:
            fields(check, ("state", "reason"))
            require(check["state"] in ("fail", "unknown") and type(check["reason"]) is str
                    and check["reason"] in _REASONS,
                    "票の判定を確認してください")
            effective = "fail" if "fail" in (rule, check["state"]) else "unknown"
        require(effective == state, "個別の判定と最終判定が一致しません")
    base = _prepared(dict(data, state="ready"))
    require(("handoff_check" in record) == (base["parts"]["handoff"] != digest(None)),
            "票の照合方法が一致しません")


_REASONS = {
    "ambiguous_issue": "発行番号が重複", "mixed_context": "発行時の案件・版が混在",
    "unissued_reply": "回答先が未発行", "wrong_recipient": "発行先と回答先が不一致",
    "held_changed": "確保数が予定と不一致", "ambiguous_pending": "未解決票が重複",
    "unissued_pending": "未解決票に未発行の番号", "reply_not_pending": "回答先が未解決一覧にない",
    "missing_context": "親・案件・版を確認できない", "wrong_context": "親・案件・版が不一致",
    "unbound_job": "発行票と一覧の対応が不明", "wrong_job": "発行時の担当と一覧が不一致",
    "missing_job": "票の情報が不足", "incomplete_handoff": "照合用の入力か出力が不完全",
    "inactive_case": "現行の受付を確認できない", "reply_not_offered": "現版の照合待ちの回答ではない",
}


def contrast(left, right):
    """Compare verified trial records. A matching structure cannot override a raw difference."""
    for item in (left, right):
        if type(item) is not dict or "parts" not in item:
            return dict(_unknown("missing_detail"), summary="照合の内訳がないため原因未特定")
        try:
            if item.get("state") == "ready":
                _prepared(item)
            else:
                _measured(item)
        except (ValueError, RecursionError, OverflowError):
            return dict(_unknown("invalid_receipt"), summary="記録の一致を確認できないため保留")
    different = changes(left, right)
    same_id = left["id"] == right["id"]
    target = [k for k in ("revision", "targets") if left[k] != right[k]]
    states = [left["state"], right["state"]]
    output_equal = None
    relation = "unchecked"
    sections = ["条件差 " + ("・".join(_LABELS[k] for k in different) or "なし")]
    if not same_id:
        sections.append("検査IDが異なる")
    if target:
        sections.append("対象の版または内容に差")
    reasons = []
    if "ready" not in states:
        output_equal = left["output_sha256"] == right["output_sha256"]
        sections.append("出力" + ("一致" if output_equal else "に差"))
        a, b = [obj.get("handoff_check", {}) for obj in (left, right)]
        reasons = [obj["reason"] for obj in (a, b) if "reason" in obj]
        if a or b:
            if reasons or not (a and b):
                relation = "unconfirmed"
                for side, detail in (("左", a), ("右", b)):
                    if "reason" in detail:
                        sections.append(side + "は" + _REASONS[detail["reason"]])
                    elif not detail:
                        sections.append(side + "は票の照合なし")
            elif same_id and different == ["inputs"] and a["issued"] != b["issued"] and all(
                    a[key] == b[key] for key in ("kind", "input_view", "output_view")):
                relation = "consistent_renumbering"
                sections.append("発行順と参照の対応は同じ。再採番でも条件差は保持")
            else:
                relation = "same" if same_id and a == b else "separate"
    sections.append(" → ".join(states))
    return dict(state="explained", changed=different, target_changes=target, same_id=same_id,
                conditions_equal=not different, output_equal=output_equal, verdicts=states,
                relation=relation, reasons=reasons, summary=" ｜ ".join(sections))
