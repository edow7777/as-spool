"""Select a reproducible review set without attaching outcomes to cases."""
from .contracts import code, count, digest, fields, require


def sample(data):
    fields(data, ("seed", "cases"), ("ordinary",))
    seed = code(data["seed"])
    limit = count(data.get("ordinary", 1))
    require(isinstance(data["cases"], list), "案件一覧を指定してください")
    population, flagged = set(), set()
    for row in data["cases"]:
        fields(row, ("space", "case", "rev", "event"))
        key = (code(row["space"]), code(row["case"]), count(row["rev"]))
        event = row["event"]
        require(event in ("owner", "independent", "rework", "overcheck", "ordinary"),
                "抽出対象の事象を確認してください")
        population.add(key)
        if event != "ordinary":
            flagged.add(key)

    pool = population - flagged
    # Rank unique keys so input order and duplicate rows cannot weight the draw.
    drawn = sorted(pool, key=lambda key: (digest([seed, *key]), key))[:limit]
    selected = sorted(flagged.union(drawn))
    return dict(population=len(population), ordinary_pool=len(pool), ordinary_selected=len(drawn),
                selected=[dict(space=space, case=case, rev=rev) for space, case, rev in selected])
