"""Predeclared, paired development comparisons. No field-effect or adoption inference."""
from .contracts import code, count, fields, note, require


WORK = ("calls", "documents", "inspect", "setup", "reopen", "returns", "interventions", "rejections")
_TARGETS = ("calls", "documents")
_ARMS = {"A": "baseline", "B": "candidate"}


def validate_plan(plan):
    require(plan["schema"] == "study-2", "未対応の試行形式です")
    fields(plan["minimum"], _TARGETS)
    for minimum in plan["minimum"].values():
        require(count(minimum) <= 1_000_000, "削減幅が測定範囲を超えています")
    note(plan["exclusions"], 300)
    pairs = plan["pairs"]
    require(len(pairs) == 2, "新方式は未見の2群で比較してください")
    for pair in pairs:
        fields(pair, ("group", "conditions", "order", "expected"))
        expected = pair["expected"]
        require(type(expected) is dict and len(expected) <= 8
                and all(code(k) and v in ("pass", "stop") for k, v in expected.items()),
                "群ごとに最大8件の期待IDと期待判定を指定してください")
    require([p["order"] for p in pairs] in (["AB", "BA"], ["BA", "AB"]),
            "基準先行と候補先行を一群ずつ指定してください")
    return {p["group"]: p["expected"] for p in pairs if type(p["group"]) is str}


def arms(pair):
    return [_ARMS[key] for key in pair["order"]]


def validate_actual(item, expectations):
    actual = item.get("actual", {})
    require(type(actual) is dict and actual.keys() <= expectations.get(item["group"], {}).keys()
            and all(v in ("pass", "stop", "unknown") for v in actual.values()),
            "計画内の期待IDに対する観測判定を確認してください")


def costs(item):
    work = item.get("work", {})
    if (type(work) is not dict or not work.keys() <= set(WORK)
            or not all(v is None or type(v) is int and 0 <= v <= 1_000_000 for v in work.values())):
        return None
    return {k: work.get(k) for k in WORK}


def accumulate(work, effort):
    for key, value in effort.items():
        old = work.get(key, 0)
        work[key] = None if old is None or value is None else old + value


def _score(expected, actual):
    score = dict(expected=len(expected), normal=0, defects=0, correct=0, false_stops=0, misses=0,
                 unknown=0, unknown_normal=0, unknown_defects=0)
    for key, want in expected.items():
        score["normal" if want == "pass" else "defects"] += 1
        observed = actual.get(key, "unknown")
        if observed == "unknown":
            score["unknown"] += 1
            score["unknown_normal" if want == "pass" else "unknown_defects"] += 1
        elif observed == want:
            score["correct"] += 1
        else:
            score["misses" if want == "stop" else "false_stops"] += 1
    return score


def _difference(a, b):
    return {k: None if a[k] is None or b[k] is None else b[k] - a[k] for k in WORK}


def summarize(plan, result):
    measured = result["measured"]
    scores = {arm: _score({}, {}) for arm in _ARMS.values()}
    by_group = {}
    for row in measured:
        arm = "baseline" if row["version"] == plan["baseline"] else "candidate"
        by_group.setdefault(row["group"], {})[arm] = row
        for key, value in _score(row["expected"], row["actual"]).items():
            scores[arm][key] += value

    pairs = []
    for group, rows in by_group.items():
        if len(rows) < 2:
            continue
        a, b = rows["baseline"], rows["candidate"]
        # Never compensate a newly missed defect with a fix to a different example.
        harmed = sorted(k for k, want in a["expected"].items()
                        if a["actual"].get(k) == want and b["actual"].get(k, "unknown") not in (want, "unknown"))
        pairs.append(dict(group=group, baseline=a["work"], candidate=b["work"],
                          difference=_difference(a["work"], b["work"]), regressions=harmed))
    complete = len(pairs) == 2
    deltas = [v for p in pairs for v in p["difference"].values()]
    work_effect = "unknown"
    if complete and None not in deltas:
        if min(deltas) < 0:
            work_effect = "mixed" if max(deltas) > 0 else "improved"
        else:
            work_effect = "extra_work" if max(deltas) > 0 else "unchanged"

    quality = "unknown"
    if any(p["regressions"] or (p["difference"]["rejections"] is not None
                               and p["difference"]["rejections"] > 0) for p in pairs):
        quality = "degraded"
    elif (complete and all(row["expected"] for row in measured)
          and all(s["normal"] and s["defects"] and not s["unknown"] for s in scores.values())
          and all(p["difference"]["rejections"] is not None for p in pairs)):
        quality = "improved" if scores["candidate"]["correct"] > scores["baseline"]["correct"] else "maintained"

    if result["state"] == "stopped":
        assessment = "stopped"
    elif quality == "degraded":
        assessment = "degraded"
    elif "unknown" in (work_effect, quality):
        assessment = "unknown"
    elif work_effect == "improved" and all(p["difference"][k] <= -minimum
                                          for p in pairs for k, minimum in plan["minimum"].items()):
        assessment = "candidate"
    else:
        assessment = "inconclusive"
    result.update(schema="study-2", minimum=plan["minimum"], exclusions=plan["exclusions"],
                  design=plan["pairs"], scores=scores, pairs=pairs, work_effect=work_effect,
                  quality=quality, assessment=assessment)


def summary_line(result):
    """Display the sealed comparison without changing its schema, output or exit status."""
    state = {"ready": "準備済み", "running": "比較中", "retry": "再試行待ち",
             "stopped": "停止", "closed": "比較終了"}[result["state"]]
    effect = result.get("work_effect", result["effect"])
    work = {"improved": "手間は減少", "unchanged": "手間は同等", "extra_work": "負担増あり",
            "mixed": "負担の増減が混在", "unknown": "手間の差は未確認"}[effect]
    parts = [state, work]
    if result.get("schema") == "study-2":
        label = {"stopped": "判定停止", "degraded": "悪化", "unknown": "比較効果は未確認",
                 "candidate": "この比較では改善候補", "inconclusive": "改善条件に未達"}[result["assessment"]]
        if len(result["pairs"]) == 2:
            for key, title in (("calls", "呼出"), ("documents", "入力文書")):
                changes = [p["difference"][key] for p in result["pairs"]]
                if None not in changes:
                    parts.append(f"{title}の差 {sum(changes):+d}")
        for metric, total, name in (("misses", "defects", "見逃し"), ("false_stops", "normal", "誤停止")):
            sides = []
            for side in ("baseline", "candidate"):
                counts = result["scores"][side]
                observed = counts[total] - counts["unknown_" + total]
                sides.append(f"{counts[metric]}/{observed}" if observed else "未測定")
            parts.append(name + " " + "→".join(sides))
        unknown = sum(s["unknown"] for s in result["scores"].values())
        if unknown:
            parts.append(f"判定不明{unknown}件")
        parts.append(label)
    else:
        parts.append("品質は未測定")
    if result.get("critical") or result.get("conflicting_critical"):
        parts.append("重大違反の申告あり")
    parts.append("実用効果は未確認")
    return " ｜ ".join(parts)
