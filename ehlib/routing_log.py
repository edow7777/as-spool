"""Read and validate routing history before admitting new assignments."""
from .contracts import digest, fields, instant, require, unpack

# The public source grammar forbids '@'. Keep administrative events in the
# existing atomic journal without changing its schema or repurposing case IDs.
SOURCE = "@routing.1"
HEAD = "@routing-head.1"


def entries(con):
    """Read the infrequent switches in commit order, checking each transition."""
    # Older writers may append valid transitions without advancing our checkpoint.
    # Check the recorded prefix, not necessarily the last row. A whole-DB rollback
    # or loss of the checkpoint itself is indistinguishable from older state.
    heads = con.execute("SELECT id, hash FROM events WHERE source=? LIMIT 2", (HEAD,)).fetchall()
    require(len(heads) <= 1, "部門切替の基準点が重複しています")
    verified = not heads
    changes = {}
    generation = 0
    previous = ""
    for raw, marker in con.execute(
            "SELECT id, hash FROM events WHERE source=? ORDER BY rowid", (SOURCE,)):
        item = unpack(raw)
        fields(item, ("seq", "at", "department", "mode"))
        generation += 1
        instant(item["at"])
        name = item["department"]
        require(type(item["seq"]) is int and item["seq"] == generation
                and isinstance(name, str) and item["mode"] in ("standard", "direct")
                and item["mode"] != changes.get(name, "standard")
                and marker == digest([previous, item]), "部門切替の履歴が不整合です")
        previous = marker
        changes[name] = item["mode"]
        if heads and heads[0][0] == str(generation):
            verified = heads[0][1] == marker
    require(verified, "部門切替の履歴が基準点と一致しません")
    return generation, changes, previous


def admit(con, audience, case):
    # Freeze ongoing work, including objections. A change controls the next
    # assignment, never a forced detour or a second worker on the same job.
    before = set(case["current"]["audience"]) if case else set()
    _, modes, _ = entries(con)
    denied = sorted(name for name in set(audience) - before if modes.get(name) == "direct")
    require(not denied, "直接経路に切替済み。guide で対象を再確認してください " + ", ".join(denied))
