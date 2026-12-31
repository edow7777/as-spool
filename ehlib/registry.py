"""Read declarative department contracts only. Nothing here starts a worker."""
from graphlib import CycleError, TopologicalSorter
import json
import ntpath
from pathlib import Path
import re
import stat

ROOT = Path(__file__).resolve().parents[1]
_REQUIRED = {"quality": "cards", "knowledge": "lookup", "audit": "review", "evolution": "candidate"}
_DEPT_PERMISSIONS = {"公開済みの共通事実を読む", "担当範囲の案を返す"}
_BASE = {"id", "name", "version", "role", "when", "inputs", "outputs", "permissions", "depends"}
_REFERENCE_TYPES = {"同梱ファイル"}


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _pairs(entries):
    result = dict(entries)
    _require(len(result) == len(entries), "宣言のキーが重複しています")
    return result


def _entry(path, *, folder=False):
    info = path.lstat()
    valid = (stat.S_ISDIR(info.st_mode) if folder else
             stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    _require(valid and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
             "宣言の格納先にリンクや特殊ファイルがあります")
    return path


def _read(base, relative):
    path = base
    for part in relative.split("/")[:-1]:
        path = _entry(path / part, folder=True)
    body = _entry(path / relative.split("/")[-1]).read_text(encoding="utf-8")
    _require(body.strip(), "空の宣言または手順です")
    return body


def _id(value):
    return (isinstance(value, str) and len(value) <= 64 and not ntpath.isreserved(value)
            and re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", value))


def _text(value):
    return isinstance(value, str) and value.strip() and value.isprintable()


def _validate(spec, *, department=False):
    extra = {"skill", "capability"} if department else {"owner", "source_kind", "reference"}
    _require(isinstance(spec, dict) and spec.keys() == _BASE | extra, "宣言項目の欠落または未対応の指定")
    _require(_id(spec["id"]), "識別子が不正です")
    _require(all(_text(spec[k]) for k in ("name", "role", "when", "version")), "説明が不正です")
    _require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", spec["version"]), "宣言の版が不正です")
    for key in ("inputs", "outputs", "permissions", "depends"):
        items = spec[key]
        _require(isinstance(items, list) and (items or key == "depends")
                 and all(map(_text, items)) and len(items) == len(set(items)), f"{key} の指定が不正です")
    _require(all(map(_id, spec["depends"])), "依存先の指定が不正です")
    if department:
        _require(spec["skill"] == "eh-" + spec["id"], "部門とスキルが一致しません")
        _require(spec["capability"] == _REQUIRED.get(spec["id"], "advice"), "未対応の部門機能です")
        _require(set(spec["permissions"]) == _DEPT_PERMISSIONS, "部門の権限は変更できません")
    else:
        _require(_text(spec["owner"]) and _text(spec["source_kind"])
                 and spec["source_kind"] in _REFERENCE_TYPES, "担当または参照区分が不正です")
        ref = spec["reference"]
        _require(_text(ref) and all(part not in ("", ".", "..") and re.fullmatch(r"[\w.-]+", part)
                                    and not ntpath.isreserved(part) for part in ref.split("/")),
                 "参照はリポジトリ内の相対表記に限ります")
    return spec["id"]


def registry(root: Path = ROOT) -> dict:
    """Discover declarations, validate their graph and return display metadata."""
    try:
        root = _entry(Path(root), folder=True)
        doc = json.loads(_read(root, "registry/components.json"), object_pairs_hook=_pairs)
        _require(isinstance(doc, dict) and doc.keys() == {"schema", "components"}
                 and type(doc["schema"]) is int and doc["schema"] == 1
                 and isinstance(doc["components"], list) and doc["components"], "機能台帳の形式が不正です")
        components, departments = {}, {}
        for item in doc["components"]:
            key = _validate(item)
            _require(key not in components, "機能が重複しています")
            # Declaring a relative path alone is not evidence that its implementation shipped.
            _read(root, item["reference"])
            components[key] = item
        base = _entry(root / "departments", folder=True)
        for folder in sorted(base.iterdir()):
            _require(_id(folder.name), "部門のフォルダ名が不正です")
            _entry(folder, folder=True)
            item = json.loads(_read(folder, "department.json"), object_pairs_hook=_pairs)
            key = _validate(item, department=True)
            _require(key == folder.name and key not in components and key not in departments,
                     "部門名の不一致または重複があります")
            _read(folder, "AGENTS.md")
            _read(folder, f".agents/skills/{item['skill']}/SKILL.md")
            departments[key] = item
        _require(_REQUIRED.keys() <= departments.keys(), "必須部門が不足しています")
        graph = {key: item["depends"] for key, item in (components | departments).items()}
        # A department never needs another department's private response.
        _require(all(set(deps) <= components.keys() for deps in graph.values()),
                 "依存先の欠落または他部門への直接依存があります")
        TopologicalSorter(graph).prepare()
        return {"schema": 1, "components": components, "departments": departments}
    except CycleError:
        raise ValueError("機能の依存が循環しています") from None
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError("機能台帳・部門宣言・部門別の手順を読み取れません") from None
