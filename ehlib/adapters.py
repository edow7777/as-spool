"""Read-only, local interfaces to the bundled check cards and scoped recall."""
from argparse import Namespace
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import re
from unicodedata import normalize

from .knowledge_privacy import contains_secret

_ROOT = Path(__file__).resolve().parents[1]
_CARDS = _ROOT / "cards/cards.py"
_RECALL = _ROOT / "knowledge/scripts/recall.py"


def _load(path):
    # The caller's knowledge root is data. Only bundled modules are code.
    if path not in (_CARDS, _RECALL) or path.resolve(strict=True) != path:
        raise ValueError("invalid module")
    spec = spec_from_file_location("_eh_" + path.stem, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _catalog():
    try:
        cards = _load(_CARDS)
        return cards, cards.catalog()
    except (OSError, ImportError, SyntaxError, ValueError, TypeError, LookupError, AttributeError):
        raise ValueError("検査項目を読み取れません") from None


def _string(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def _strings(values):
    return isinstance(values, list) and all(_string(v) for v in values)


def cards_list() -> dict:
    """Offer only IDs and titles. Examples and presets do not choose a plan."""
    _, data = _catalog()
    return {item["id"]: item["title"] for item in data["items"]}


def cards_render(selection: dict, case: dict) -> dict:
    """Validate a worker selection and generate an unmeasured human review plan."""
    if not isinstance(selection, dict) or selection.keys() - {"ids", "omit", "custom", "skip"}:
        raise ValueError("検査案の項目が不正です")
    ids, omit = selection.get("ids"), selection.get("omit", {})
    custom, skip = selection.get("custom", []), selection.get("skip")
    if not _strings(ids) or len(set(ids)) != len(ids):
        raise ValueError("検査番号は重複のない配列で指定してください")
    if not isinstance(omit, dict) or not omit.keys() <= set(ids) or not all(map(_string, omit.values())):
        raise ValueError("対象外には選択した番号と理由が必要です")
    if not _strings(custom) or len({s.strip() for s in custom}) != len(custom):
        raise ValueError("案件固有の検査が不正です")
    active = [i for i in ids if i not in omit]
    if "skip" in selection:
        if not _string(skip) or active or custom:
            raise ValueError("適用なしの理由は実施項目がない場合のみ指定します")
    elif not active and not custom:
        raise ValueError("実施項目か適用なしの理由が必要です")

    cards, data = _catalog()
    if not isinstance(case, dict) or any(not isinstance(case.get(k, ""), str) for k in cards.LABELS):
        raise ValueError("作業内容の表示項目は文字列で指定してください")
    labels = {key: case.get(key, "") for key in cards.LABELS}
    if ids:
        # Validate omitted IDs as well. Do not echo untrusted values in errors.
        try:
            cards.select(data, {"add": ids})
        except ValueError:
            raise ValueError("未登録の検査番号です") from None
    if active:
        args = Namespace(example=None, selection=None, names=[], add=ids,
                         omit=[f"{i}={why}" for i, why in omit.items()], **labels)
        plan = cards.markdown(data, args)
    else:
        # The stock renderer requires at least one active master item.
        lines = ["# 作業カルテ　" + cards.text(labels["target"]), "",
                 f"未確認 0件　対象外 {len(omit)}件　実測前", ""]
        lines += [f"- **{label}**　{cards.text(labels[key])}"
                  for key, label in cards.LABELS.items() if key != "target"]
        lines.extend(f"- {key}（対象外）　{cards.text(reason)}" for key, reason in omit.items())
        if skip:
            lines += ["", "適用なし　" + cards.text(skip)]
        plan = "\n".join(lines)
    if custom:
        section = "\n\n## 案件固有の検査（実測前）\n\n" + "\n".join(
            "- 未確認　" + cards.text(item) for item in custom)
        before, header, after = plan.partition("\n\n## 作業後")
        plan = before + section + header + after
        plan = plan.replace(f"\n未確認 {len(active)}件　対象外",
                            f"\n未確認 {len(active) + len(custom)}件　対象外", 1)
    return {"ids": active, "omit": dict(omit), "custom": list(custom), "markdown": plan}


# Local summaries only. Suppress a whole field rather than silently removing a
# condition or negation from an otherwise plausible sentence.
_PRIVATE = re.compile(
    r"(?i)(?:[a-z]:[\\/]|\\\\|(?:^|[\s()「」『』【】〈〉《》〔〕［］\[\]{}<>'“”‘’\x22\x60=:])(?:/|\.\.?/|~/)|"
    r"file:|https?://|codex://|"
    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[\w.+-]+@[\w.-]+\.\w+|"
    r"(?:user[_-]?id|thread[_-]?id|session[_-]?id)\s*['\x22]?\s*[:=：]|"
    r"[\r\n]|\x60{3})"
)


def _is_private(value):
    # Shared notes and lookup output have additional restrictions. Local
    # snapshots must preserve legitimate source paths and record identifiers.
    folded = normalize("NFKC", value)
    return contains_secret(value) or bool(
        _PRIVATE.search(value) or (folded != value and _PRIVATE.search(folded)))


_FIELDS = ("id", "project_key", "title", "status", "evidence_level", "observed_at",
           "claim", "resolution", "scope", "unknowns")


def _safe_fields(record, keys):
    output, suppressed = {}, {}
    for key in keys:
        value = record[key]
        parts = value if isinstance(value, list) else [value]
        if value is not None:
            if not all(isinstance(s, str) for s in parts):
                raise ValueError("要約の形式が不正です")
            if any(_is_private(s) for s in parts):
                suppressed[key] = "privacy_filter"
                value = None
        output[key] = value
    if suppressed:
        output["suppressed_fields"] = suppressed
    return output


class _InvalidCatalog(Exception):
    """Disclose the error category without exposing catalog values."""


def knowledge_summary(root: Path, project: str, queries: list[str]) -> dict:
    """Look up a single explicit project. No body reads, remote delivery or writes."""
    if (not isinstance(root, Path) or not _string(project) or not _strings(queries)
            or not 1 <= len(queries) <= 2):
        raise ValueError("知見の対象と検索語句を確認してください")
    try:
        recall = _load(_RECALL)
        # The bundled reader validates each path and checks the public format
        # before opening the index. Do not resolve indirect paths first.
        try:
            result = recall.recall(root, project=project, queries=queries, limit=3, summary=True)
        except recall.RecallError as exc:
            if exc.code == "invalid_catalog":
                raise _InvalidCatalog from None
            raise ValueError(exc.code) from None
        hits = []
        for record in result["hits"]:
            hit = _safe_fields(record, _FIELDS)
            # Catalog labels describe the original entry, not a recheck today.
            hit["source_rechecked"] = False
            hit["summary_missing_fields"] = record["summary_missing_fields"]
            hits.append(hit)
        return {"total_match_count": result["total_match_count"], "hits": hits,
                **_safe_fields(result, ("updated_at",))}
    except _InvalidCatalog:
        raise ValueError("知見索引の形式が不正です。共有設定・検索項目・重複を点検してください") from None
    except (OSError, ImportError, SyntaxError, ValueError, TypeError, LookupError,
            AttributeError, RecursionError):
        raise ValueError("知見の参照先または要約を確認できません") from None
