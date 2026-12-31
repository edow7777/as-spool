"""Create one new, empty local catalog in an explicitly supplied empty directory."""
from pathlib import Path

from ehlib.notebook import clean, encode, safe_key, stamp
from ehlib.store import directory, plain


def initialize(root: Path, project: str = "work"):
    if not isinstance(root, Path) or not isinstance(project, str):
        raise ValueError("知見フォルダとプロジェクト名を確認してください。")
    directory(root)
    key = safe_key(clean(project, 120))
    if any(root.iterdir()):
        raise ValueError("空の知見フォルダを指定してください。既存の内容は変更しません。")
    files = (("inventory/projects.json", {"format": "ewah-public-v1", "projects": [{"project_key": key, "label": key}]}),
             ("index/insights.json", {"items": [], "updated_at": stamp()}))
    for name, value in files:
        target = root / name
        target.parent.mkdir()
        directory(target.parent)
        plain(target)
        with target.open("xb") as stream:
            stream.write(encode(value))
    return {"projects": 1, "entries": 0}
