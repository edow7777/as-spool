"""An offline end-to-end demonstration; all participants here are fixtures."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .board import Board
from .contracts import require
from .learning import candidates, learn


def sample():
    return dict(case="sample", rev=1, source="parent", event="opening",
                observed="2026-01-01T00:00:00Z", request_ref="request-1", project="demo",
                target="更新後の一覧", goal="一覧から更新項目を開ける", keep="手動設定を残す",
                next="展開前の確認", audience=["knowledge", "quality", "audit", "evolution"],
                facts=[dict(id="saved", ref="save-log", kind="reported", note="保存は成功したとの報告"),
                       dict(id="screen", ref="view-check", kind="unknown", note="実画面は未確認"),
                       dict(id="past", ref="group-summary", kind="reported",
                            note="項目の対応が以前ずれた", audience=["knowledge"])])


def make_index(root):
    for name, doc in {
        "inventory/projects.json": {"format": "ewah-public-v1", "projects": [{"project_key": "demo", "label": "demo"}]},
        "index/insights.json": {"items": [
            dict(id="entry-1", project_key="demo", title="設定の維持", keywords=["設定"],
                 scope="表示更新", claim="件数が同じでも対応先が異なる場合がある",
                 resolution="設定値と対応先を比較する", status="historical",
                 markdown_path="example.md", source_thread_ids=[], observed_at="2026-01-01",
                 evidence_level="example", unknowns=["現版の表示"])],
             "updated_at": "2026-01-01"},
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def demo():
    with TemporaryDirectory(prefix="ewah-demo-") as directory:
        temp = Path(directory)
        b = Board(temp / "state")
        data = sample()
        b.publish(data)
        require(b.publish(data)["duplicate"], "再送の照合に失敗")
        def pull(dept, worker):
            return b.pull("sample", 1, dept, worker)
        def offer(ticket, suggestion, **kwargs):
            return b.submit({**ticket, "timing": "now", "basis": ["saved", "screen"],
                             "proposal": suggestion, "unknowns": "実物は未確認", **kwargs})

        packet = pull("quality", "worker-a")
        require([v["id"] for v in packet["view"]["facts"]] == ["saved", "screen"],
                "公開範囲が一致しません")
        plan, reference = packet["ticket"], pull("quality", "worker-b")["ticket"]
        audit, lookup = pull("audit", "desk")["ticket"], pull("knowledge", "search")["ticket"]
        b.draft(dict(**plan, prior="unseen", idea="設定と表示を分ける"))
        b.draft(dict(**reference, prior="unseen", idea="利用者の入口と保護値を照合"))
        b.draft(dict(**audit, prior="unseen", idea="private-draft-1"))
        make_index(temp / "example")
        hits = b.lookup(lookup["request"], temp / "example", ["設定"])
        require(hits["total_match_count"] == 1, "知見の照合に失敗")
        offer(lookup, "件数に加えて対応先も照合してみるのはどうだろう", basis=["past"])
        offer(plan, "設定と利用画面の両方を確認してみるのはどうだろう",
              selection={"ids": ["D03", "D05"]})
        offer(reference, "利用者の入口と手動設定を比べてみるのはどうだろう",
              selection={"ids": ["D05", "D03"]})
        compared = b.compare(plan["request"], reference["request"])
        offer(audit, "second-check", timing="later", unknowns="private-detail-1")
        before = b.status("sample", details=True)
        require("second-check" not in json.dumps(before), "保留中の内容が開示されています")
        b.recheck(dict(**audit, action="release", reason="工程末も利用画面の検査が残った",
                       proposal="保存の成功から利用可能と扱ってよいのでは", basis=["saved"],
                       unknowns="実画面は未確認"))
        b.decide(audit["request"], 1, "dispute", "保存ログは画面から読めることを保証しない")
        opposed = b.feedback(audit["request"])
        require(opposed["state"] == "disputed", "異議が届いていません")
        b.respond(dict(**audit, round=1, action="revise", basis=["saved", "screen"],
                       reason="別々の成功条件だった", proposal="表示確認の結果を待ってみては",
                       unknowns="利用画面での動作"))
        for ticket in (lookup, plan, reference, audit):
            b.decide(ticket["request"], 2 if ticket == audit else 1, "accept", "提案だけを受理")
        evolution = pull("evolution", "stocktake")["ticket"]
        offer(evolution, "保存から利用まで別々に確認する条件を候補に残す", timing="none")
        closed = b.close("sample", 1, "complete", "助言の受け渡しを終了")
        learn(b, dict(**evolution, atom=dict(signal="中間工程の成功", condition="利用者の操作が目的",
                     check="利用者の入口から開く", counterexample="保存の成否だけを問う", timing="later"),
                     evidence=dict(ref="save-log", origin="department", effect="unknown",
                                   reason="実物への効果は未観測")))
        answers = b.status("sample", details=True)
        quality = next(x for x in answers["jobs"] if x["request"] == plan["request"])
        return {"mode": "offline-synthetic", "case": closed["case"], "advice_only": True,
                "visible_facts": len(packet["view"]["facts"]), "total_facts": len(data["facts"]),
                "summaries": len(hits["hits"]), "inspection_ids": quality["plan"]["ids"],
                "inspection_measured": quality["measured"], "self_report": compared["both_self_report_unseen"],
                "feedback": next([m["action"] for m in j["dialogue"]] for j in answers["jobs"]
                         if j["request"] == audit["request"]),
                "candidate_count": len(candidates(b)), "exchange": closed["state"],
                "external_sent": 0}
