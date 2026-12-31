"""Select local advice from explicit risks. Never start a model or grant authority."""
from .case_rules import blockers
from .contracts import fields, many, note, require, code, EVENT, COMMON, EXTRAS

# The parent describes observations; no guesses from length or keywords.
SIGNALS = {
    "gap": "判断を変える情報が足りず、過去の知見が役立つ",
    "checks": "複数の失敗を分けて確認する",
    "options": "手段を比較すると作業が変わる",
    "lesson": "介入または大幅な方針転換を振り返る",
    "rework": "不確かな方針を外すと手戻りが大きい",
    "hidden": "誤りが合格に見えやすい",
    "conflict": "重要な根拠や条件が矛盾している",
    "experience": "実際の使いやすさなどの検査方法が定まらない",
    "prior": "前件の懸念に触れる変更や見落としの指摘がある",
    "audit": "本人が監査を指定した",
}
REVIEW = frozenset(("rework", "hidden", "conflict", "experience", "prior", "audit"))
TASKS = {
    "knowledge": "原依頼・推定・手順・節目に照らして既存知見を再探索。条件と反例を確認",
    "quality": "維持条件から検査を選ぶ。受領と別に担当と実測の根拠を記録",
    "audit": "独立案を先に確定。介入知見を手順と節目の両面で再選定し、即時と保留を分ける",
    "explore": "現行案と小さく試せる別案を比較。既存知見にない提案も扱う",
    "evolution": "介入の経路と成果を別に扱う。候補を自動採用しない",
}


def plan(signals):
    """Dry run. A trivial request has no work to register."""
    many(signals, SIGNALS, empty=True)
    selected = set(signals)
    review = bool(selected & REVIEW)
    roles = []
    if "gap" in selected:
        roles.append("knowledge")
    if review or "checks" in selected:
        roles.append("quality")
    if review:
        roles.append("audit")
    if selected & {"options", "rework"}:
        roles.append("explore")
    if "lesson" in selected:
        roles.append("evolution")
    return dict(level="high" if review else "focused" if roles else "simple",
                reasons={k: SIGNALS[k] for k in sorted(selected)},
                departments={k: TASKS[k] for k in roles},
                required=roles, independent=[r for r in roles if r in ("quality", "audit")],
                intervention=["workflow", "roadmap"] if review else [],
                authority="local-advice-only", external=False,
                next="条件を共有して必要な担当だけに依頼" if roles else "直接処理。受け渡しの登録は不要")


def direct(board, data):
    """Bind the selected departments to a scoped publication. No external dispatch."""
    require(board.scope, "direct には --scope が必要です")
    fields(data, tuple(k for k in EVENT if k != "facts") + COMMON +
           ("space", "signals", "request", "assumptions", "workflow", "roadmap"),
           EXTRAS + ("facts", "until", "contributors", "reduced_because", "retest", "retire_retests",
                     "independent", "sources"))
    require(data["space"] == board.scope.space, "発行元と対象の space が一致しません")
    route = plan(data["signals"])
    require(route["required"], "単独で終わる作業です。担当が必要な条件を確認してください")
    code(data["request_ref"])
    event = {k: data[k] for k in EVENT + COMMON + EXTRAS + ("until", "contributors")
             if k in data and k != "facts"}
    event["audience"] = route["required"].copy()
    event["required"] = route["required"].copy()
    # Ordinary facts keep old readers and ticket fingerprints compatible.
    facts = [dict(id="brief-" + key, ref=data["request_ref"], kind=kind, note=note(data[key]))
             for key, kind in (("request", "reported"), ("assumptions", "interpretation"),
                               ("workflow", "interpretation"), ("roadmap", "interpretation"))]
    facts.append(dict(id="brief-signals", ref=data["request_ref"], kind="interpretation",
                      note=" ".join(sorted(data["signals"]))))
    if "independent" in data:
        many(data["independent"], route["required"], empty=True)
        # This can add an independent reviewer, never opt quality or audit out.
        extras = sorted(set(data["independent"]) - set(route["independent"]))
        if extras:
            route["independent"].extend(extras)
            facts.append(dict(id="brief-independent", ref=data["request_ref"], kind="interpretation",
                              note=" ".join(extras)))
    if "reduced_because" in data:
        facts.append(dict(id="brief-reduction", ref=data["request_ref"], kind="interpretation",
                          note=note(data["reduced_because"])))
    if "retest" in data:
        keys = data["retest"]
        require("quality" in route["required"] and isinstance(keys, list) and 0 < len(keys) <= 128
                and all(code(k) for k in keys) and len(keys) == len(set(keys)),
                "再検査は品質担当の対象番号を重複なく指定してください")
        # Keep each fact within the normal text limit, including up to 128
        # definition-based IDs. Preserve single-fact snapshots when possible.
        chunks = [""]
        for key in sorted(keys):
            if len(chunks[-1]) + 1 + len(key) > 1200:
                chunks.append("")
            chunks[-1] = (chunks[-1] + " " + key).lstrip()
        for i, chunk in enumerate(chunks):
            facts.append(dict(id="brief-retest" if not i else f"brief-retest-{i}",
                              ref=data["request_ref"], kind="interpretation",
                              note=note(chunk), audience=["quality"]))
    if "retire_retests" in data:
        retired = data["retire_retests"]
        require("quality" in route["required"] and data["rev"] != 1 and type(retired) is dict
                and 0 < len(retired) <= 128, "現版の品質確認から外す旧再検査ごとの理由が必要です")
        for i, (key, reason) in enumerate(sorted(retired.items())):
            facts.append(dict(id=f"brief-retire-{i}", ref=code(key), kind="interpretation",
                              note=note(reason), audience=["quality"]))
    extra = data.get("facts", [])
    require(isinstance(extra, list) and all(isinstance(f, dict)
            and not code(f.get("id")).startswith("brief-") for f in extra),
            "追加の根拠は配列で指定し、予約された brief- 以外の番号を使います")
    event["facts"] = facts + extra
    if "sources" in data:
        event["sources"] = data["sources"]
    result = board.publish(event, directed=True)
    return dict(**result, space=board.scope.space, plan=route)


def review_change(previous, event, directed, departments, prior):
    """Never abandon unfinished work by downgrading a revision."""
    from .verification import bind_retests, requested_ids
    if not previous:
        return bind_retests(None, event, set(), departments) if directed else {}
    require(not previous["current"].get("directed") or directed,
            "この案件の改版には direct を使ってください")
    if not directed:
        return {}
    needed = set(previous["current"].get("required", previous["current"]["audience"]))
    removed = needed - set(event["required"])
    missing = set(prior["missing_retests"]) if prior else set()
    retained = requested_ids(event["facts"])
    retired = {f["ref"] for f in event["facts"] if f["id"].startswith("brief-retire-")}
    require(missing - retained == retired,
            "未選定の再検査を retest に引き継ぐか、対象外になった番号ごとの理由を retire_retests に指定します")
    if removed:
        require(any(f["id"] == "brief-reduction" for f in event["facts"]),
                "担当を減らす場合は reduced_because に変更理由を記録します")
        if "quality" in removed and prior:
            require(prior["state"] == "verified",
                    "品質担当を外す前に当該版の確認を完了してください")
        unsettled = blockers(previous, departments)
        busy = {previous["jobs"][key]["department"] for key in unsettled["unresolved"]}
        require(not (removed & (busy | set(unsettled["required_missing"]))),
                "未回答・未検査・未解決の担当を外せません")
    return bind_retests(previous, event, missing, departments)


def route_of(case):
    if not case["current"].get("directed"):
        return None
    rev = case["current"]["rev"]
    first = next(e for e in case["updates"] if e["rev"] == rev)
    flags = next(f["note"] for f in first["facts"] if f["id"] == "brief-signals")
    route = plan(flags.split())
    for fact in first["facts"]:
        if fact["id"] == "brief-independent":
            route["independent"].extend(fact["note"].split())
    return route


def premises_view(view):
    """Limit the first view to the task, without suggested means or other people's answers."""
    keys = ("case", "project", "rev", "request_ref", "target", "goal", "keep", "env", "until")
    return {**{k: view[k] for k in keys if k in view},
            "facts": [{k: f[k] for k in ("id", "ref", "kind", "note")}
                      for f in view["facts"] if f["id"] in ("brief-request", "brief-assumptions")]}


def independence(job):
    """Distribution evidence and the worker's own statement are different signals."""
    draft = job.get("draft", {})
    prior = draft.get("prior", "unknown")
    ordered = job.get("draft_before_workflow") is True
    earlier = job.get("earlier_full")  # Absence on legacy tickets is not a negative observation.
    if "urgent" in job.get("reply", {}):
        reason = "urgent"
    elif not ordered:
        reason = "order_unverified"
    elif earlier is not False:
        reason = "previously_issued" if earlier else "history_unknown"
    elif prior != "unseen":
        reason = "prior_" + prior
    else:
        reason = "eligible"
    return dict(eligible=reason == "eligible", reason=reason, prior=prior,
                draft_before_workflow=ordered, earlier_full=earlier)


def reduce_view(case, packet, prior):
    """Keep current invariant fields; never disclose a now-hidden fact or another role's answer."""
    view = packet["view"]
    previous = {}
    for event in case["updates"]:
        if event["rev"] != prior["rev"]:
            continue
        for fact in event["facts"]:
            if fact["id"] in prior["seen"]:
                previous[fact["id"]] = {k: v for k, v in fact.items() if k != "audience"}
                previous[fact["id"]]["source"] = event["source"]
    reset = bool(previous.keys() - {f["id"] for f in view["facts"]})
    if not reset:
        view["facts"] = [f for f in view["facts"] if previous.get(f["id"]) !=
                         {k: v for k, v in f.items() if k not in ("event", "observed")}]
    packet["delta"] = dict(from_rev=prior["rev"], baseline=prior["snapshot"],
                           reset=reset, current_count=len(view["facts"]))
