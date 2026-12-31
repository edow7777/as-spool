"""Evidence for directed quality plans. Never infer a pass from a suggestion."""
from .adapters import _catalog
from .case_rules import VERIFYING, fresh, shown, visible
from .contracts import code, count, digest, fields, instant, many, note, require, stamp
from .observations import condition, confirm, planned_at, read_observations, single_input
from .store import save, transaction


def expected(case):
    cur = case["current"]
    return cur.get("directed") and "quality" in cur["required"]


def _context(case):
    keys = ("target", "goal", "keep", "env", "change", "request_ref", "before", "after")
    context = {k: case["current"].get(k) for k in keys}
    context.update({f["id"]: f["note"] for f in visible(case, "quality")["facts"]
                    if f["id"] in ("brief-request", "brief-assumptions", "brief-workflow")})
    return digest(context)


def activate(case, job):
    """Freeze exactly the approved, non-omitted checks including their definitions."""
    if not expected(case) or job["department"] != "quality":
        return
    selection = job["reply"]["selection"]
    master = {row["id"]: row for row in _catalog()[1]["items"]}
    checks = {k: master[k] for k in selection["ids"] if k not in selection.get("omit", {})}
    for i, text in enumerate(selection.get("custom", []), 1):
        checks["custom-" + str(i)] = {"title": text}
    require(checks, "品質の確認が必要です。対象が合わない場合は案件固有の検査を指定します")
    job["inspection"] = dict(decision=job["state"], assigned=job["worker"],
                             context=_context(case), accepted_at=stamp(),
                             checks={k: dict(title=item["title"], definition=digest(item), results=[])
                                     for k, item in checks.items()})
    job["state"] = VERIFYING


def latest(check):
    return check["results"][-1] if check["results"] else {}


def requested_ids(facts):
    return {k for f in facts if f["id"] == "brief-retest" or f["id"].startswith("brief-retest-")
            for k in f["note"].split()}


def retests(case):
    facts = visible(case, "quality")["facts"]
    signals = next(f["note"].split() for f in facts if f["id"] == "brief-signals")
    return requested_ids(facts), "prior" in signals


def retest_id(key, check):
    """The ordinal is local to one plan. The definition survives a reorder."""
    return "custom-" + _criterion_id(check) if key.startswith("custom-") else key


def _criterion_id(check):
    # A custom title can survive a revision while its acceptance condition changes.
    return (digest([check["definition"], check["criterion"]]) if "criterion" in check
            else check["definition"])


def _plan_order(check):
    """Never date an old, undated plan from the current read or a later retry."""
    if not check["results"]:
        return "pending"
    first = check["results"][0].get("at")
    if not first or not check.get("since"):
        return "unknown"
    return "late" if instant(first) < instant(check["since"]) else "planned"


def _proven(check):
    result = latest(check)
    return result.get("outcome") == "pass" and bool(result.get("proof"))


def _used_reference(case, key, check, entry):
    """Search all tickets, including stale snapshots and earlier attempts."""
    identity = retest_id(key, check)
    return any(r is not entry and r["ref"] == entry["ref"]
               for job in case["jobs"].values()
               for k, c in job.get("inspection", {}).get("checks", {}).items()
               if retest_id(k, c) == identity or c["definition"] == check["definition"]
               for r in c["results"])


def _obligations(case, required):
    """Resolve pre-upgrade custom slots only from the original, unambiguous plan."""
    if "retest_definitions" in case["current"]:
        return case["current"]["retest_definitions"]
    legacy = {k for k in required if k.startswith("custom-")}
    if not legacy:
        return {}
    requested = {e["rev"]: requested_ids(e["facts"]) for e in case["updates"] if "audience" in e}
    bindings = {}
    for key in legacy:
        rev = case["current"]["rev"] - 1
        while key in requested.get(rev, ()):
            rev -= 1
        matches = {c["definition"] for j in case["jobs"].values() if rev <= j["rev"] < case["current"]["rev"]
                   for k, c in j.get("inspection", {}).get("checks", {}).items() if k == key}
        bindings[key] = next(iter(matches)) if len(matches) == 1 else None
    return bindings


def bind_retests(previous, event, missing, departments):
    """Resolve names once, before the new plan can assign them a different meaning."""
    requested = requested_ids(event["facts"])
    if not requested:
        return {}
    catalog = {r["id"]: digest(r) for r in _catalog()[1]["items"]}
    choices = {}
    if previous:
        for job in previous["jobs"].values():
            if "inspection" not in job or not fresh(previous, job, departments):
                continue
            for key, check in job["inspection"]["checks"].items():
                for name in (key, retest_id(key, check)):
                    choices.setdefault(name, set()).add(_criterion_id(check))
    carried = _obligations(previous, missing) if missing else {}
    bound = {}
    for key in requested:
        if key in missing:
            # Empty legacy custom bindings remain unresolved. Never guess the
            # definition from a replacement plan using the same slot.
            bound[key] = carried.get(key, catalog.get(key))
            continue
        options = choices.get(key, set())
        if not options and key in catalog:
            options = {catalog[key]}
        require(len(options) == 1, "再検査の定義を一つに特定できません。前版の report の retest_id を確認してください")
        bound[key] = next(iter(options))
    return bound


def summary(case, departments):
    if not expected(case):
        return None
    current = [j for j in case["jobs"].values() if "inspection" in j and fresh(case, j, departments)]
    outcomes, remeasure, selected, fixed = [], [], set(), set()
    unplanned = 0
    context = _context(case)
    for job in current:
        inspection = job["inspection"]
        legacy = inspection["context"] != context
        for key, check in inspection["checks"].items():
            result = latest(check)
            outcome = result.get("outcome", "unknown")
            if key.startswith("custom-") and result and not check.get("criterion"):
                unplanned += 1
            # An already accepted pass can otherwise bypass measure()
            # during an upgrade. Keep history and require a fresh observation.
            if outcome == "pass" and (
                    (case["state"] == "open" and not _proven(check)) or
                    (legacy and ("reuse" in result or _used_reference(case, key, check, result)))):
                remeasure.append(dict(request=job["request"], id=key))
                outcome = "unknown"
            outcomes.append(outcome)
            selected.update((check["definition"], _criterion_id(check)))
            if not key.startswith("custom-"):
                fixed.add(key)
    counts = {o: outcomes.count(o) for o in ("pass", "fail", "unknown")}
    required, _ = retests(case)
    bound = _obligations(case, required)
    # Older fixed catalog IDs remain meaningful. Legacy custom ordinals alone
    # cannot establish that the intended check is present.
    missing = sorted(k for k in required if
                     (bound[k] not in selected if k in bound else k not in fixed))
    state = ("unplanned" if not outcomes else "failed" if counts["fail"] else
             "pending" if counts["unknown"] or missing else "verified")
    summary = dict(state=state, counts=counts, missing_retests=missing, remeasure=remeasure)
    if unplanned:
        summary["unplanned_results"] = unplanned
    return summary


def hold_stale(case, pending, departments):
    """An update cannot turn an invalid saved pass into a settled old ticket."""
    for item in pending:
        job = case["jobs"][item["request"]]
        if not fresh(case, job, departments):
            job["state"] = VERIFYING
            job["inspection"].setdefault("remeasure", []).append(item["id"])
            case["bound_evidence"] = True


def _observation_details(key, check):
    info = {}
    if key.startswith("custom-") or "since" in check:
        info["plan_order"] = ("unregistered" if key.startswith("custom-") and "criterion" not in check
                              else _plan_order(check))
    method = latest(check).get("proof", {}).get("method")
    if method in ("manual", "test"):
        info["evidence_source"] = "手動観測" if method == "manual" else "申告された試験出力"
    return info


def describe(job):
    inspection = job["inspection"]
    return dict(assigned=inspection["assigned"], decision=inspection["decision"], snapshot=job["snapshot"],
                checks=[dict(id=k, retest_id=retest_id(k, c), title=c["title"], attempts=len(c["results"]),
                             by=c.get("by", inspection["assigned"]), criterion=condition(k, c),
                             method=c.get("method"), since=planned_at(job, c),
                             result=latest(c) or {"outcome": "unknown"}, **_observation_details(k, c))
                        for k, c in inspection["checks"].items()])


def dependencies(case, ids):
    facts = {f["id"]: f for f in visible(case, "quality")["facts"] if f["kind"] == "observed"}
    many(ids, facts)
    # The same independently observed input may be restated on a later revision.
    # Both identity and value must match, not just an unchanged file name.
    return digest([{k: facts[i][k] for k in ("id", "kind", "ref", "note", "source")} for i in sorted(ids)])


def _unique_check(checks, identity):
    """Resolve the stable ID on one ticket. A missing or ambiguous match proves nothing."""
    matches = [(key, item) for key, item in checks.items() if retest_id(key, item) == identity]
    return matches[0] if len(matches) == 1 else (None, None)


def reuse_options(case, job):
    """Parent-only preview. Reading it neither writes a result nor reserves the old proof."""
    choices = []
    for key, check in job["inspection"]["checks"].items():
        if check["results"] or (key.startswith("custom-") and "criterion" not in check):
            continue
        for old in case["jobs"].values():
            if old["rev"] != job["rev"] - 1 or "inspection" not in old:
                continue
            source_key, same = _unique_check(old["inspection"]["checks"], retest_id(key, check))
            prior = latest(same) if same else {}
            if not prior.get("depends") or not prior.get("proof"):
                continue
            row = dict(id=key, reuse=old["request"], ref=prior["ref"], by=prior["by"],
                       depends=prior["depends"], outcome="pass")
            try:
                validate_reuse(case, job, dict(row, inputs=dependencies(case, row["depends"])), check)
            except ValueError:
                continue
            choices.append(dict(id=key, source_id=source_key, request=old["request"], ref=prior["ref"]))
    return choices


def validate_reuse(case, job, entry, check):
    """Require an explicit link to an unchanged check and its observed dependencies."""
    affected, prior_concern = retests(case)
    bound = _obligations(case, affected)
    require(check["definition"] not in bound.values() and _criterion_id(check) not in bound.values()
            and entry["id"] not in (affected - bound.keys())
            and (not prior_concern or affected),
            "旧懸念に触れる検査は再実施します。範囲が不明なら全項目が対象です")
    old = case["jobs"].get(code(entry["reuse"]))
    require(old and old["department"] == "quality" and old["rev"] == job["rev"] - 1
            and old["policy"] == job["policy"] and old["capability"] == job["capability"]
            and "inspection" in old, "直前の版で実施した同じ案件の品質確認を指定します")
    key = entry["id"]
    identity = retest_id(key, check)
    source_key, same = _unique_check(old["inspection"]["checks"], identity)
    current_key, _ = _unique_check(job["inspection"]["checks"], identity)
    require(same and current_key == key and same["definition"] == check["definition"]
            and old["inspection"]["context"] == job["inspection"]["context"] == _context(case)
            and _criterion_id(same) == _criterion_id(check), "検査条件の変更後や対応が不明な場合は再確認が必要です")
    require((not key.startswith("custom-") or
             ("criterion" in check and "criterion" in same and _plan_order(same) == "planned"))
            and _plan_order(same) != "late" and source_key not in old["inspection"].get("remeasure", ()),
            "根拠が古いか、元の合格条件が実測より前に確認できません")
    prior = latest(same)
    require("reuse" not in prior, "再利用した判定は次版の実測として扱えません")
    require(_proven(same) and entry["by"] == prior["by"]
            and ("by" not in check or entry["by"] == check["by"])
            and (not check.get("method") or check["method"] == prior["proof"]["method"]),
            "再利用には照合済みの観測と元の実測者・同じ検査方法が必要です")
    for other in case["jobs"].values():
        if other["state"] != VERIFYING or other["rev"] >= job["rev"]:
            continue
        for k, other_check in other["inspection"]["checks"].items():
            if (retest_id(k, other_check) == retest_id(entry["id"], check)
                    or other_check["definition"] == check["definition"]):
                require(k not in other["inspection"].get("remeasure", ()) and
                        _proven(other_check),
                        "別担当または旧版の同じ検査が未解決です。現版で実測してください")
    require(entry["outcome"] == prior.get("outcome") == "pass" and prior.get("inputs")
            and not check["results"] and entry["ref"] == prior["ref"]
            and entry.get("inputs") == prior["inputs"], "適合した検査の根拠と不変の条件が必要です")
    # Do not reuse a superseded snapshot, even after the same text reappears.
    previous = [e for e in case["updates"] if e["rev"] == old["rev"]]
    snapshot = visible({"current": previous[0], "updates": previous}, "quality")
    require(digest(snapshot) == old["snapshot"], "旧版の根拠が更新されています。再検査してください")
    return prior["proof"]


def reconcile_checks(old, new, exceptions):
    """A different, green check cannot silently clear a prior failed check."""
    require("inspection" in new, "現版での品質確認が必要です")
    now = new["inspection"]["checks"]
    require(all(_proven(c) for c in now.values()), "現版の確認が未完了です")
    missing = {}
    for key, check in old["inspection"]["checks"].items():
        if key not in old["inspection"].get("remeasure", ()) and _proven(check):
            continue
        # A title alone cannot establish the original custom pass condition.
        if key.startswith("custom-") and "criterion" not in check:
            missing[key] = check
            continue
        identity = retest_id(key, check)
        original_key, _ = _unique_check(old["inspection"]["checks"], identity)
        _, match = _unique_check(now, identity)
        if (original_key != key or match is None or match["definition"] != check["definition"]
                or _criterion_id(match) != _criterion_id(check)):
            missing[key] = check
        else:
            require("reuse" not in latest(match), "旧懸念の解消には現版の実測が必要です")
    if type(exceptions) is dict and missing.keys() - exceptions.keys():
        outstanding = ", ".join(sorted(missing.keys() - exceptions.keys()))
        raise ValueError("旧検査の再実測か、代替・対象外にした理由が必要です: " + outstanding)
    fields(exceptions, tuple(missing))
    for entry in exceptions.values():
        fields(entry, ("reason",), ("replacement",))
        note(entry["reason"])
        if "replacement" in entry:
            replacement = now.get(code(entry["replacement"]))
            require(replacement and "reuse" not in latest(replacement), "代替検査の現版での実測が必要です")


def _rows(board, packet):
    fields(packet, ("space", "case", "rev", "request", "entries"))
    require(board.scope and packet["space"] == board.scope.space and packet["case"] == board.scope.case,
            "品質確認の発行元と案件を照合してください")
    rows = packet["entries"]
    require(type(rows) is list and 0 < len(rows) <= 128, "検査結果を1～128件指定します")
    return rows


def _approved(board, con, packet):
    case, job = board._job(con, packet["request"])
    board._active(case, job)
    board._policy(job)
    require(count(packet["rev"]) == job["rev"] and "inspection" in job
            and job["state"] in (VERIFYING, "accepted", "already", "clear"),
            "現版で受理した品質確認の番号が必要です")
    return case, job


def expect(board, packet):
    """Register a custom pass condition or a delegated observer before they measure."""
    with transaction(board.path) as con:
        return _expect(board, con, packet)


def _expect(board, con, packet):
    rows = _rows(board, packet)
    case, job = _approved(board, con, packet)
    checks = job["inspection"]["checks"]
    seen, written = set(), []
    for row in rows:
        fields(row, ("id", "by"), ("criterion", "method"))
        key = code(row["id"])
        require(key not in seen and key in checks, "受理済みの検査を一つずつ指定します")
        seen.add(key)
        check = checks[key]
        spec = dict(by=code(row["by"]))
        if key.startswith("custom-"):
            spec["criterion"] = note(row.get("criterion"))
            require(spec["criterion"].strip() != check["title"].strip(),
                    "検査名とは別に、どの結果なら合格かを指定します")
        else:
            require("criterion" not in row, "標準の検査条件は変更できません")
        if "method" in row:
            require(row["method"] in ("manual", "test"), "方法は manual または test です")
            spec["method"] = row["method"]
        if key.startswith("custom-") and "criterion" not in check:
            require(not check["results"], "条件未登録の結果があります。次版で事前登録し再測定してください")
        if "since" in check:
            require({k: check[k] for k in ("by", "method", "criterion") if k in check} == spec,
                    "登録済みの条件を変える場合は新しい検査票が必要です")
            continue
        require(not check["results"],
                "結果を記録した検査は初登録できません。次版で条件を確定し、再実測後に旧票と照合します")
        check.update(spec, since=stamp())
        written.append(key)
    if written:
        save(con, case, "expect", job["request"], checks=written)
    return {**shown(job), "recorded": written, "inspection": describe(job)}


def accept_plan(board, con, request, packet):
    """Use the same receipt checks as expect, inside the decision's transaction."""
    require(type(packet) is dict and packet.get("request") == request,
            "受理する票と条件を登録する票が違います")
    saved = _expect(board, con, packet)
    inspection = saved.pop("inspection")
    checks = inspection["checks"]
    entries = []
    for item in checks:
        draft = dict(id=item["id"], by=item["by"], criterion=item["criterion"], method=item["method"],
                     observed=None, outcome=None, ref=None, note=None)
        if item["method"] == "test":
            draft.update(artifact=None, sha256=None, exit_code=None)
        entries.append(draft)
    saved["observation"] = dict(space=board.scope.space, case=board.scope.case, request=request,
                                rev=packet["rev"], snapshot=inspection["snapshot"], entries=entries)
    return saved


def measure(board, packet=None, *, evidence=None, from_observation=None):
    """Commit a bounded batch in the same transaction as freshness and receipt checks."""
    if from_observation is not None:
        require(packet is None and evidence is None, "観測記録と従来の入力を併用できません")
        packet, snapshot, negatives, observations = single_input(from_observation)
    else:
        observations = None
    rows = _rows(board, packet)
    if observations is None:
        observations = read_observations(evidence, packet)
    with transaction(board.path) as con:
        case, job = _approved(board, con, packet)
        inspection = job["inspection"]
        if from_observation is not None:
            require(snapshot == job["snapshot"], "観測記録の対象が更新されています")
        seen = set()
        written = []
        for row in rows:
            fields(row, ("id", "outcome", "by", "ref", "note"), ("depends", "reuse", "after"))
            key = code(row["id"])
            require(key not in seen and key in inspection["checks"], "未選定・除外済み・重複した検査です")
            seen.add(key)
            check = inspection["checks"][key]
            if from_observation is not None and key in negatives:
                original = negatives[key]
                require(original.get("criterion", condition(key, check)) == condition(key, check)
                        and original.get("method", check.get("method")) == check.get("method"),
                        "観測の条件や方法が登録と一致しません")
            observer = code(row["by"])
            if "reuse" not in row or "by" in check:
                require(observer == check.get("by", inspection["assigned"]),
                        "実測者が違います。担当を分ける場合は expect で先に指定してください")
            code(row["ref"])
            note(row["note"])
            require(row["outcome"] in ("pass", "fail", "unknown"), "判定は pass、fail、unknown です")
            entry = dict(row)
            if "depends" in row:
                entry["inputs"] = dependencies(case, row["depends"])
            last = latest(check)
            if entry["outcome"] == "pass" and "reuse" not in row:
                require(_plan_order(check) != "late", "初回の結果より後に登録された条件です。次版で再検査します")
                entry["proof"] = confirm(job, check, entry, observations.pop(key, None))
            token = digest(entry)
            if token == last.get("token") and (entry["outcome"] != "pass" or _proven(check)):
                continue
            require(("after" not in row and not last) or
                    (last and row.get("after") == last["token"] and row["ref"] != last["ref"]),
                    "再検査には直近の token を after として指定し、新しい観測の根拠番号を付けます")
            if "reuse" in row:
                entry["proof"] = validate_reuse(case, job, entry, check)
            else:
                if last and "proof" in entry:
                    require(instant(entry["proof"]["observed"]) >= instant(last["at"]),
                            "再検査には直近の判定以降の観測が必要です")
                # A new ticket or an intervening failure does not make an old
                # observation fresh. Exact retries were handled before this test.
                require(not _used_reference(case, key, check, entry),
                        "同じ検査で使用済みの根拠番号です。再利用の条件を照合するか、新しい実測の番号を指定してください")
            if entry["outcome"] != "pass" and "since" not in check:
                # Freeze the already assigned observer, never invent a pass condition.
                # A reader can also honour this existing expect binding after rollback.
                since = planned_at(job, check)
                if since:
                    check.update(by=observer, since=since)
            check["results"].append(dict(at=stamp(), token=token, **entry))
            written.append(key)
        require(not observations, "対応する新規合格がない観測が含まれています")
        if written:
            passed = all(_proven(c) for c in inspection["checks"].values())
            job["state"] = inspection["decision"] if passed else VERIFYING
            save(con, case, "measure", job["request"], checks=written)
        return {**shown(job), "recorded": written, "verification": summary(case, board.depts),
                "inspection": describe(job)}
