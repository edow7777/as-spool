"""Read a bounded local observation record. No paths or output bodies enter the journal."""
from hashlib import sha256
import ntpath
from pathlib import Path
import re

from .contracts import code, count, digest, fields, instant, read_data, require, stamp
from .store import plain

BINDING = ("space", "case", "rev", "request")
MAX_OUTPUT = 16 * 1024 * 1024


def local_file(path):
    path = Path(path).absolute()
    require(not str(path).startswith(("//", "\\\\")) and ".." not in path.parts
            and not any(ntpath.isreserved(part) for part in path.parts[1:]),
            "証拠はこのPCの通常のファイルを指定します")
    for item in (*reversed(path.parents), path):
        plain(item)
    require(path.is_file(), "観測記録か検査出力がありません")
    return path


_ANSWER = ("id", "by", "ref", "outcome", "note")
_RETRY = ("depends", "after")
_EVIDENCE = ("criterion", "observed", "method")
_OUTPUT = ("artifact", "sha256", "exit_code")


def single_input(source):
    """Split one bounded record without changing the canonical proof fingerprint."""
    path = local_file(source)
    data = read_data(path)
    fields(data, BINDING + ("snapshot", "entries"))
    rows = data["entries"]
    require(type(rows) is list and 0 < len(rows) <= 128, "観測記録は1～128件指定します")
    answers, passes, negatives = [], [], {}
    for row in rows:
        fields(row, _ANSWER, _RETRY + _EVIDENCE + _OUTPUT)
        key = code(row["id"])
        answers.append({k: row[k] for k in _ANSWER + _RETRY if k in row})
        if row["outcome"] == "pass":
            passes.append({k: v for k, v in row.items() if k not in _RETRY})
        else:
            require(row["outcome"] in ("fail", "unknown") and
                    all(row.get(k) is None for k in ("observed",) + _OUTPUT),
                    "不合格・不明に合格用の観測を添付できません")
            negatives[key] = row
    packet = {k: data[k] for k in BINDING}
    return dict(packet, entries=answers), data["snapshot"], negatives, _proofs(path, dict(data, entries=passes))


def read_observations(source, packet):
    """Read once before taking the database write lock. Compare with the ticket under lock."""
    if source is None:
        return {}
    path = local_file(source)
    data = read_data(path)
    fields(data, BINDING + ("snapshot", "entries"))
    require(count(data["rev"]) and all(data[k] == packet[k] for k in BINDING),
            "観測記録の所属・案件・版・票が一致しません")
    rows = data["entries"]
    require(type(rows) is list and 0 < len(rows) <= 128, "観測記録は1～128件指定します")
    return _proofs(path, data)


def _proofs(path, data):
    results, outputs = {}, {}
    remaining = MAX_OUTPUT
    for row in data["entries"]:
        fields(row, _ANSWER + _EVIDENCE, _OUTPUT)
        key = code(row["id"])
        require(key not in results and row["outcome"] == "pass" and row["method"] in ("manual", "test"),
                "観測は検査ごとに一つ、合格の根拠を manual または test で指定します")
        instant(row["observed"])
        if row["method"] == "test":
            name = code(row.get("artifact"))
            require(type(row.get("exit_code")) is int and row["exit_code"] == 0
                    and isinstance(row.get("sha256"), str) and re.fullmatch("[a-f0-9]{64}", row["sha256"]),
                    "機械検査には正常終了と出力のSHA-256が必要です")
            if name not in outputs:
                file = local_file(path.with_name(name))
                require(not file.samefile(path), "観測記録とは別の検査出力が必要です")
                with file.open("rb") as stream:
                    body = stream.read(remaining + 1)
                require(0 < len(body) <= remaining, "空の出力は使えません。合計16 MiB以内に絞ってください")
                outputs[name] = sha256(body).hexdigest()
                remaining -= len(body)
            require(outputs[name] == row["sha256"], "検査出力のSHA-256が一致しません")
        else:
            require(not row.keys() & {"artifact", "sha256", "exit_code"},
                    "目視・判断は観測内容を記録します。検査出力の照合には test を使います")
        results[key] = (data["snapshot"], row, digest([{k: data[k] for k in BINDING}, data["snapshot"], row]))
    return results


def condition(key, check):
    return check.get("criterion") if key.startswith("custom-") else check["title"]


def planned_at(job, check):
    if "since" in check:
        return check["since"]
    if "accepted_at" in job["inspection"]:
        return job["inspection"]["accepted_at"]
    # The journal records acceptance with the ticket's dialogue. Do not assume
    # an undated legacy plan was approved before an arbitrary observation.
    return next((m["at"] for m in reversed(job.get("messages", []))
                 if m["action"] in ("accept", "already")), None)


def confirm(job, check, entry, item):
    """Bind what was observed to the frozen plan. This does not authenticate a person."""
    require(item, "新しい合格には --evidence で観測記録を指定してください")
    snapshot, record, fingerprint = item
    expected = condition(entry["id"], check)
    require(expected, "案件固有の検査は expect で合格条件を先に登録してください")
    require(snapshot == job["snapshot"] and record["criterion"] == expected
            and all(record[k] == entry[k] for k in ("by", "ref", "note", "outcome"))
            and (not check.get("method") or record["method"] == check["method"]),
            "観測の対象版・条件・方法・実測者・根拠番号・結果を照合してください")
    since = planned_at(job, check)
    require(since, "旧票の受理時刻が不明です。実測前に expect で担当と条件を再確認してください")
    observed = instant(record["observed"])
    require(instant(since) <= observed <= instant(stamp()),
            "観測時刻は検査条件の確定以降、現在までを指定します")
    proof = dict(method=record["method"], observed=record["observed"], record=fingerprint)
    if record["method"] == "test":
        proof["sha256"] = record["sha256"]
    return proof
