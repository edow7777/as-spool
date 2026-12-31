"""The same protocol is used for interactive work and saved replies."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from .adapters import _is_private


def require(condition, explanation):
    if not condition:
        raise ValueError(explanation)


def _object(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result), "JSON の同名項目を重ねられません")
    return result


def unpack(raw, *, parse_float=None):
    def invalid(_):
        raise ValueError("JSON の数値を確認してください")
    return json.loads(raw, object_pairs_hook=_object, parse_constant=invalid, parse_float=parse_float)


def read_data(path, *, parse_float=None):
    if path == "-":
        body = sys.stdin.buffer.read(262145)
    else:
        source = Path(path)
        require(source.is_file(), "入力はファイルまたは標準入力で指定します")
        with source.open("rb") as f:
            body = f.read(262145)
    require(len(body) <= 262144, "入力は256 KiB以下に絞ってください")
    return unpack(body.decode("utf-8-sig"), parse_float=parse_float)


def pack(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)


def digest(data):
    return sha256(pack(data).encode("utf-8")).hexdigest()


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def instant(value):
    require(isinstance(value, str) and re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", value), "UTC時刻は末尾Zで指定します")
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("存在しない日時です") from None


def fields(value, required, optional=()):
    require(type(value) is dict and set(required) <= value.keys() <= set(required) | set(optional),
            "必須項目の不足または未定義の項目があります")


def code(value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", value)
            and not _is_private(value), "識別子は短い英数字と . _ - に限定します")
    return value


def count(value):
    require(type(value) is int and 0 < value <= 2147483647, "版・通番は正の整数で指定します")
    return value


def note(value, limit=1200):
    require(isinstance(value, str) and 0 < len(value) <= limit and value.strip()
            and not _is_private(value) and not re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", value),
            "共有可能な短い一行が必要です。機密・生のパス・URL・連絡先は除いてください")
    return value


def many(value, allowed, empty=False):
    require(isinstance(value, list) and (empty or value) and len(value) <= 128
            and all(code(x) in allowed for x in value) and len(value) == len(set(value)),
            "重複、未登録、非公開または空の一覧を確認してください")


def validate_facts(facts, audience):
    require(isinstance(facts, list) and 0 < len(facts) <= 128, "根拠を1～128件指定します")
    seen = set()
    for item in facts:
        fields(item, ("id", "kind", "note", "ref"), ("audience",))
        key = code(item["id"])
        require(key not in seen and item["kind"] in ("observed", "reported", "interpretation", "unknown"),
                "根拠の重複または種別を確認してください")
        seen.add(key)
        note(item["note"])
        code(item["ref"])
        if "audience" in item:
            many(item["audience"], audience)
    return seen


EVENT = ("case", "rev", "source", "event", "observed", "facts")
COMMON = ("project", "target", "goal", "keep", "next", "request_ref")
EXTRAS = ("change", "env", "before", "after")


def validate_event(event, departments, observation=False):
    if observation:
        fields(event, EVENT)
    else:
        fields(event, EVENT + COMMON + ("audience",), EXTRAS + ("until", "contributors", "required"))
        many(event["audience"], departments)
        if "required" in event:
            many(event["required"], event["audience"], empty=True)
        for key in COMMON + EXTRAS:
            if key in event:
                note(event[key])
        code(event["request_ref"])
        if "until" in event:
            instant(event["until"])
        if "contributors" in event:
            ids = event["contributors"]
            require(isinstance(ids, list) and len(ids) <= 32 and all(code(x) for x in ids)
                    and len(ids) == len(set(ids)), "観測元の宣言を確認してください")
        validate_facts(event["facts"], event["audience"])
        require(all(any(d in f.get("audience", event["audience"]) for f in event["facts"])
                    for d in event["audience"]), "閲覧対象の全員に少なくとも一つ根拠が必要です")
    for key in ("case", "source", "event"):
        code(event[key])
    count(event["rev"])
    require(instant(event["observed"]) <= instant(stamp()), "観測時点が未来です")


TICKET = ("case", "rev", "department", "worker", "request")


def audit_notes(value):
    """Check small nested selection text before sending it to the bundled renderer."""
    if isinstance(value, dict):
        for k, v in value.items():
            note(k, 80)
            audit_notes(v)
    elif isinstance(value, list):
        for item in value:
            audit_notes(item)
    else:
        note(value)
