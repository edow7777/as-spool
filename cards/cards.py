"""Public starter checks. A rendered plan contains no observations."""
from html import escape

LABELS = dict(target="対象", goal="目的", keep="維持する条件", env="環境",
              change="変更点", before="変更前", after="変更後")


def catalog():
    definitions = [
        ("001", "入力と成果物を照合する", "元の項目と出力を一対ずつ対応させ、欠落・重複・意図しない追加を記録する。"),
        ("113", "変更前後の境界条件を比べる", "同じ入力で両方の版を動かし、範囲の両端とその直外の結果を残す。"),
        ("120", "復元を試す", "隔離した複製で変更を戻し、保存済みの値と再起動後の振る舞いを照合する。"),
        ("D03", "保存した設定を読み直す", "変更前の値を控え、保存後に開き直して変更対象と維持対象を別々に確認する。"),
        ("D05", "利用者の入口から結果を確かめる", "通常の操作で一件を処理し、表示や出力が期待と一致するかを記録する。"),
    ]
    return {"items": [dict(id=key, title=title, procedure=procedure)
                      for key, title, procedure in definitions]}


def text(value):
    line = escape(" ".join(value.splitlines()).strip())
    return "".join(chr(92) + c if c in r"\[]()*_`|~" else c for c in line)


def select(data, selection):
    by_id = {row["id"]: row for row in data["items"]}
    if len(by_id) != len(data["items"]) or not set(selection["add"]) <= by_id.keys():
        raise ValueError("検査番号を確認してください")
    return [by_id[key] for key in selection["add"]]


def markdown(data, args):
    rows = select(data, {"add": args.add})
    omit = dict(pair.split("=", 1) for pair in args.omit)
    lines = ["# 作業カルテ　" + text(args.target), "",
             f"未確認 {len(rows) - len(omit)}件　対象外 {len(omit)}件　実測前", ""]
    lines.extend(f"- **{label}**　{text(getattr(args, key))}"
                 for key, label in LABELS.items() if key != "target")
    lines.extend(["", "## 確認方法", ""])
    for row in rows:
        key = row["id"]
        status = "対象外" if key in omit else "未確認"
        lines.append(f"- {key}（{status}）　{row['title']}　{text(omit.get(key, row['procedure']))}")
    lines.extend(["", "## 作業後", "", "各項目の実測結果と根拠、未確認の範囲を記録してください。"])
    return "\n".join(lines)
