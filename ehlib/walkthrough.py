"""A disposable, two-job walkthrough. Real file IO, with a simulated owner."""
from pathlib import Path
from tempfile import TemporaryDirectory

from .contracts import require, unpack
from .demo import demo
from .handoff import propose, selected
from .inbox import handle, tool
from .notebook import Book, encode
from .workspace import CODE, backup, create, restore


def run():
    sample = (CODE / "dot" / "提案例.json").read_text(encoding="utf-8")
    project = "work"
    proposal = unpack(sample)
    # Both saved versions preserve count. Only stable IDs preserve the selection.
    with TemporaryDirectory(prefix="ewah-demo-") as tmp:
        base = Path(tmp)
        rows = ["A", "B"]
        f = base / "selection.json"
        f.write_bytes(encode({"row": 0, "id": rows[0]}))
        rows.reverse()
        saved = unpack(f.read_bytes())
        wrong = rows[saved["row"]]
        right = next(row for row in rows if row == saved["id"])
        require(wrong != saved["id"] == right, "並べ替えの例を再現できませんでした。")
        root = create(base / "lab")
        lookup = lambda p: tool(p, "ewah_lookup", {"project": project, "query": proposal["title"]})["hits"]
        require(not lookup(root), "初期状態が空ではありません。")
        receipt = propose(root, project, sample)
        require(receipt["state"] == "pending" and not lookup(root), "未確認の案が反映されています。")
        preview = handle(root, None, dict(action="proposal_preview", project=project, proposal=receipt["proposal"]))
        require(not lookup(root), "確認画面でコツ帳が変わりました。")
        handle(root, None, dict(action="apply", project=project, token=preview["token"]))
        hit, = lookup(root)
        handoff = selected(root, project, [hit["id"]])
        require(handoff["items"][0]["resolution"] == proposal["resolution"], "選択内容が一致しません。")
        snapshot = backup(root)
        clone = restore(root, snapshot.name) / "knowledge"
        require(lookup(clone) == [hit], "別の保存先で復元できませんでした。")
        undo = handle(root, None, dict(action="preview", project=project, revision=Book(root, project).revision,
                                       reason="合成デモを初期状態に戻す", undo=True))
        handle(root, None, dict(action="apply", project=project, token=undo["token"]))
        require(not lookup(root) and lookup(clone) == [hit], "取り消し後の分離に失敗しました。")
        workflow = demo()
    return {"mode": "offline-synthetic", "owner": "本人の確認を模擬", "order": {"expected": "A",
            "by_row": wrong, "by_id": right}, "hits": {"empty": 0, "pending": 0, "approved": 1,
            "after_undo": 0, "restored_copy": 1}, "next_job": handoff["items"][0]["resolution"],
            "workflow": workflow, "temporary_files_removed": not base.exists(), "external_sent": 0}
