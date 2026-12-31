"""Exercise status through the CLI and isolated snapshots, without a live journal."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ehlib.board import Board
from ehlib.claims import claim, release
from ehlib.contracts import stamp
from ehlib.demo import sample
from ehlib.director import direct
from ehlib.status_line import status_line
from ehlib.store import Scope
from ehlib.verification import measure


class StatusCommandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state"
        self.board = Board(self.path, scope=Scope("demo", "parent1", "sample"))
        self.doc = dict(sample(), space=self.board.scope.space, signals=["options"],
                        facts=[], request="一覧を更新", assumptions="並び順を維持",
                        workflow="表示を確認", roadmap="提出後に照合")
        del self.doc["audience"]

    def cli(self, *args):
        proc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", ROOT / "eh.py", "--state", self.path,
             "--scope", "demo", "sample", *args], cwd=self.path.parent,
            env=dict(os.environ, CODEX_THREAD_ID="parent1"), text=True,
            encoding="utf-8", capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout

    def line(self, *args):
        output = self.cli("status", "sample", "--line", *args)
        self.assertEqual(len(output.splitlines()), 1)
        self.assertEqual(output.count(" ｜ "), 2)
        return output.strip()

    def offer(self, ticket, **extra):
        self.board.submit(dict(ticket, timing="now", proposal="非表示の回答本文",
                               unknowns="未確認", basis=["brief-request"], **extra))

    def test_m1_to_m6_two_tickets_one_department(self):
        plan = direct(self.board, self.doc)["plan"]
        held = claim(self.board, 1, ["name:example"])["claim_id"]
        a, b = [self.board.pull("sample", 1, "explore", w)["ticket"] for w in ("a", "b")]
        self.assertEqual(self.line(), "a・bの回答が未登録 ｜ 受付中・必須1部門が未決・未解決2票・出力先1件確保中 ｜ 品質検査は必須対象外")
        self.offer(a)
        self.assertIn("親がaの回答を照合。bの回答が未登録", self.line())
        self.board.decide(a["request"], 1, "accept", "受理")
        suffix = " ｜ 受付中・未解決1票・出力先1件確保中 ｜ 品質検査は必須対象外"
        for offered, action in [(False, "bの回答が未登録"), (True, "親がbの回答を照合")]:
            if offered:
                self.offer(b)
            with self.subTest(action=action):
                db = self.path / "exchange.sqlite3"
                before = db.read_bytes()
                view = json.loads(self.cli("status", "sample"))
                self.assertEqual(next(iter(view)), "status_line")
                self.assertEqual(view.pop("status_line"), action + suffix)
                self.assertEqual(self.line(), action + suffix)
                self.assertEqual(view, self.board.status("sample"))
                self.assertEqual(view["direction"], plan)
                self.assertEqual(view["required_missing"], [])
                self.assertEqual(view["unresolved"], [b["request"]])
                self.assertEqual(view["claim_id"], held)
                self.assertEqual(db.read_bytes(), before)
                with self.assertRaises(ValueError):
                    self.board.close("sample", 1, "complete", "未解決")
        self.board.decide(b["request"], 1, "accept", "受理")
        self.assertIn("書き手の停止と確保番号を確認後に解放 ｜ 受付中・未解決0票・出力先1件確保中", self.line())
        self.assertEqual(release(self.board, 1, held), {"released": 1})
        self.board.close("sample", 1, "complete", "受付終了")
        self.assertEqual(self.line(), "新たな依頼は不要 ｜ 受付終了 ｜ 品質検査は必須対象外")
        self.assertEqual(json.loads(self.cli("report", "sample")), self.board.status("sample", details=True))

    def test_s1_old_offer_is_not_a_new_reply(self):
        direct(self.board, self.doc)
        self.offer(self.board.pull("sample", 1, "explore", "old")["ticket"])
        direct(self.board, dict(self.doc, rev=2, event="new"))
        new = self.board.pull("sample", 2, "explore", "a")["ticket"]
        self.offer(new)
        self.board.decide(new["request"], 1, "accept", "新版を確認")
        self.assertEqual(self.line(), "親が旧版の未解決票を確認 ｜ 受付中・未解決1票 ｜ 品質検査は必須対象外")

    def test_fourth_ticket_changes_from_parent_to_worker(self):
        # The same ticket, counts and first three hints, but a different next actor.
        doc = dict(self.doc, signals=["options", "gap"])
        direct(self.board, doc)
        self.offer(self.board.pull("sample", 1, "explore", "prior")["ticket"])
        direct(self.board, dict(doc, rev=2, event="new"))
        self.offer(self.board.pull("sample", 2, "explore", "exp1")["ticket"])
        self.board.pull("sample", 2, "knowledge", "kn1")
        ticket = self.board.pull("sample", 2, "explore", "exp2")["ticket"]
        self.offer(ticket)
        self.board.decide(ticket["request"], 1, "defer", "確認を保留")
        parent = self.line()
        self.board.decide(ticket["request"], 1, "dispute", "追加根拠が必要")
        worker = self.line()
        self.assertNotEqual(parent, worker)
        self.assertEqual(parent.split(" ｜ ")[1:], worker.split(" ｜ ")[1:])
        for line in (parent, worker):
            self.assertIn("親がexp1の回答を照合。kn1の回答が未登録。親が旧版の未解決票を確認", line)
            self.assertIn("未解決4票", line)
        self.assertIn("親の保留", parent)
        self.assertIn("担当の異議再判定", worker)
        self.assertNotIn("親の保留", worker)
        with self.assertRaisesRegex(ValueError, "未照合"):
            self.board.close("sample", 2, "complete", "未解決")

    def plan_check(self, rev=1):
        fact = dict(id="layout", kind="observed", ref="layout-log", note="一覧は二行")
        doc = dict(self.doc, signals=["checks"], facts=[fact], rev=rev, event=f"v{rev}")
        if rev > 1:
            doc["retest"] = ["D03"]
        direct(self.board, doc)
        ticket = self.board.pull("sample", rev, "quality", f"reader{rev}")["ticket"]
        self.assertIn("必須検査は未計画", self.line())
        self.board.draft(dict(ticket, idea="設定を確認", prior="unseen"))
        self.board.pull("sample", rev, "quality", ticket["worker"])
        self.offer(ticket, selection={"ids": ["D03"]})
        self.board.decide(ticket["request"], 1, "accept", "検査を実施")
        self.assertIn("判定保留1件", self.line())
        return ticket

    def pass_check(self, ticket):
        plan = next(j["inspection"] for j in self.board.status("sample", details=True)["jobs"]
                    if j["request"] == ticket["request"])
        fields = dict(case="sample", space=self.board.scope.space, rev=ticket["rev"], request=ticket["request"])
        result = dict(id="D03", by=ticket["worker"], outcome="pass", note="照合した", ref="observed")
        evidence = self.path.parent / "receipt.json"
        observation = dict(result, method="manual", observed=stamp(), criterion=plan["checks"][0]["criterion"])
        evidence.write_text(json.dumps(dict(fields, snapshot=plan["snapshot"], entries=[observation])), "utf-8")
        measure(self.board, dict(fields, entries=[dict(result, depends=["layout"])]), evidence=evidence)

    def test_s5_real_check_and_transient_runtime_note(self):
        self.pass_check(self.plan_check())
        db = self.path / "exchange.sqlite3"
        before = db.read_bytes()
        regular = self.line()
        self.assertIn("現版の必須検査1件合格・実機の確認状況は不明", regular)
        self.assertEqual(self.line("--runtime-pending"),
                         "親が実機確認の根拠を照合 ｜ 受付中・未解決0票 ｜ 現版の必須検査1件合格・実機未確認（申告）")
        self.assertEqual(self.line(), regular)
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual(self.board.status("sample")["verification"]["state"], "verified")

    def test_ce3_runtime_note_does_not_replace_release_conditions(self):
        self.pass_check(self.plan_check())
        held = claim(self.board, 1, ["name:output"])["claim_id"]
        db = self.path / "exchange.sqlite3"
        before = db.read_bytes()
        normal = json.loads(self.cli("status", "sample"))
        flagged = json.loads(self.cli("status", "sample", "--runtime-pending"))
        line = flagged.pop("status_line")
        self.assertEqual(self.line("--runtime-pending"), line)
        self.assertIn("書き手の停止と確保番号を確認後に解放", normal.pop("status_line"))
        self.assertEqual(normal, flagged)
        self.assertEqual(flagged["claim_id"], held)
        self.assertEqual(db.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "release"):
            self.board.close("sample", 1, "complete", "確保中")
        self.assertIn("親が実機確認の根拠を照合。書き手の停止と確保番号を確認後に解放", line)
        self.assertIn("出力先1件確保中", line)

    def test_ce3b_runtime_note_survives_receipt_close_only_for_this_call(self):
        self.pass_check(self.plan_check())
        self.board.close("sample", 1, "complete", "受付の終了")
        db = self.path / "exchange.sqlite3"
        before = db.read_bytes()
        control = self.line()
        self.assertTrue(control.startswith("新たな依頼は不要 ｜ 受付終了"))
        line = self.line("--runtime-pending")
        self.assertEqual(self.line(), control)
        self.assertEqual(db.read_bytes(), before)
        self.assertTrue(line.startswith("親が実機確認の根拠を照合 ｜ 受付終了"), line)
        self.assertIn("実機未確認（申告）", line)
        self.assertNotIn("不要", line)

    def test_ce6_old_verification_remains_open_after_current_pass(self):
        old = self.plan_check()
        self.pass_check(self.plan_check(rev=2))
        view = self.board.status("sample")
        self.assertEqual(view["unresolved"], [old["request"]])
        self.assertEqual(view["verification"]["state"], "verified")
        with self.assertRaisesRegex(ValueError, "未照合"):
            self.board.close("sample", 2, "complete", "旧版未解決")
        self.assertEqual(self.line(), "親が旧版の未解決票を確認 ｜ 受付中・未解決1票 ｜ 現版の必須検査1件合格・実機の確認状況は不明")

    def test_s8_optional_pull_does_not_block_legacy_publication(self):
        self.board.publish(dict(sample(), required=["explore"], audience=["explore", "knowledge"]))
        ticket = self.board.pull("sample", 1, "explore", "a")["ticket"]
        self.board.submit(dict(ticket, basis=["saved"], timing="now", proposal="案", unknowns="なし"))
        self.board.decide(ticket["request"], 1, "accept", "受理")
        self.board.pull("sample", 1, "knowledge", "o")
        self.assertEqual(self.line(), "必須票は処理済み。任意の担当に未提出あり ｜ 受付中・未解決0票 ｜ 品質検査は不明")
        self.board.close("sample", 1, "complete", "任意の票は未提出")


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        row = dict(request="q", worker="reader", department="quality", current=True, state="verifying")
        self.view = dict(state="open", held=0, required_missing=["quality"], unresolved=["q"], jobs=[row],
                         direction=dict(required=["quality"]), verification=dict(
                             state="pending", counts={"pass": 1, "fail": 0, "unknown": 1},
                             missing_retests=[], remeasure=[]))

    def test_s2_s7_disclosure_precedes_every_other_hint(self):
        for state, marker in [("expired", "期限切れ"), ("stopped", "受付中止"), ("complete", "受付終了・期限切れ")]:
            with self.subTest(state=state):
                view = dict(self.view, state=state, expired=True, held=int(state == "expired"))
                line = status_line(view, runtime_pending=True)
                self.assertIn(marker, line)
                self.assertIn("検査情報は非開示", line)
                self.assertNotRegex(line, "判定保留|合格|実機|reader|解放|未解決")
        self.assertIn("書き手の停止と確保の所有者を確認", status_line(dict(state="expired", held=1)))
        self.assertEqual(status_line(dict(state="stopped", held=0)), "再開しない ｜ 受付中止 ｜ 検査情報は非開示")

    def test_s3_failure_outweighs_two_passes(self):
        self.view["verification"].update(state="failed", counts={"pass": 2, "fail": 1, "unknown": 0})
        self.assertEqual(status_line(self.view),
                         "不合格の条件を確認 ｜ 受付中・必須1部門が未決・未解決1票 ｜ 不合格1件、合格2件")

    def test_s4_remeasurement_is_a_subset_and_missing_retests_are_separate(self):
        check = self.view["verification"]
        check["remeasure"] = [dict(request="q", id="k")]
        saved = deepcopy(self.view)
        self.assertIn("該当する検査を再測定", status_line(self.view))
        self.assertIn("判定保留1件（うち要再測定1件）、合格1件", status_line(self.view))
        self.assertEqual(self.view, saved)
        check.update(remeasure=[], missing_retests=["D03"], counts={"pass": 1, "fail": 0, "unknown": 0})
        self.view.update(unresolved=[], required_missing=[], jobs=[])
        self.assertIn("不足する再検査を選定 ｜ 受付中・未解決0票 ｜ 合格1件、再検査未選定1件",
                      status_line(self.view))

    def test_s6_absent_values_are_not_zero_or_optional(self):
        self.assertEqual(status_line(dict(state="open", held=0)),
                         "必要な情報を確認 ｜ 受付の内訳は不明 ｜ 品質検査は不明")
        self.assertIn("品質検査は不明", status_line(dict(self.view, verification=None)))
        del self.view["verification"]
        self.assertIn("品質検査は不明", status_line(self.view))

    def test_s8_nonblocking_optional_ticket_with_explicit_quality_scope(self):
        optional = dict(request="o", department="knowledge", state="pulled", current=True, worker="o")
        done = dict(request="a", department="explore", state="accepted", current=True, worker="a")
        view = dict(state="open", held=0, jobs=[optional, done], unanswered=["knowledge"],
                    required_missing=[], unresolved=[], direction=dict(required=["explore"]), verification=None)
        self.assertEqual(status_line(view), "必須票は処理済み。任意の担当に未提出あり ｜ 受付中・未解決0票 ｜ 品質検査は必須対象外")

    def test_ceiling_dispute_and_withheld_work_are_not_interchangeable(self):
        for state, expected in [("limit", "本人の裁定待ち"), ("disputed", "担当の再判定待ち"),
                                ("queued", "節目で保留票を再照合"), ("deferred", "親が保留した回答を再検討"),
                                ("drafted", "readerの回答が未登録")]:
            with self.subTest(state=state):
                self.view["jobs"][0].update(state=state, current=state != "limit", reply="非開示",
                                             draft="非公開", prior="未確認")
                line = status_line(self.view)
                self.assertIn(expected, line)
                self.assertEqual("本人" in line, state == "limit")
                self.assertNotRegex(line, "非開示|非公開|未確認")

    def test_many_workers_show_counts(self):
        jobs = [dict(self.view["jobs"][0], request=str(i), worker=f"worker-{i}", state="pulled")
                for i in range(50)]
        line = status_line(dict(self.view, jobs=jobs, unresolved=[row["request"] for row in jobs]))
        self.assertIn("回答50件が未登録", line)
        self.assertNotIn("worker-", line)

    def test_shared_worker_needs_department_and_mixed_actions_stay_short(self):
        rows = [dict(request=dept, worker="w", department=dept, current=True, state=state)
                for dept, state in [("explore", "pulled"), ("quality", "offered"), ("audit", "limit"),
                                    ("knowledge", "deferred"), ("evolution", "queued")]]
        view = dict(self.view, jobs=rows, unresolved=[row["request"] for row in rows])
        self.assertIn("本人の裁定待ち。親がquality/wの回答を照合。explore/wの回答が未登録。ほかは内訳を確認",
                      status_line(view))

    def test_ce1d_failure_action_is_visible_beyond_three_hints(self):
        rows = [dict(request=name, worker=name, department=dept, state=state, current=True)
                for name, dept, state in [("exp1", "explore", "offered"), ("kn1", "knowledge", "pulled"),
                                          ("exp2", "explore", "disputed"), ("q1", "quality", "verifying")]]
        self.view["verification"].update(state="failed", counts={"pass": 0, "fail": 1, "unknown": 0})
        required = ["explore", "knowledge", "quality"]
        view = dict(self.view, jobs=rows, unresolved=[r["request"] for r in rows],
                    direction=dict(required=required), required_missing=required)
        actions, receipt, checks = status_line(view).split(" ｜ ")
        self.assertIn("異議は担当の再判定待ち", actions)
        self.assertIn("不合格確認", actions)
        self.assertEqual(receipt, "受付中・必須3部門が未決・未解決4票")
        self.assertEqual(checks, "不合格1件")

    def test_ce1b_and_ce5_all_omitted_kinds_survive_together(self):
        rows = [dict(request=str(i), worker=f"w{i}", department=dept, state=state, current=(i != 3))
                for i, (dept, state) in enumerate([
                    ("audit", "limit"), ("explore", "offered"), ("knowledge", "pulled"),
                    ("quality", "verifying"), ("explore", "disputed"), ("explore", "deferred"),
                    ("knowledge", "queued"), ("quality", "verifying")])]
        self.view["verification"].update(remeasure=[dict(request="7", id="D03")], missing_retests=["D05"])
        required = ["explore", "knowledge", "audit", "quality", "evolution"]
        view = dict(self.view, jobs=rows, unresolved=[r["request"] for r in rows],
                    direction=dict(required=required), required_missing=required)
        actions, receipt, checks = status_line(view, runtime_pending=True).split(" ｜ ")
        self.assertEqual(actions.split("。")[:3], ["本人の裁定待ち", "親がw1の回答を照合", "w2の回答が未登録"])
        for label in ("旧版照合", "担当の異議再判定", "親の保留", "節目の再照合", "再測定", "再検査選定",
                      "evolutionの未回答", "実機照合"):
            self.assertIn(label, actions)
        self.assertEqual(receipt, "受付中・必須5部門が未決・未解決8票")
        self.assertIn("判定保留1件（うち要再測定1件）", checks)
        self.assertIn("再検査未選定1件", checks)
        view["jobs"].reverse()
        self.assertEqual(status_line(view, runtime_pending=True).split(" ｜ ")[0], actions)

    def test_current_pass_and_held_output_cannot_hide_old_work_in_overflow(self):
        rows = [dict(request=str(i), worker=f"w{i}", department=dept, state=state, current=(i != 3))
                for i, (dept, state) in enumerate([
                    ("audit", "limit"), ("explore", "offered"), ("knowledge", "pulled"),
                    ("quality", "verifying"), ("explore", "disputed"), ("quality", "accepted")])]
        required = ["audit", "explore", "knowledge", "evolution", "quality"]
        view = dict(state="open", held=1, jobs=rows, unresolved=[r["request"] for r in rows[:5]],
                    direction=dict(required=required), required_missing=required[:-1],
                    verification=dict(state="verified", counts={"pass": 1, "fail": 0, "unknown": 0},
                                      remeasure=[], missing_retests=[]))
        actions, receipt, checks = status_line(view, runtime_pending=True).split(" ｜ ")
        for label in ("旧版照合", "担当の異議再判定", "evolutionの未回答", "実機照合",
                      "解放は書き手の停止と確保番号の確認後"):
            self.assertIn(label, actions)
        self.assertIn("未解決5票・出力先1件確保中", receipt)
        self.assertEqual(checks, "現版の必須検査1件合格・実機未確認（申告）")

    def test_ce3c_runtime_pending_is_visible_alongside_unregistered_reply(self):
        row = dict(request="k", worker="kn1", department="knowledge", current=True, state="pulled")
        done = dict(self.view["jobs"][0], state="accepted")
        view = dict(self.view, jobs=[row, done], required_missing=["knowledge"], unresolved=["k"],
                    direction=dict(required=["knowledge", "quality"]),
                    verification=dict(state="verified", counts={"pass": 1, "fail": 0, "unknown": 0},
                                      remeasure=[], missing_retests=[]))
        actions, _, checks = status_line(view, runtime_pending=True).split(" ｜ ")
        self.assertIn("kn1の回答が未登録", actions)
        self.assertIn("親が実機確認の根拠を照合", actions)
        self.assertIn("実機未確認（申告）", checks)
        self.assertNotIn("実機確認の根拠を照合", status_line(view))


if __name__ == "__main__":
    unittest.main()
