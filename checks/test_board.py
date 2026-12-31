"""Regression tests for publication, desk advice, version changes and handover."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ehlib.board import Board
from ehlib.contracts import read_data, unpack
from ehlib.demo import demo, make_index, sample
from ehlib.learning import candidates, learn
from ehlib.store import transaction


class BoardTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.b = Board(self.root / "state")
        self.doc = sample()
        self.audit = "audit"

    def start(self, *departments, **values):
        doc = dict(self.doc, **values)
        if departments:
            doc["audience"] = list(departments)
            doc["facts"] = self.doc["facts"][:2]
        self.b.publish(doc)
        return doc

    def pull(self, department="audit", worker="a", rev=1):
        return self.b.pull("sample", rev, department, worker)["ticket"]

    def offer(self, t, timing="now", **extra):
        if t["department"] in ("quality", "audit"):
            self.b.draft(dict(**t, idea="independent", prior="unseen"))
        data = dict(**t, basis=["saved"], timing=timing, proposal="hint", unknowns="scope")
        return self.b.submit({**data, **extra})

    def report(self):
        return self.b.status("sample", details=True)

    def update(self, **values):
        return self.b.publish(dict(dict(case="sample", rev=1, source="parent", event="observed",
                                        observed=sample()["observed"], facts=[
                                            dict(id="late", ref="after", kind="observed", note="追加確認")]),
                                   **values), True)

    def test_demo(self):
        run = demo()
        self.assertEqual(run["inspection_ids"], ["D03", "D05"])
        self.assertFalse(run["inspection_measured"])
        self.assertEqual(run["feedback"], ["release", "dispute", "revise", "accept"])
        self.assertEqual(run["candidate_count"], 1)
        self.assertEqual(run["external_sent"], 0)
        self.assertEqual(run["exchange"], "complete")

    def test_receipt_replay_and_collision(self):
        doc = self.start()
        self.assertTrue(self.b.publish(doc)["duplicate"])
        for update in (dict(doc, project="unrelated"), dict(doc, case="foo"),
                       dict(doc, rev=3, event="next"), dict(doc, rev=2, event="next", source="new")):
            with self.assertRaises(ValueError):
                self.b.publish(update)
        self.assertEqual(len(self.report()["history"]), 1)
        self.update()
        self.assertTrue(self.update()["duplicate"])
        for args in ({"event": "different"}, {"source": "other"}, {"facts": sample()["facts"]}):
            with self.assertRaises(ValueError):
                self.update(**args)

    def test_reject_unknown_and_private(self):
        for values in ({"event": "../store"}, {"source": "sk-aaaaaaaaaaaa"},
                       {"goal": "file:///my-folder"}, {"keep": "tool@example.invalid"},
                       {"goal": "https://example.invalid"}, {"project": r"C:\records"},
                       {"target": "beta\nmessage"}, {"request_ref": "secret=thing"}, {"rev": True},
                       {"raw": "full"}, {"audience": []}, {"audience": ["unknown"]},
                       {"facts": []}, {"observed": "2099-05-01T00:00:00Z"},
                       {"until": "2001-01-01T00:00:00Z"}):
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    self.b.publish(dict(self.doc, **values))
        with self.assertRaises(ValueError):
            unpack('{"abc":1,"abc":2}')
        with self.assertRaises(ValueError):
            unpack('{"a":NaN}')
        path = self.root / "too-large"
        path.write_bytes(b"x" * 262145)
        with self.assertRaises(ValueError):
            read_data(path)

    def test_unknown_database_untouched(self):
        root = self.root / "state"
        root.mkdir()
        db = root / "exchange.sqlite3"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE unrelated (name TEXT)")
        con.commit()
        con.close()
        prior = db.read_bytes()
        with self.assertRaises(ValueError):
            self.start()
        self.assertEqual(prior, db.read_bytes())

    def test_optional_missing_is_visible_but_does_not_block(self):
        self.start("audit", "explore", required=["audit"])
        self.pull("explore")
        self.offer(self.pull(), "none")
        out = self.b.close("sample", 1, "complete", "必須の照合を終えた")
        self.assertEqual(out["unanswered"], ["explore"])
        self.assertEqual(out["required_missing"], [])

    def test_unresolved_optional_advice_is_not_dropped(self):
        self.start("audit", "explore", required=["audit"])
        self.offer(self.pull("explore"))
        self.offer(self.pull(), "none")
        with self.assertRaises(ValueError):
            self.b.close("sample", 1, "complete", "未解決のまま")

    def test_expiry_and_status(self):
        end = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        doc = self.start("audit", until=end)
        self.offer(self.pull())
        with self.assertRaises(ValueError):
            self.b.publish({k: v for k, v in dict(doc, rev=2, event="later").items() if k != "until"})
        with patch("ehlib.board.stamp", return_value="2099-12-31T00:00:00Z"):
            self.assertEqual(self.report()["state"], "expired")
            self.assertNotIn("reply", self.report()["jobs"][0])
            self.assertFalse(self.b.inbox("audit", "a"))
            with self.assertRaises(ValueError):
                self.pull()

    def test_only_visible_changes_invalidate(self):
        self.start()
        self.assertEqual(self.b.inbox("audit", "a")[0]["state"], "unread")
        t = self.pull()
        k = self.pull("knowledge")
        self.assertNotIn("past", json.dumps(self.b.pull("sample", 1, "audit", "a")))
        self.update(facts=[dict(id="k", ref="k-ref", note="追加", kind="reported", audience=["knowledge"])])
        self.assertEqual(self.pull(), t)
        self.assertNotEqual(self.pull("knowledge"), k)
        with self.assertRaises(ValueError):
            self.offer(k)
        with self.assertRaises(ValueError):
            self.offer(t, basis=["past"])
        with self.assertRaises(ValueError):
            self.pull("explore")

    def test_wrong_assignment_and_missing_draft(self):
        self.start("audit")
        t = self.pull()
        for key, value in (("worker", "other"), ("rev", True), ("case", "other"),
                           ("department", "quality"), ("request", "bogus")):
            with self.assertRaises(ValueError):
                self.b.draft(dict(t, **{key: value}, idea="opaque", prior="unknown"))
        data = dict(**t, timing="now", basis=["saved"], proposal="指摘", unknowns="未確認")
        with self.assertRaises(ValueError):
            self.b.submit(data)
        self.b.submit(dict(data, urgent="次に展開するため"))
        self.assertEqual(self.report()["jobs"][0]["prior"], "unknown")
        with self.assertRaises(ValueError):
            self.b.submit(dict(data, proposal="different"))

    def test_late_queue_disclosure_and_self_resolution(self):
        self.start("audit")
        a, b = self.pull(), self.pull(worker="b")
        self.offer(a, "later", proposal="secret-marker")
        self.offer(b, "later", proposal="marker-2")
        self.assertNotIn("secret-marker", json.dumps(self.report()))
        self.assertNotIn("independent", json.dumps(self.report()))
        with self.assertRaises(ValueError):
            self.b.decide(a["request"], 1, "accept", "not-yet")
        released = dict(**a, action="release", reason="未解決", proposal="画面で確認する案",
                        unknowns="実測", basis=["screen"])
        self.b.recheck(released)
        self.b.recheck(released)
        self.b.recheck(dict(**b, action="resolved", reason="自力で修正した"))
        report = self.report()
        self.assertNotIn("marker", json.dumps(report))
        public = next(j for j in report["jobs"] if j["request"] == a["request"])
        self.assertEqual(public["reply"]["timing"], "now")
        self.assertEqual([a["request"]], report["unresolved"])
        self.b.decide(a["request"], 1, "already", "照合済み")
        self.b.close("sample", 1, "complete", "終了")
        self.assertEqual(self.b.inbox("audit", "a"), [])
        with self.assertRaises(ValueError):
            self.b.feedback(a["request"])

    def test_new_fact_cannot_silence_old_concern(self):
        self.start("audit")
        a = self.pull()
        self.offer(a, "later")
        self.update()
        with self.assertRaises(ValueError):
            self.b.recheck(dict(**a, action="resolved", reason="古いまま"))
        b = self.pull()
        self.offer(b, "none")
        with self.assertRaises(ValueError):
            self.b.reconcile(a["request"], b["request"], "古い根拠だけ")
        with self.assertRaises(ValueError):
            self.b.close("sample", 1, "complete", "未照合")
        c = self.pull(worker="c")
        self.offer(c, "none", basis=["late"])
        self.b.reconcile(a["request"], c["request"], "新証拠を確認し解消")
        self.assertEqual(self.report()["unresolved"], [])
        self.b.close("sample", 1, "complete", "確認した")

    def test_revision_invalidates_old_work(self):
        doc = self.start("audit")
        a = self.pull()
        self.offer(a)
        self.b.publish(dict(doc, rev=2, event="next"))
        with self.assertRaises(ValueError):
            self.b.decide(a["request"], 1, "accept", "旧判定")
        old = self.report()["jobs"][0]
        self.assertFalse(old["current"])
        self.assertNotIn("reply", old)
        b = self.pull(rev=2)
        self.offer(b, "none")
        self.b.reconcile(a["request"], b["request"], "改版した同条件で解消を確認")
        self.b.close("sample", 2, "complete", "助言の確認")

    def test_alternate_worker_and_policy(self):
        self.start("quality")
        a = self.pull("quality")
        self.b.draft(dict(**a, idea="first", prior="unseen"))
        b = self.pull("quality", "b")
        self.offer(b, "none", selection={"ids": ["D05"]})
        with self.assertRaises(ValueError):
            self.b.close("sample", 1, "complete", "元担当未提出")
        self.b.replace(a["request"], b["request"], "担当交代")
        with self.assertRaises(ValueError):
            self.b.feedback(a["request"])
        self.b.depts["quality"]["version"] = "2.0.0"
        with self.assertRaises(ValueError):
            self.b.close("sample", 1, "complete", "旧手順のまま")
        c = self.pull("quality", "b")
        self.assertNotEqual(c["request"], b["request"])
        self.offer(c, "none", selection={"ids": ["D05"]})
        self.b.close("sample", 1, "complete", "再読取済み")

    def test_local_disagreement_not_counted_as_external(self):
        self.start("explore")
        t = self.pull("explore")
        self.offer(t)
        for n in range(1, 7):
            self.b.decide(t["request"], n, "dispute", "反例")
            response = dict(**t, round=n, action="maintain", basis=["saved"], reason="根拠確認")
            self.b.respond(response)
            self.assertEqual(self.b.respond(response)["round"], n + 1)
        self.b.decide(t["request"], 7, "defer", "事実を確認中")
        with self.assertRaises(ValueError):
            self.b.decide(t["request"], 6, "accept", "旧判定")
        self.assertEqual(self.report()["desk_count"], 0)
        self.b.decide(t["request"], 7, "dispute", "反例を追加")
        self.b.respond(dict(**t, round=7, action="withdraw", basis=["screen"], reason="対象外だった"))
        self.b.close("sample", 1, "complete", "撤回")

    def test_desk_ordinal_is_per_case_and_separate(self):
        doc = self.start("audit")
        t = self.pull()
        self.offer(t, desk={"ordinal": 4, "ref": "published-4"})
        self.b.decide(t["request"], 1, "dispute", "実機条件が違う")
        self.b.respond(dict(**t, round=1, action="maintain", basis=["screen"], reason="照合結果",
                            desk={"ordinal": 5, "ref": "published-5"}))
        self.assertEqual(self.b.decide(t["request"], 2, "dispute", "なお不一致")["state"], "limit")
        self.b.publish(dict(doc, rev=2, event="revision-2"))
        u = self.pull(rev=2)
        for ordinal in (1, 5, 6):
            with self.assertRaises(ValueError):
                self.offer(u, desk={"ordinal": ordinal, "ref": "retry"})
        self.offer(u, "none")
        with self.assertRaises(ValueError):
            self.b.reconcile(t["request"], u["request"], "上限未解決")
        with self.assertRaises(ValueError):
            self.b.close("sample", 2, "complete", "保留中")
        self.b.adjudicate(t["request"], "owner-ref", "本人が本件を保留終了と裁定")
        self.b.close("sample", 2, "complete", "受付のみ終了")
        self.assertEqual(self.report()["desk_count"], 5)

    def test_trace_stays_unknown_without_evidence(self):
        self.start("evolution")
        t = self.pull("evolution")
        self.offer(t, "none")
        self.b.close("sample", 1, "complete", "受付終了")
        data = dict(**t, atom=dict(signal="中間結果", condition="利用が必要", check="入口を試す",
                                   counterexample="保存だけを調べる", timing="later"),
                    evidence=dict(ref="save-log", origin="owner", effect="unknown", reason="不明"))
        self.assertFalse(learn(self.b, data)["duplicate"])
        self.assertTrue(learn(self.b, data)["duplicate"])
        for bad in ({"ref": "missing"}, {"effect": "changed"}, {"origin": "silence"}):
            with self.assertRaises(ValueError):
                learn(self.b, dict(data, evidence={**data["evidence"], **bad}))
        with self.assertRaises(ValueError):
            learn(self.b, dict(data, evidence=dict(data["evidence"], effect="changed", change_ref="view-check")))
        change = dict(data, evidence=dict(data["evidence"], effect="changed", change_ref="save-log",
                                          reason="操作を追加"))
        self.assertTrue(learn(self.b, change)["follow_up"])
        self.assertTrue(learn(self.b, change)["duplicate"])
        public = candidates(self.b)
        self.assertEqual(public[0]["count"], 1)
        self.assertNotIn("save-log", json.dumps(public))
        self.assertEqual(candidates(self.b, True)[0]["evidence"][0]["effect"], "unknown")
        self.assertEqual(self.report()["state"], "complete")

    def test_desk_limit_also_freezes_another_disputed_ticket(self):
        doc = self.start("audit")
        old = self.pull(worker="first")
        self.offer(old, desk={"ordinal": 4, "ref": "opinion4"})
        self.b.decide(old["request"], 1, "dispute", "異議は未解決")
        other = self.pull(worker="second")
        self.offer(other, "none", desk={"ordinal": 5, "ref": "opinion5"})
        self.assertEqual(self.b.inbox("audit", "first")[0]["state"], "limit")
        self.assertEqual(self.b.feedback(old["request"])["state"], "limit")
        with self.assertRaises(ValueError):
            self.b.respond(dict(**old, round=1, action="withdraw", basis=["saved"], reason="担当が撤回"))
        self.b.publish(dict(doc, rev=2, event="new"))
        new = self.pull(rev=2)
        self.offer(new, "none")
        with self.assertRaises(ValueError):
            self.b.reconcile(old["request"], new["request"], "未解決のまま終了")
        with self.assertRaises(ValueError):
            self.b.close("sample", 2, "complete", "誤った完了")
        self.b.adjudicate(old["request"], "owner-decision", "本人が終了を判断")
        self.b.close("sample", 2, "complete", "本人による裁定を記録済み")

    def test_expiry_after_closure_blocks_content_and_candidate_evidence(self):
        end = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        self.start("evolution", until=end)
        t = self.pull("evolution")
        self.offer(t, "none")
        self.b.close("sample", 1, "complete", "記録に残る理由")
        learn(self.b, dict(**t, atom=dict(signal="記録", condition="使用条件", check="操作する",
                 counterexample="記録だけ", timing="now"),
                 evidence=dict(ref="save-log", origin="next-turn", effect="unknown", reason="未計測")))
        self.assertTrue(candidates(self.b, True))
        with patch("ehlib.board.stamp", return_value="2099-12-31T23:59:59Z"):
            report = self.report()
            self.assertEqual(report["state"], "complete")
            self.assertTrue(report["expired"])
            self.assertNotIn("reply", report["jobs"][0])
            self.assertNotIn("history", report)
            self.assertEqual(candidates(self.b, True), [])
            self.assertEqual(candidates(self.b), [])

    def test_stopping_is_not_success_or_permission_to_compare(self):
        self.start("quality")
        a,b = self.pull("quality"), self.pull("quality", "b")
        for t in (a,b):
            self.offer(t, selection={"ids": ["D03"]})
        self.b.close("sample", 1, "stopped", "参照終了")
        self.assertNotIn("reply", self.report()["jobs"][0])
        self.assertEqual(len(self.report()["unresolved"]), 2)
        with self.assertRaises(ValueError):
            self.b.compare(a["request"], b["request"])

    def test_old_journal_normalised_without_mutating_it_on_read(self):
        self.start("audit")
        t = self.pull()
        self.offer(t, desk={"ordinal": 4, "ref": "note4"})
        self.b.decide(t["request"], 1, "dispute", "異議の記録")
        self.offer(self.pull(worker="extra"), "none", desk={"ordinal": 5, "ref": "note5"})
        # Reproduce the previous release's persisted state without installing it.
        with transaction(self.b.path) as con:
            case = json.loads(con.execute("SELECT data FROM cases").fetchone()[0])
            case["jobs"][t["request"]]["state"] = "disputed"
            con.execute("UPDATE cases SET data=?", (json.dumps(case),))
        file = self.b.path / "exchange.sqlite3"
        prior = file.read_bytes()
        self.assertEqual(self.b.feedback(t["request"])["state"], "limit")
        self.assertEqual(file.read_bytes(), prior)
        self.b.adjudicate(t["request"], "actual-reply", "本人が争点を確認した")
        self.assertEqual(self.b.feedback(t["request"])["state"], "owner-closed")


if __name__ == "__main__":
    unittest.main()
