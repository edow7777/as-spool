"""Calibrate a JSON check and compare it to one new output. Never run a command from a file."""
from decimal import Decimal, InvalidOperation
import hashlib
import ntpath
import os
from pathlib import Path
import re
from time import time_ns

from . import contracts, contrast
from .contracts import code, digest, fields, note, read_data, require, unpack
from .observations import MAX_OUTPUT, local_file
from .store import plain


_CONTROLS = contrast.CONTROL_RESULTS
# Windows files can carry the previous clock tick even when created just after preparation.
_CLOCK_TICK_NS = 20_000_000


def _decimal(text):
    try:
        return Decimal(text)
    except InvalidOperation:
        raise ValueError("比較する数値の範囲を確認してください") from None


def _number(value):
    return type(value) is int or (isinstance(value, Decimal) and value.is_finite())


def _validate_rule(rule):
    fields(rule, ("path", "op"), ("expected",))
    path, op = rule["path"], rule["op"]
    require(type(path) is list and 1 <= len(path) <= 12, "判定する JSON のキーを順に指定してください")
    for key in path:
        code(key)
    value = rule.get("expected")
    if op == "outcome":
        require("expected" not in rule, "outcome は pass、fail、unknown を読み取ります")
    elif op == "contains":
        note(value, 300)
    elif op == "eq":
        if type(value) is str:
            note(value, 300)
        else:
            require(_number(value) or type(value) is bool, "比較値の形式を確認してください")
    else:
        require(op in ("ge", "le") and _number(value), "比較方法と数値のしきい値を確認してください")


def _judge(raw, rule):
    try:
        value = unpack(raw.decode("utf-8-sig"), parse_float=_decimal)
    except (ValueError, RecursionError):
        return "unknown"
    for key in rule["path"]:
        if type(value) is not dict or key not in value:
            return "unknown"
        value = value[key]
    op = rule["op"]
    if op == "outcome":
        return value if value in ("pass", "fail") else "unknown"
    expected = rule["expected"]
    if _number(expected):
        if not _number(value):
            return "unknown"
    elif type(value) is not type(expected):
        return "unknown"
    if op == "contains":
        match = expected in value
    elif op == "ge":
        match = value >= expected
    elif op == "le":
        match = value <= expected
    else:
        match = value == expected
    return "pass" if match else "fail"


def _path(root, name):
    require(type(name) is str and len(name) <= 240, "検査ファイルの相対名を指定してください")
    parts = name.split("/")
    # Check components before joining. Do not follow a junction to an external directory.
    path = root
    for part in parts:
        require(re.fullmatch(r"[\w][\w. -]{0,119}", part) and not part.endswith((".", " "))
                and not ntpath.isreserved(part), "作業フォルダ内の通常のファイルを指定してください")
        path = path / part
        plain(path)
    return path


def trial(file, before=None):
    """Return a lock on preparation and a verdict on comparison. Results are never auto-accepted."""
    spec_path = local_file(file)
    spec = read_data(spec_path, parse_float=_decimal)
    fields(spec, ("id", "revision", "targets", "inputs", "controls", "rule", "output"), ("settings", "handoff"))
    code(spec["id"])
    code(spec["revision"])
    _validate_rule(spec["rule"])
    fields(spec["controls"], tuple(_CONTROLS))
    root = spec_path.parent
    output = _path(root, spec["output"])
    require(output != spec_path and output.parent.is_dir(), "出力先を設定ファイルと分けてください")
    seen = {spec_path, output}
    if before is not None:
        before = local_file(before)
        require(before not in seen, "事前記録と入力・出力を分けてください")
        seen.add(before)
    remaining = MAX_OUTPUT

    def read(name, limit=MAX_OUTPUT):
        nonlocal remaining
        path = local_file(_path(root, name))
        require(path not in seen, "検査用のファイル名は用途ごとに分けてください")
        seen.add(path)
        with path.open("rb") as stream:
            raw = stream.read(min(remaining, limit) + 1)
        require(0 < len(raw) <= min(remaining, limit), "検査ファイルが空か上限を超えています")
        remaining -= len(raw)
        return raw

    hashes = {}
    anchor = None
    if "handoff" in spec:
        require(type(spec["handoff"]) is str and type(spec["inputs"]) is list
                and spec["handoff"] in spec["inputs"], "票の対応表は inputs の一つを指定してください")
    for role in ("targets", "inputs", "settings"):
        names = spec.get(role, [])
        require(type(names) is list and len(names) <= 64 and (names or role == "settings")
                and all(type(n) is str for n in names), "対象と入力、任意の設定はそれぞれ64ファイル以内です")
        hashes[role] = {}
        for name in sorted(names):
            is_anchor = role == "inputs" and name == spec.get("handoff")
            data = read(name, 262144 if is_anchor else MAX_OUTPUT)
            if is_anchor:
                anchor = data
            hashes[role][name] = hashlib.sha256(data).hexdigest()
    controls = {k: read(spec["controls"][k], 262144) for k in _CONTROLS}
    calibration = {k: _judge(raw, spec["rule"]) for k, raw in controls.items()}
    if calibration != _CONTROLS:
        return dict(state="unknown", reason="invalid_controls", calibration=calibration)
    # Exclude the target identity and output location from the *comparison* conditions only.
    # Changing any of them within a run still invalidates the full lock.
    # Keep exact decimal thresholds distinct from JSON strings in the receipt.
    rule = dict(spec["rule"])
    if isinstance(rule.get("expected"), Decimal):
        rule["expected"] = {"decimal": str(rule["expected"])}
    engine = [hashlib.sha256(Path(p).read_bytes()).hexdigest()
              for p in (__file__, contracts.__file__, contrast.__file__)]
    basis = dict(rule=rule, inputs=hashes["inputs"], settings=hashes["settings"],
                 engine=engine, handoff=spec.get("handoff"),
                 controls={k: hashlib.sha256(v).hexdigest() for k, v in controls.items()})
    parts = {k: digest(v) for k, v in basis.items()}
    lock = dict(state="ready", id=spec["id"], revision=spec["revision"], conditions=digest(parts), parts=parts,
                workspace=digest(str(spec_path)),
                targets=digest(hashes["targets"]), plan=digest(dict(spec, rule=rule)), calibration=calibration)
    if before is None:
        require(not os.path.lexists(output), "既存の結果と分けて新しい出力先を指定してください")
        # Decimal text survives a JSON round trip through clients with 53-bit integers.
        prepared = dict(lock, prepared_ns=str(time_ns()))
        return dict(prepared, receipt=digest(prepared))
    baseline = read_data(before)
    at = baseline.get("prepared_ns") if type(baseline) is dict else None
    if not (isinstance(at, str) and re.fullmatch("[0-9]{1,20}", at) and 0 < int(at) <= time_ns()):
        return dict(state="unknown", reason="invalid_record")
    prepared = dict(lock, prepared_ns=at)
    if baseline != dict(prepared, receipt=digest(prepared)):
        return contrast.drift(baseline, prepared)
    if not output.is_file():
        return dict(state="unknown", reason="missing_output")
    with local_file(output).open("rb") as stream:
        # Old timestamps disprove freshness. A new timestamp alone does not prove execution.
        modified = os.fstat(stream.fileno()).st_mtime_ns
        if modified + _CLOCK_TICK_NS < int(at):
            return dict(state="unknown", reason="stale_output")
        if modified > time_ns() + _CLOCK_TICK_NS:
            return dict(state="unknown", reason="future_output")
        raw = stream.read(262145)
    require(len(raw) <= 262144, "統合結果は256 KiB以内に絞ってください")
    handoff = None if anchor is None else contrast.inspect_handoff(anchor, spec["handoff"], hashes["inputs"], raw)
    return contrast.seal_result(baseline, _judge(raw, spec["rule"]), raw, handoff)
