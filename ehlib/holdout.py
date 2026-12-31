"""Keep the sample intact. Reserve only previously unseen families for evaluation."""
from collections import Counter, defaultdict

from .contracts import code, digest, fields, require
from .sampling import sample


_KEY = ("space", "case", "rev")


def holdout(data):
    fields(data, ("seed", "cases"), ("ordinary",))
    rows = data["cases"]
    require(type(rows) is list and len(rows) <= 512, "評価用の由来表は512行以内で指定してください")
    plain = []
    for row in rows:
        fields(row, _KEY + ("event",), ("origins", "exposure"))
        plain.append({k: row[k] for k in (*_KEY, "event")})
    # Selection ignores both origin and exposure. Link through the entire population,
    # including revisions and ordinary rows that did not happen to be drawn.
    draw = sample(dict(data, cases=plain))
    parent, by_origin = {}, {}
    events, origins, exposure = defaultdict(set), defaultdict(set), defaultdict(set)

    def root(case):
        while case != parent[case]:
            parent[case] = parent[parent[case]]
            case = parent[case]
        return case

    for row in rows:
        key = tuple(row[k] for k in _KEY)
        case = key[:2]
        parent.setdefault(case, case)
        sources = row.get("origins", [])
        seen = row.get("exposure", "unknown")
        require(type(sources) is list and len(sources) <= 32 and seen in ("used", "unseen", "unknown"),
                "一次事例の仮名と使用状況を確認してください")
        events[key].add(row["event"])
        exposure[key].add(seen)
        if not sources:
            exposure[key].add("unknown")
        for source in sources:
            origins[key].add(code(source))
            other = by_origin.setdefault(source, case)
            a, b = root(case), root(other)
            parent[max(a, b)] = min(a, b)

    grouped, status = defaultdict(list), defaultdict(set)
    for key in sorted(events):
        group = root(key[:2])
        grouped[group].append([key, sorted(origins[key]), sorted(exposure[key]), sorted(events[key])])
        status[group].update(exposure[key])
    ids = {group: digest(members) for group, members in grouped.items()}
    counts, strata, eligible = Counter(), defaultdict(set), defaultdict(list)
    selected = []
    for row in draw.pop("selected"):
        key = tuple(row[k] for k in _KEY)
        group = root(key[:2])
        if "used" in exposure[key]:
            role = "discovery"
        elif "used" in status[group]:
            role = "related"
        elif "unknown" in status[group]:
            role = "unknown"
        else:
            role = "evaluation"
        labels = sorted(events[key] - {"ordinary"}) or ["ordinary"]
        entry = dict(row, group=ids[group], role=role, strata=labels)
        selected.append(entry)
        counts[role] += 1
        if role == "evaluation":
            eligible[entry["group"]].append(entry)
            for name in labels:
                strata[name].add(entry["group"])

    # The representative and order are fixed without looking at outcomes. A family
    # represented in more than one stratum still contributes only one pair.
    def rank(row):
        return digest([data["seed"], row["group"], *[row[k] for k in _KEY]])

    evaluation = sorted((min(items, key=rank) for items in eligible.values()), key=rank)
    cohort = digest([data["seed"], data.get("ordinary", 1), sorted(ids.values()), selected])
    used = {ids[g] for g in grouped if "used" in status[g]}
    related = {r["group"] for r in selected if r["role"] == "related"}
    unknown = {r["group"] for r in selected if r["role"] == "unknown"}
    return dict(draw, selected=selected, cohort=cohort, evaluation=evaluation,
                evaluation_groups=len(eligible), by_stratum={k: len(v) for k, v in sorted(strata.items())},
                overlap_groups=len(used.intersection(eligible)), related_groups=len(related),
                unknown_groups=len(unknown),
                counts={k: counts[k] for k in ("discovery", "related", "unknown", "evaluation")})
