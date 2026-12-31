"""Case decisions over supplied records. No storage, routing or worker actions."""
from .contracts import COMMON, EXTRAS, TICKET, count, digest, instant, require, stamp

# This state is not in any legacy SETTLED list. Even an older reader must
# wait for the current required quality ticket while actual checks are open.
VERIFYING = "verifying"
PENDING = {"queued", "offered", "deferred", "disputed", "limit", VERIFYING}
SETTLED = {"accepted", "already", "withdrawn", "clear", "superseded", "owner-closed"}


def expired(case, *, clock=stamp):
    until = case["current"].get("until")
    return bool(until and instant(clock()) >= instant(until))


def live(case, *, clock=stamp):
    return case["state"] == "open" and not expired(case, clock=clock)


def guard(case, rev, *, clock=stamp):
    require(live(case, clock=clock) and count(rev) == case["current"]["rev"], "終了・期限切れまたは版の不一致です")


def visible(case, department):
    current = case["current"]
    require(department in current["audience"], "この部門は参照範囲外です")
    result = {k: current[k] for k in COMMON + EXTRAS + ("case", "rev", "until") if k in current}
    result["facts"] = []
    for event in case["updates"]:
        if event["rev"] != current["rev"]:
            continue
        for fact in event["facts"]:
            if department in fact.get("audience", current["audience"]):
                item = {k: v for k, v in fact.items() if k != "audience"}
                item.update({k: event[k] for k in ("source", "event", "observed")})
                result["facts"].append(item)
    return result


def policy_matches(job, departments):
    spec = departments.get(job["department"])
    return bool(spec and spec["version"] == job["policy"] and spec["capability"] == job["capability"])


def fresh(case, job, departments=None):
    return (job["state"] != "replaced" and (departments is None or policy_matches(job, departments))
            and case["current"]["rev"] == job["rev"]
            and job["department"] in case["current"]["audience"]
            and digest(visible(case, job["department"])) == job["snapshot"])


def active(case, job, *, clock=stamp):
    guard(case, job["rev"], clock=clock)
    require(fresh(case, job), "根拠が更新されました。改めて取得してください")


def ticket(job):
    return {k: job[k] for k in TICKET}


def match(job, data):
    count(data["rev"])
    require(ticket(job) == {k: data[k] for k in TICKET}, "案件・版・部門・担当または受け渡し番号が一致しません")


def shown(job):
    return {**ticket(job), "state": job["state"], "round": job["round"]}


def blockers(case, departments):
    # A missing job is never counted as a successful departmental response.
    cur = case["current"]
    required = set(cur.get("required", cur["audience"]))
    unanswered = set(cur["audience"])
    open_items = []
    for key, j in case["jobs"].items():
        current = fresh(case, j, departments)
        if current and j["state"] in SETTLED:
            unanswered.discard(j["department"])
        if j["state"] in PENDING or (current and j["state"] not in SETTLED
                                     and j["department"] in required):
            open_items.append(key)
    return {"unanswered": sorted(unanswered), "required_missing": sorted(required & unanswered),
            "unresolved": open_items}
