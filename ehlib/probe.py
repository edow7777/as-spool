"""Bounded interleavings on a fresh synthetic board. No caller-selected board or commands."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from . import claims, director
from .board import Board
from .contracts import fields, pack, require
from .demo import sample
from .store import Scope


_BASE = ("issue", "pull", "draft", "full", "update", "repull")
_INSERT = {"repeat": 2, "resend": 6, "other": 4, "early": 2, "read": 3}
_EXPECTED = {
    "limited": "初案前は原依頼・前提と対象・目的・維持条件だけを返す",
    "same_ticket": "資料が変わらなければ同じ票を使う",
    "full_view": "初案を確定した同じ票だけで手順に進む",
    "once": "同じ観測の再送で根拠や票を増やさない",
    "new_ticket": "見える根拠の変更で別の票に切り替える",
    "stale": "古い票の提出で現版の確認を代替できない",
    "readonly": "状態や履歴の参照で台帳と確保を変えない",
}


class _Failure(Exception):
    pass


def _check(ok, invariant):
    if not ok:
        raise _Failure(invariant)


def _limited(packet, doc):
    view = {k: doc[k] for k in ("case", "rev", "project", "request_ref", "target", "goal", "keep")}
    view["facts"] = [dict(id="brief-" + k, kind=kind, ref=doc["request_ref"], note=doc[k])
                     for k, kind in (("request", "reported"), ("assumptions", "interpretation"))]
    _check(set(packet) == {"ticket", "state", "view", "skill", "policy", "premises_only",
                           "full_previously_issued", "draft_required"}
           and packet.get("premises_only") is True and packet.get("draft_required") is True
           and packet.get("view") == view and packet.get("state") == "pulled"
           and "withheld-" not in pack(packet), "limited")
    return packet["ticket"]


def _attempt(steps):
    """Use real public operations. A missing prerequisite is never a reproducing failure."""
    with TemporaryDirectory(prefix="ewah-probe-") as tmp:
        scope = Scope("demo", "probe", "sample")
        board = Board(Path(tmp) / "state", scope=scope)
        doc = dict(sample(), request="一覧を確認", assumptions="対象は最新版",
                   event="withheld-opening", workflow="withheld-workflow", roadmap="withheld-roadmap",
                   next="withheld-next", space=scope.space, signals=["gap", "checks"],
                   facts=[dict(id="hidden", ref="r", kind="observed", note="withheld-detail")])
        del doc["audience"]

        def ledger():
            return sha256((board.path / "exchange.sqlite3").read_bytes()).hexdigest()

        def pull():
            return board.pull("sample", 1, "quality", "A")

        def observation(name, role="quality"):
            return dict(case="sample", source="parent", event=name, rev=1, observed=doc["observed"],
                        facts=[dict(id=name, ref="r", note="withheld-"+name, kind="observed", audience=[role])])

        phase, generation = "start", 0
        for action in steps:
            try:
                if action == "issue" and phase == "start":
                    director.direct(board, doc)
                    held = claims.claim(board, 1, ["name:sample"])
                    phase = "issued"
                elif action == "pull" and phase == "issued":
                    ticket = _limited(pull(), doc)
                    phase = "limited"
                elif action == "repeat" and phase == "limited":
                    _check(_limited(pull(), doc) == ticket, "same_ticket")
                elif action == "draft" and phase == "limited":
                    board.draft(dict(ticket, prior="unseen", idea="draft"))
                    phase = "drafted"
                elif action == "full" and phase == "drafted":
                    full = pull()
                    _check(full.get("ticket") == ticket and "snapshot" in full
                           and not full.get("premises_only") and all("withheld-"+name in pack(full["view"])
                           for name in ("workflow", "roadmap", "detail", "next")), "full_view")
                    phase = "full"
                elif action == "other" and phase == "full":
                    board.publish(observation(action, "knowledge"), observation=True)
                    _check(pull() == full, "same_ticket")
                elif (action == "early" and phase == "limited") or (action == "update" and phase == "full"):
                    event = observation(action)
                    _check(board.publish(event, observation=True)["duplicate"] is False, "once")
                    generation += 1
                    if action == "early":
                        previous, ticket = ticket, _limited(pull(), doc)
                        _check(ticket["request"] != previous["request"], "new_ticket")
                    else:
                        phase = "updated"
                elif action == "repull" and phase == "updated":
                    next_ticket = _limited(pull(), doc)
                    _check(next_ticket["request"] != ticket["request"], "new_ticket")
                    try:
                        board.submit(dict(ticket, timing="now", basis=["brief-request"], proposal="確認",
                                          unknowns="未測定", selection=dict(ids=[], custom=["一覧を開く"])))
                    except ValueError as exc:
                        if "根拠が更新されました" not in str(exc):
                            return dict(state="unknown", reason="other_rejection", at=action)
                    else:
                        raise _Failure("stale")
                    phase = "renewed"
                elif action == "resend" and phase == "renewed":
                    before = ledger()
                    receipt = board.publish(event, observation=True)
                    _check(receipt.get("duplicate") is True and before == ledger(), "once")
                    _check(_limited(pull(), doc) == next_ticket and before == ledger(), "once")
                elif action == "read" and phase != "start":
                    before = ledger()
                    status = board.status("sample")
                    report = board.status("sample", details=True)
                    board.inbox("quality", "A")
                    _check(before == ledger() and all(row.get("held") == 1
                           and row.get("claim_id") == held["claim_id"] for row in (status, report)), "readonly")
                else:
                    return dict(state="unknown", reason="prerequisite", at=action)
            except _Failure as fault:
                return dict(state="fail", signature=dict(invariant=fault.args[0], rev=doc["rev"],
                                                          phase=phase, at=action, generation=generation))
            except (ValueError, KeyError, TypeError, AttributeError):
                return dict(state="unknown", reason="unexpected_result", at=action)
        if phase in ("start", "issued") and "read" not in steps:
            return dict(state="unknown", reason="no_observation")
        return dict(state="pass")


def _reduce(steps, failure):
    # One retry of the original and of each promising deletion. Never accept an unstable witness.
    original = list(steps)
    if _attempt(original) != failure:
        return dict(state="unknown", reason="unstable", original=original, signature=failure["signature"],
                    attempts=0)
    reduced, attempts = original, 0
    for action in reversed(original):
        if attempts == 5:
            break
        if action in ("issue", failure["signature"]["at"]):
            continue
        trial = [a for a in reduced if a != action]
        attempts += 1
        if _attempt(trial) != failure:
            continue
        if _attempt(trial) != failure:
            return dict(state="unknown", reason="unstable", original=original, signature=failure["signature"],
                        attempts=attempts)
        reduced = trial
    return dict(failure, original=original, regression=dict(steps=reduced), attempts=attempts,
                expected=_EXPECTED[failure["signature"]["invariant"]])


def probe(replay=None):
    start = perf_counter_ns()
    if replay is None:
        paths = [(action, _BASE[:i] + (action,) + _BASE[i:]) for action, i in _INSERT.items()]
    else:
        fields(replay, ("steps",))
        steps = replay["steps"]
        require(type(steps) is list and 1 <= len(steps) <= len(_BASE) + 1
                and all(type(a) is str and (a in _BASE or a in _INSERT) for a in steps)
                and len(steps) == len(set(steps)) and sum(a in _INSERT for a in steps) <= 1,
                "合成検査の既定の操作列を一つ指定してください")
        paths = [("replay", steps)]
    results, seen = [], {}
    for name, steps in paths:
        result = _attempt(steps)
        if result["state"] == "fail":
            key = pack(result["signature"])
            if key not in seen:
                result = _reduce(steps, result)
                seen[key] = (name, result["state"])
            else:
                first, state = seen[key]
                result = dict(result, state=state, also_seen=first)
        results.append(dict(result, variation=name, steps=list(steps)))
    states = {row["state"] for row in results}
    return dict(state="fail" if "fail" in states else "unknown" if "unknown" in states else "pass",
                synthetic=True, results=results, distinct_reproduced=sum(s == "fail" for _, s in seen.values()),
                elapsed_ms=(perf_counter_ns()-start)//1_000_000)
