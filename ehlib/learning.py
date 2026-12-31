"""Local, candidate-only improvement notes. Deliberately no promotion operation."""
from collections import Counter

from .case_rules import fresh, match, visible
from .contracts import TICKET, fields, code, note, require, digest, pack, unpack, stamp
from .store import find, save, transaction


def _influence(evidence, facts, job):
    route = evidence.get("influence", "unknown")
    decision = evidence.get("decision", "unknown")
    require(route in ("direct", "compromise", "alternative", "reconsider", "unknown"),
            "助言が判断に作用した経路を確認してください")
    require(decision in ("open", "decided", "outside", "unknown"),
            "助言を受けた時点の適用条件と決定状況を確認してください")
    if route == "unknown":
        require("influence_ref" not in evidence, "経路が不明な場合は根拠の限界を理由に記してください")
        return
    require(decision == "open" and job["state"] != "already",
            "適用条件を満たし、助言時に未決定だったことを確認してください")
    ref = code(evidence.get("influence_ref"))
    require(ref != evidence["ref"] and any(
        f["ref"] == ref and f["kind"] in ("observed", "reported") for f in facts),
        "助言とは別に、同じ版で公開された判断経緯の観測か報告が必要です")


def _same(previous, record):
    # Older rows omit both optional classifications. Never rewrite them on read.
    return (all(previous.get(k) == record.get(k) for k in
                ("origin", "effect", "reason", "change_ref"))
            and all(k not in record or previous.get(k, "unknown") == record[k]
                    for k in ("influence", "decision", "influence_ref")))


def _supplement(latest, record):
    """Preserve established findings when only the other axis becomes known."""
    require(record["origin"] == latest["origin"], "同じ介入の出典を変えられません")
    for key in ("decision", "influence", "influence_ref"):
        if key in latest:
            record.setdefault(key, latest[key])
            require((latest[key] == "unknown" and key != "influence_ref") or record[key] == latest[key],
                    "既に記録した決定状況や経路を変更できません")
    new_route = latest.get("influence", "unknown") == "unknown" and record.get("influence", "unknown") != "unknown"
    new_effect = latest["effect"] == "unknown" and record["effect"] != "unknown" and "change_ref" in record
    same_effect = (record["effect"], record.get("change_ref")) == (latest["effect"], latest.get("change_ref"))
    excluded = latest.get("decision", "unknown") == "unknown" and record.get("decision") in ("decided", "outside")
    require(new_effect or ((new_route or excluded) and same_effect), "追補には未確認だった経路か成果の根拠が必要です")


def _expected(case):
    # The original candidate and every supplement have a journal entry,
    # including on versions that predate separate history checkpoints.
    return Counter((step["candidate"], step["action"]) for step in case["history"]
                   if step["action"] in ("candidate", "follow-up"))


def _check_evidence(expected, atom_id, item):
    facts = item["evidence"]
    require(item["id"] == atom_id == digest(item["atom"]) and item["state"] == "candidate"
            and len(facts) == expected[(atom_id, "candidate")]
            and sum(len(f.get("follow_up", [])) for f in facts) == expected[(atom_id, "follow-up")],
            "候補・追補と案件履歴が一致しません。記録を復旧してください")


def learn(board, data):
    fields(data, TICKET + ("atom", "evidence"))
    atom, evidence = data["atom"], data["evidence"]
    fields(atom, ("signal", "condition", "check", "counterexample", "timing"))
    fields(evidence, ("ref", "origin", "effect", "reason"),
           ("change_ref", "influence", "influence_ref", "decision"))
    for text in atom.values():
        note(text, 300)
    require(atom["timing"] in ("now", "later"), "介入の時期を指定してください")
    code(evidence["ref"])
    note(evidence["reason"])
    require(evidence["origin"] in ("owner", "next-turn", "department", "alternative", "new-wish"),
            "介入・大きな方針転換・別案・新しい希望を分けてください")
    require(evidence["effect"] in ("changed", "unknown", "no-change", "extra-work", "harm"),
            "成果への寄与を選んでください")
    if evidence["effect"] in ("changed", "extra-work", "harm") or "change_ref" in evidence:
        code(evidence.get("change_ref"))
    atom_id = digest(atom)
    store_id = (board.scope.key(board.scope.case) + ":" if board.scope else "") + atom_id
    with transaction(board.path) as con:
        case, job = board._job(con, data["request"])
        require(case["state"] in ("open", "complete") and fresh(case, job, board.depts),
                "棚卸し対象の版と受付状態を確認してください")
        require(not board._expired(case), "参照期限が切れています")
        board._policy(job)
        match(job, data)
        require(job["capability"] == "candidate" and job["state"] in ("offered", "accepted", "already", "clear"),
                "棚卸し部門が公開した案を使ってください")
        facts = visible(case, job["department"])["facts"]
        _influence(evidence, facts, job)
        refs = {f["ref"] for f in facts}
        require(evidence["ref"] in refs and evidence.get("change_ref", evidence["ref"]) in refs,
                "棚卸し部門が参照可能な根拠番号を指定してください")
        if "change_ref" in evidence:
            require(any(f["ref"] == evidence["change_ref"] and f["kind"] in ("observed", "reported")
                        for f in facts), "変更の根拠に推測や未確認の項目は使えません")
        row = con.execute("SELECT data FROM lessons WHERE id=?", (store_id,)).fetchone()
        item = unpack(row[0]) if row else dict(id=atom_id, state="candidate", atom=atom, evidence=[])
        if board.scope:
            _check_evidence(_expected(case), atom_id, item)
        record = dict(case=job["case"], rev=job["rev"], **evidence)
        key = ("case", "rev", "ref")
        for prior in item["evidence"]:
            if all(record[k] == prior[k] for k in key):
                latest = prior.get("follow_up", [prior])[-1]
                history = [prior, *prior.get("follow_up", [])]
                if any(_same(previous, record) for previous in history):
                    return dict(id=atom_id, duplicate=True, state="candidate")
                _supplement(latest, record)
                _influence(record, facts, job)
                prior.setdefault("follow_up", []).append(dict(at=stamp(), request=job["request"], **record))
                con.execute("UPDATE lessons SET data=? WHERE id=?", (pack(item), store_id))
                save(con, case, "follow-up", job["request"], candidate=atom_id)
                return dict(id=atom_id, duplicate=False, state="candidate", follow_up=True)
        item["evidence"].append(dict(at=stamp(), request=job["request"], **record))
        con.execute("INSERT INTO lessons VALUES(?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data",
                    (store_id, pack(item)))
        save(con, case, "candidate", job["request"], candidate=atom_id)
        return dict(id=atom_id, duplicate=False, state="candidate")


def _exclude_already(record, already):
    """Project the current verdict onto a decoded copy, including inherited routes."""
    excluded_by = None
    for entry in (record, *record.get("follow_up", [])):
        if entry.get("influence", "unknown") == "unknown":
            continue
        if excluded_by is None and (entry["rev"], entry.get("request")) in already:
            excluded_by = entry["request"]
        if excluded_by is not None:
            entry["excluded_influence"] = dict(reason="already", request=excluded_by,
                                               influence=entry["influence"],
                                               influence_ref=entry.pop("influence_ref"))
            entry["influence"] = "unknown"


def candidates(board, with_evidence=False):
    with transaction(board.path, write=False) as con:
        records = []
        allowed = {}
        already = {}
        def remember(case_id, case):
            allowed[case_id] = (case["state"] in ("open", "complete") and not board._expired(case)
                                and "evolution" in case["current"]["audience"])
            if with_evidence and allowed[case_id]:
                already[case_id] = {(j["rev"], key) for key, j in case["jobs"].items()
                                    if j["state"] == "already"}

        if board.scope:
            case_id = board.scope.case
            case = find(con, case_id, optional=True, scope=board.scope)
            if not case:
                return []
            remember(case_id, case)
            if not allowed[case_id]:
                return []
            expected = _expected(case)
            pending = {key for key, _ in expected}
        def visible_record(record):
            key = record["case"]
            if key not in allowed:
                remember(key, find(con, key, scope=board.scope))
            if with_evidence and allowed[key]:
                _exclude_already(record, already[key])
            return allowed[key]
        cursor = (con.execute("SELECT data, id FROM lessons WHERE id GLOB ? ORDER BY id",
                               (board.scope.key(board.scope.case) + ":*",))
                   if board.scope else con.execute("SELECT data FROM lessons WHERE id NOT GLOB '@*' ORDER BY id"))
        for row in cursor:
            item = unpack(row[0])
            if board.scope:
                atom_id = row[1].rsplit(":", 1)[-1]
                require(atom_id in pending, "案件履歴にない候補です")
                _check_evidence(expected, atom_id, item)
                pending.remove(atom_id)
            item["evidence"] = [e for e in item["evidence"] if visible_record(e)]
            if not item["evidence"]:
                continue
            item["count"] = len(item["evidence"])
            if not with_evidence:
                del item["evidence"]
            records.append(item)
        require(not board.scope or not pending, "案件履歴に対応する候補がありません。復旧してください")
        return records
