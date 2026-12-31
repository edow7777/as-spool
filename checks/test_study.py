"""No amount of later success may erase an observed violation or a stopped comparison."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ehlib.contracts import digest, stamp
from ehlib.holdout import holdout
from ehlib.store import Scope
from ehlib.study import study


class StudyTests(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("demo", "parent", "study")
        pool = dict(seed="fixed", ordinary=4, cases=[
            dict(space="example", case=name, rev=1, event="ordinary", origins=[name], exposure=exposure)
            for name, exposure in (("old", "used"), ("P","unseen"), ("Q","unseen"), ("R","unseen"))])
        self.groups = holdout(pool)["evaluation"]
        self.plan = dict(space=self.scope.space, case="study", rev=1, hypothesis="less-work",
                         ref="source", baseline="v7", candidate="v8", rule="二群で取り違えと追加負担なし",
                         revisit="新たな事例が出たとき", until="2099-01-01T00:00:00Z", pool=pool,
                         pairs=[dict(group=r["group"], conditions=digest(r["case"])) for r in self.groups[:2]],
                         atom=dict(signal="条件が異なる", condition="発行先を追える", check="対応を確認",
                                   counterexample="別人の番号を参照", timing="later"))
        self.ready = study(self.scope, self.plan)

    def record(self, i, cost=3, *, ready=None, **opts):
        ready = ready or self.ready
        common = dict(event="e"+str(i), study=ready["study"], group=self.plan["pairs"][i//2]["group"],
                      ref="r"+str(i), at=stamp(), conditions=self.plan["pairs"][i//2]["conditions"],
                      version=["v7","v8"][i%2], checks=dict(assignment="pass", regression="pass", disclosure="pass"),
                      work=dict(inspect=cost, setup=0, reopen=0))
        return dict(common, **opts)

    def batch(self, costs=(3, 2, 4, 4), **opts):
        return [self.record(i, cost, **opts) for i, cost in enumerate(costs)]

    def apply(self, events, before=None):
        return study(self.scope, self.plan, before or self.ready, events)

    def test_plan_first_then_compare_each_group_with_no_automatic_promotion(self):
        self.assertEqual(self.ready["state"], "ready")
        self.assertEqual(self.ready["remaining"], 4)
        self.assertEqual(self.ready["next"]["version"], "v7")
        self.assertNotIn(self.scope.parent, str(self.ready))
        for costs, effect in (((3,2,4,4),"improved"), ((3,3,4,4),"unchanged"), ((9,1,4,5),"extra_work")):
            events = self.batch(costs)
            middle = self.apply(events[:1])
            self.assertEqual(middle["next"]["version"], "v8")
            self.assertEqual(middle["effect"], "unknown")
            final = self.apply(events[1:], middle)
            self.assertEqual(final["state"], "closed")
            self.assertEqual(final["effect"], effect)
            self.assertEqual(final["remaining"], 0)
            self.assertEqual(final["atom_id"], digest(self.plan["atom"]))
            self.assertFalse(final["automatic_adoption"])
            self.assertEqual(final, self.apply(events))
            self.assertEqual(final, self.apply([], final))

    def test_count_setup_reopening_and_costs_of_a_corrected_execution_error(self):
        events = self.batch()
        events[1]["work"] = dict(inspect=1, setup=1, reopen=2)
        result = self.apply(events)
        self.assertEqual(result["effect"], "extra_work")
        self.assertEqual(result["pairs"][0]["difference"], 1)
        bad = self.record(1, 2, event="attempt", ref="error")
        bad["checks"]["assignment"] = "error"
        start = self.apply([events[0], bad])
        self.assertEqual(start["state"], "retry")
        self.assertEqual(start["retry_of"], "attempt")
        self.assertEqual(start["remaining"], 3)
        rest = self.batch()[1:]
        rest[0].update(retry_of="attempt", fix_ref="repair")
        end = self.apply(rest, start)
        self.assertEqual(end["effect"], "extra_work")
        self.assertEqual(end["measured"][1]["total"], 4)
        self.assertEqual((end["errors"],len(end["history"])), (1,5))
        self.assertEqual(end, self.apply([],end))

    def test_retry_is_global_single_bound_to_same_basis_and_needs_correction(self):
        bad = self.record(0)
        bad["checks"]["disclosure"] = "error"
        ready = self.apply([bad, bad])
        self.assertEqual(ready["duplicates"], 1)
        for retry, reason in ((dict(event="next"),"unverified_retry"),
                              (dict(event="next", retry_of="other", fix_ref="fix"),"unverified_retry"),
                              (dict(event="next", retry_of="e0", fix_ref="fix", conditions=digest("new")),"changed_basis")):
            self.assertIn(reason, self.apply([self.record(0, **retry)], ready)["reasons"])
        fixed = self.record(0, event="fixed", retry_of="e0", fix_ref="repair")
        later = self.record(1)
        later["checks"]["regression"] = "error"
        end = self.apply([fixed, later], ready)
        self.assertEqual(end["state"], "stopped")
        self.assertIn("error_limit", end["reasons"])
        self.assertIsNone(end["next"])
        self.assertEqual(end["errors"], 2)
        self.assertIn("unsolicited_retry", self.apply([fixed])["reasons"])

    def test_failure_error_and_stop_together_keep_all_reasons(self):
        bad = self.record(0, stop=["scope","owner"], checks=dict(assignment="fail",regression="error",disclosure="fail"))
        del bad["work"]
        stopped = self.apply([bad, self.record(1), {"malformed": True}])
        self.assertEqual(stopped["state"], "stopped")
        self.assertEqual(stopped["effect"], "unknown")
        self.assertEqual(stopped["critical"], ["assignment","disclosure"])
        self.assertTrue({"scope","owner","execution_error","missing_work","invalid_event","overrun"}
                        <= set(stopped["reasons"]))
        self.assertEqual(stopped["overrun"], 1)
        self.assertEqual(stopped["remaining"], 4)
        later = self.apply(self.batch(), stopped)
        self.assertEqual(later["critical"], stopped["critical"])
        self.assertIn("conflicting_id", later["reasons"])
        self.assertIsNone(later["next"])
        self.assertEqual(later["history"][0]["ref"], "r0")

    def test_negative_and_undetermined_checks_never_improve(self):
        for key in ("assignment","regression","disclosure"):
            for code in ("fail","unknown"):
                data = self.batch()
                data[-1]["checks"][key] = code
                result = self.apply(data)
                self.assertEqual(result["effect"], "unknown")
                self.assertEqual(result["state"], "stopped")
                self.assertEqual(result["critical"], [key] if code == "fail" else [])
                self.assertEqual(len(result["pairs"]), 1)

    def test_exact_duplicate_conflict_and_extra_attempt_after_closure(self):
        events = self.batch()
        end = self.apply(events + events)
        self.assertEqual(end["effect"], "improved")
        self.assertEqual((end["duplicates"],len(end["measured"])), (4,4))
        again = self.apply(events, end)
        self.assertEqual(again["duplicates"], 8)
        self.assertEqual(len(again["history"]), 4)
        collision = self.apply([dict(events[0], work=dict(inspect=4,setup=0,reopen=0))], end)
        self.assertIn("conflicting_id", collision["reasons"])
        self.assertEqual(collision["effect"], "unknown")
        extra = self.apply([dict(events[0], event="bonus")], end)
        self.assertEqual(extra["overrun"], 1)
        self.assertEqual(extra["effect"], "unknown")
        self.assertEqual(extra["state"], "stopped")

    def test_zero_one_and_partial_group_are_never_success(self):
        self.assertEqual(self.apply([])["effect"], "unknown")
        self.assertEqual(self.apply(self.batch()[:3])["effect"], "unknown")
        partial = deepcopy(self.plan)
        partial["pairs"] = partial["pairs"][:1]
        start = study(self.scope, partial)
        events = self.batch(costs=(5,1),ready=start)
        end = study(self.scope, partial, start, events)
        self.assertEqual(end["state"], "closed")
        self.assertEqual(end["reasons"], ["insufficient_groups"])
        self.assertEqual(end["effect"], "unknown")
        self.assertEqual(study(self.scope,partial,end,events)["state"], "closed")
        partial.update(pairs=[], pool=dict(self.plan["pool"],cases=[]))
        empty = study(self.scope,partial)
        self.assertEqual((empty["state"],empty["effect"],empty["reasons"]), ("stopped","unknown",["no_groups"]))

    def test_no_replanning_or_scope_change_after_looking_at_results(self):
        other = Scope("demo", "another", "study")
        for change in (dict(rule="弱い基準"),dict(rev=2),dict(hypothesis="new"),
                       dict(pool=dict(self.plan["pool"],seed="other")),dict(pairs=list(reversed(self.plan["pairs"])))):
            with self.assertRaises(ValueError):
                study(self.scope, dict(self.plan, **change), self.ready, [])
        for scope in (None, other, Scope("demo","parent","other"), Scope("other","parent","study")):
            with self.assertRaises(ValueError):
                study(scope, self.plan)
        with self.assertRaises(ValueError):
            self.apply([],dict(self.ready,remaining=0))
        with self.assertRaises(ValueError):
            self.apply([self.record(0)] * 129)
        with self.assertRaises(ValueError):
            study(self.scope,self.plan,self.ready)
        self.assertIn("invalid_event",self.apply([self.record(0,study=digest("other"))])["reasons"])

    def test_no_related_group_repeated_group_extra_group_or_out_of_order_entry(self):
        used = next(r["group"] for r in holdout(self.plan["pool"])["selected"] if r["role"] == "discovery")
        a,b = self.plan["pairs"]
        for wrong in ([a,a], [a,b,a], [a,dict(b,conditions=a["conditions"])],
                      [dict(a,group=used)], [dict(a,conditions="unknown")]):
            with self.assertRaises(ValueError):
                study(self.scope, dict(self.plan,pairs=wrong))
        for row in (self.record(1), self.record(0,group=self.groups[-1]["group"]),
                    self.record(0,conditions=digest("other")), self.record(0,version="v9")):
            self.assertIn("changed_basis", self.apply([row])["reasons"])

    def test_expiry_owner_authority_or_budget_close_immediately(self):
        for reason in ("owner","scope","budget"):
            stop = dict(event="halt", study=self.ready["study"], ref="stop", at=stamp(), stop=[reason])
            part = self.apply([stop])
            self.assertEqual(part["reasons"], [reason])
            self.assertFalse(self.apply(self.batch(), part)["measured"])
        with patch("ehlib.study.stamp",return_value=self.plan["until"]):
            self.assertIn("expired",self.apply([])["reasons"])
            self.assertIn("expired",study(self.scope,self.plan)["reasons"])
            self.assertFalse(self.apply(self.batch())["measured"])
        for at in ("2001-01-01T00:00:00Z", "2100-01-01T00:00:00Z"):
            self.assertIn("invalid_time",self.apply([self.record(0,at=at)])["reasons"])

    def test_malformed_observations_cannot_be_echoed_or_turn_missing_costs_into_zero(self):
        for work in (None, {"private":"private-message"}, dict(setup=-1,inspect=0,reopen=0),
                     dict(setup=True,inspect=1,reopen=0), dict(setup=0,inspect=1)):
            result = self.apply([self.record(0,work=work)])
            self.assertEqual(result["state"], "stopped")
            self.assertIn("missing_work",result["reasons"])
            self.assertNotIn("private-message",str(result))
        for invalid in (None, {}, self.record(0,ref="https://invalid.example"),
                        self.record(0,checks={}), self.record(0,extra=True)):
            result = self.apply([invalid])
            self.assertIn("invalid_event",result["reasons"])
            self.assertFalse(result["history"])
            self.assertEqual(self.apply([self.record(0)], result)["state"], "stopped")

    def test_cli_sealed_followup_uses_no_live_board(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def put(name, obj):
                p = root / name
                p.write_text(json.dumps(obj, ensure_ascii=False),encoding="utf8")
                return p
            def cli(expected, *args):
                result = subprocess.run([sys.executable, "-B", "-X", "utf8", ROOT / "eh.py",
                                         "--state", root / "unused", "--scope", "demo", "study", "study",
                                         root / "plan", *args], env=dict(os.environ,CODEX_THREAD_ID="parent"),
                                        capture_output=True, text=True, encoding="utf8",timeout=30)
                self.assertEqual(result.returncode, expected, result.stderr or result.stdout)
                self.assertFalse((root / "unused").exists())
                return json.loads(result.stdout) if result.stdout else None
            put("plan", self.plan)
            ready = cli(0)
            path = put("ready",ready)
            events = self.batch(ready=ready)
            self.assertEqual(cli(0,"--before",path,"--events",put("observed",events))["effect"],"improved")
            events[0]["checks"]["regression"] = "fail"
            self.assertEqual(cli(1,"--before",path,"--events",put("error",events))["critical"],["regression"])
            self.assertIsNone(cli(2,"--before",path))

    def assert_same_delivery(self, rows):
        """Compare the complete sealed output, including counts, against every contiguous partition."""
        whole = self.apply(rows)
        for mask in range(1, 1 << (len(rows)-1)):
            left, latest = 0, self.ready
            for cut in range(1, len(rows)+1):
                if cut == len(rows) or mask & (1 << (cut-1)):
                    latest = self.apply(rows[left:cut], latest)
                    left = cut
            self.assertEqual(latest, whole, (mask, whole["reasons"], latest["reasons"]))
        return whole

    def halt(self, why="owner"):
        return dict(event="halt",study=self.ready["study"],at=self.ready["started"],ref="halted",stop=[why])

    def test_overrun_replay_is_not_a_second_overrun(self):
        extra = self.record(0, event="late", ref="private-ref")
        end = self.assert_same_delivery([self.halt(), extra, extra])
        self.assertEqual((end["overrun"],end["duplicates"]), (1,1))
        self.assertEqual(end["reasons"], ["overrun","owner"])
        self.assertEqual(end["history"], [self.halt()])
        self.assertNotIn("private-ref", str(end))
        self.assertFalse(end["measured"])
        self.assertIsNone(end["next"])

    def test_changed_overrun_still_conflicts_after_a_save(self):
        extra = self.record(0, event="late")
        end = self.assert_same_delivery([self.halt(), extra, dict(extra, work=dict(extra["work"],inspect=4))])
        self.assertIn("conflicting_id", end["reasons"])
        self.assertEqual((end["overrun"],end["duplicates"]), (1,0))
        self.assertEqual(end["effect"], "unknown")

    def test_same_incomplete_cost_is_a_duplicate_even_after_redaction(self):
        row = self.record(0, work=dict(inspect=1,setup=0))
        end = self.assert_same_delivery([row, row])
        self.assertEqual(end["duplicates"], 1)
        self.assertEqual(end["reasons"], ["missing_work"])
        self.assertNotIn("work", end["history"][0])

    def test_different_incomplete_costs_cannot_merge_after_redaction(self):
        row = self.record(0, work=dict(inspect=1,setup=0))
        absent = {k:v for k,v in row.items() if k != "work"}
        for other in (absent, dict(row,work=None), dict(row,work={"inspect":2,"setup":0})):
            for a,b in ((row,other),(other,row)):
                end = self.assert_same_delivery([a,b])
                self.assertIn("conflicting_id", end["reasons"])
                self.assertIn("missing_work", end["reasons"])
                self.assertEqual(end["duplicates"], 0)

    def test_conflicting_critical_reports_are_visible_in_both_orders(self):
        good = self.record(0)
        for kind in ("assignment","regression","disclosure"):
            bad = dict(good, checks=dict(good["checks"], **{kind:"fail"}))
            for a,b in ((good,bad),(bad,good)):
                end = self.assert_same_delivery([a,b])
                self.assertEqual(end["conflicting_critical"], [kind])
                self.assertIn("重大違反の申告",end["warning"])
                self.assertEqual(end["critical"], [] if a is good else [kind])
                self.assertIn("conflicting_id",end["reasons"])
                self.assertEqual(end["history"], [a])
                self.assertEqual((end["state"],end["effect"],end["next"]), ("stopped","unknown",None))
                self.assertEqual(self.apply([],end),end)


    def test_all_nine_endings_keep_distinct_ids_and_same_id_collisions_apart(self):
        good = self.record(0)
        ends = [[self.halt(why)] for why in ("owner","scope","budget")]
        ends += [[dict(good,checks=dict(good["checks"], **{k:"fail"}))] for k in good["checks"]]
        ends += [[dict(good,checks=dict(good["checks"], assignment="unknown"))],
                 [{k:v for k,v in good.items() if k != "work"}], self.batch()]
        late = self.record(0, event="late")
        for start in ends:
            for last, count, dup, conflict in ((late,1,1,False), (dict(late,ref="changed"),1,0,True),
                                               (dict(late,event="other"),2,0,False)):
                result = self.assert_same_delivery([*start,late,last])
                self.assertEqual((result["overrun"],result["duplicates"]), (count,dup))
                self.assertEqual("conflicting_id" in result["reasons"], conflict)
                self.assertEqual(result["state"], "stopped")
                self.assertEqual(result["effect"], "unknown")
                self.assertEqual(len(result["measured"]), 4 if len(start)==4 else 0)
                self.assertIsNone(result["next"])

    def test_redaction_preserves_the_original_digest_and_never_echoes_bad_costs(self):
        row = self.record(0)
        absent = {k:v for k,v in row.items() if k!="work"}
        self.assertEqual(self.assert_same_delivery([absent,absent])["duplicates"], 1)
        for malformed in (None,{"private":"do-not-copy"},dict(inspect=1,setup=0),dict(inspect=-1,setup=0,reopen=0),
                          dict(inspect=True,setup=0,reopen=0),dict(inspect=1000001,setup=0,reopen=0)):
            bad = dict(row,work=malformed)
            duplicate = self.assert_same_delivery([bad,bad])
            self.assertEqual(duplicate["duplicates"], 1)
            self.assertEqual(duplicate["reasons"], ["missing_work"])
            self.assertNotIn("do-not-copy",json.dumps(duplicate))
            for stream in ([bad,absent],[absent,bad]):
                conflict = self.assert_same_delivery(stream)
                self.assertIn("conflicting_id",conflict["reasons"])
                self.assertEqual(conflict["duplicates"],0)

    def test_replay_metadata_is_only_needed_for_non_reconstructible_records(self):
        events = self.batch()
        self.assertNotIn("replay",self.ready)
        self.assertNotIn("replay",self.apply(events))
        self.assertNotIn("replay",self.assert_same_delivery([events[0],events[0]]))
        normal = self.assert_same_delivery([events[0],dict(events[0],ref="changed")])
        self.assertEqual(normal["reasons"],["conflicting_id"])
        self.assertNotIn("conflicting_critical",normal)
        late = self.record(0,event="unlisted-id",ref="unlisted-source",work={"secret":"unlisted-body"})
        stopped = self.apply([self.halt(),late])
        self.assertEqual(len(stopped["replay"]),1)
        self.assertNotIn("unlisted-",json.dumps(stopped))
        other_plan = dict(self.plan,hypothesis="other")
        other = study(self.scope,other_plan)
        other_stop = dict(self.halt(),study=other["study"])
        other_late = dict(late,study=other["study"])
        second = study(self.scope,other_plan,other,[other_stop,other_late])
        self.assertTrue(stopped["replay"].keys().isdisjoint(second["replay"]))

    def test_overrun_and_redacted_critical_reports_survive_repeated_saves(self):
        clean = self.record(0)
        risk = dict(clean,checks=dict(assignment="fail",regression="error",disclosure="fail"))
        later = dict(clean,checks=dict(clean["checks"],regression="fail"))
        for rows in ([self.halt(),risk,clean], [self.halt(),clean,risk],
                     [dict(clean,work=None),risk], [dict(risk,work=None),clean]):
            result = self.assert_same_delivery(rows)
            self.assertEqual(result["conflicting_critical"], ["assignment","disclosure"])
            end = self.apply([later],result)
            self.assertEqual(end["conflicting_critical"],["assignment","disclosure","regression"])
            self.assertEqual(self.apply([],end),end)
            self.assertEqual(end["critical"],result["critical"])
            self.assertEqual(end["effect"], "unknown")
            self.assertEqual(end["measured"], [])

    def test_foreign_and_invalid_reports_cannot_raise_a_local_critical_alert(self):
        good = self.record(0)
        risk = dict(good,checks=dict(good["checks"],disclosure="fail"))
        for bad in (dict(risk,study=digest("another")),dict(risk,version=None),
                    dict(risk,ref="https://example.invalid"),dict(risk,checks=dict(risk["checks"],extra="pass"))):
            result = self.assert_same_delivery([good,bad])
            self.assertEqual(result["reasons"],["invalid_event"])
            self.assertNotIn("conflicting_critical",result)
            self.assertNotIn("warning",result)
            self.assertEqual(result["critical"],[])
            self.assertNotIn("example.invalid",str(result))

    def test_legacy_receipts_do_not_guess_lost_ids_or_costs(self):
        def legacy(result):
            prior = {k:v for k,v in result.items() if k not in ("receipt","replay")}
            return dict(prior,receipt=digest(prior))
        good = self.record(0)
        self.assertEqual(self.apply([good],legacy(self.apply([good])))["duplicates"],1)
        for start in ([self.halt(),good], [dict(good,work=None)]):
            prior = legacy(self.apply(start))
            result = self.apply([start[-1]],prior)
            self.assertIn("replay_incomplete",result["reasons"])
            self.assertIn("未照合",result["replay_notice"])
            self.assertNotIn("conflicting_id",result["reasons"])
            self.assertEqual((result["overrun"],result["duplicates"]), (prior["overrun"],0))
            self.assertEqual(result,self.apply([],result))
            self.assertEqual((result["state"],result["effect"],result["next"]),("stopped","unknown",None))
        known = self.apply([self.halt()],legacy(self.apply([self.halt(),good])))
        self.assertEqual(known["duplicates"],1)
        redacted = legacy(self.apply([dict(good,work=None)]))
        bad = dict(good,work=None,checks=dict(good["checks"],disclosure="fail"))
        self.assertEqual(self.apply([bad],redacted)["conflicting_critical"],["disclosure"])
        self.assertIn("conflicting_id",self.apply([good],redacted)["reasons"])

    def test_replay_bound_preserves_known_ids_and_never_counts_unknown_ones(self):
        first = self.record(0,checks=dict(assignment="fail",regression="fail",disclosure="fail"))
        latest = self.apply([self.halt()])
        for block in range(4):
            events = [dict(first,event="late-"+str(128*block+i)) for i in range(128)]
            latest = self.apply(events,latest)
        self.assertEqual((latest["overrun"],len(latest["replay"])),(512,512))
        self.assertNotIn("replay_limit",latest["reasons"])
        self.assertEqual(self.apply([],latest),latest)
        known = events[-1]
        unknown = dict(first,event="beyond")
        limited = self.apply([unknown,unknown,known,dict(known,ref="different")],latest)
        self.assertIn("replay_limit",limited["reasons"])
        self.assertIn("未照合",limited["replay_notice"])
        self.assertEqual(limited["conflicting_critical"],sorted(first["checks"]))
        self.assertEqual((limited["overrun"],limited["duplicates"]),(512,1))
        self.assertEqual(limited["history"],[self.halt()])
        self.assertEqual(limited["measured"],[])
        self.assertIsNone(limited["next"])
        self.assertEqual(self.apply([],limited),limited)
        self.assertNotIn("beyond",str(limited))
        self.assertLess(len(json.dumps(limited,ensure_ascii=False,indent=2).encode("utf8")),262144)

    def test_invalid_replay_receipts_and_history_after_stop_are_rejected(self):
        row = self.record(0,work=None)
        saved = self.apply([row])
        key, proof = next(iter(saved["replay"].items()))
        with self.assertRaises(ValueError):
            self.apply([],dict(saved,replay={}))
        for changes in (dict(replay={}),dict(replay={key:dict(proof,failed=["regression"])}),
                        dict(replay={key:dict(proof,fingerprint="bad")}),dict(overrun=1),
                        dict(replay={key:dict(proof,raw="private")}),dict(conflicting_critical=["assignment"]),
                        dict(history=[*saved["history"],self.record(1)])):
            data = {k:v for k,v in dict(saved,**changes).items() if k!="receipt"}
            with self.assertRaises(ValueError):
                self.apply([],dict(data,receipt=digest(data)))
        end = self.apply(self.batch())
        data = {k:v for k,v in end.items() if k!="receipt"}
        data["history"].append(self.record(0,event="fifth"))
        with self.assertRaises(ValueError):
            self.apply([],dict(data,receipt=digest(data)))

    def test_cli_disputed_failures_always_exit_one_and_other_conflicts_exit_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def put(name, data):
                path = root / name
                path.write_text(json.dumps(data,ensure_ascii=False), encoding="utf8")
                return path
            cmd = [sys.executable,"-B","-X","utf8",ROOT/"eh.py","--state",root/"unused",
                   "--scope","demo","study","study",put("plan",self.plan),"--before",put("ready",self.ready)]
            good = self.record(0)
            for kind in (*good["checks"],None):
                other = (dict(good,checks=dict(good["checks"],**{kind:"fail"}))
                         if kind else dict(good,ref="changed"))
                for events in ([good,other],[other,good]):
                    proc = subprocess.run([*cmd,"--events",put("events",events)],
                                          env=dict(os.environ,CODEX_THREAD_ID="parent"),timeout=30,
                                          capture_output=True,text=True,encoding="utf8")
                    self.assertEqual(proc.returncode,1 if kind else 2,proc.stderr or proc.stdout)
                    result = json.loads(proc.stdout)
                    self.assertEqual(result,self.apply(events))
                    self.assertEqual(result.get("conflicting_critical",[]),[kind] if kind else [])
                    self.assertFalse((root/"unused").exists())


class StudyQualityTests(unittest.TestCase):
    record = StudyTests.record
    apply = StudyTests.apply
    halt = StudyTests.halt
    assert_same_delivery = StudyTests.assert_same_delivery

    def setUp(self):
        StudyTests.setUp(self)
        self.old = self.ready
        self.plan = deepcopy(self.plan)
        self.plan.update(schema="study-2", minimum=dict(calls=1, documents=1), exclusions="事前使用済みを除く")
        for pair, order in zip(self.plan["pairs"], ("AB", "BA")):
            pair.update(order=order, expected=dict(normal="pass", defect="stop"))
        self.ready = study(self.scope, self.plan)

    def observations(self):
        return [self.record(i, version=version, actual=dict(normal="pass", defect="stop"),
                            work=dict(calls=n, documents=n, inspect=1, setup=0, reopen=0,
                                      returns=0, interventions=0, rejections=0))
                for i, (version, n) in enumerate(zip(("v7", "v8", "v8", "v7"), (4, 2, 3, 4)))]

    def test_line_reads_both_schemas_without_promoting_unmeasured_work(self):
        from ehlib.study_quality import summary_line
        legacy = StudyTests()
        legacy.setUp()
        prior = legacy.apply(legacy.batch())
        self.assertEqual(prior["effect"], "improved")
        self.assertIn("手間は減少", summary_line(prior))
        self.assertIn("品質は未測定", summary_line(prior))
        self.assertNotIn("改善候補", summary_line(prior))
        self.assertEqual(prior, legacy.apply([], prior))
        events = self.observations()
        yes = self.apply(events)
        self.assertIn("この比較では改善候補", summary_line(yes))
        self.assertIn("実用効果は未確認", summary_line(yes))
        events[1]["actual"]["defect"] = "pass"
        self.assertIn("見逃し 0/2→1/2", summary_line(self.apply(events)))
        self.assertIn("悪化", summary_line(self.apply(events)))
        events[0].pop("actual")
        self.assertNotIn("改善候補", summary_line(self.apply(events)))
        for row in events:
            row.pop("actual", None)
        line = summary_line(self.apply(events))
        self.assertIn("見逃し 未測定→未測定", line)
        self.assertIn("誤停止 未測定→未測定", line)
        self.assertNotIn("0/2", line)

    def test_line_is_read_only_and_never_replaces_a_json_write(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            plan = root / "plan"
            before = root / "previous"
            plan.write_text(json.dumps(self.plan), "utf8")
            before.write_text(json.dumps(self.apply(self.observations())), "utf8")
            prior = before.read_bytes()
            args = [sys.executable, "-B", "-X", "utf8", ROOT / "eh.py", "--scope", "demo", "study",
                    "study", plan, "--before", before, "--line"]
            opts = dict(capture_output=True, env=dict(os.environ, CODEX_THREAD_ID="parent"), timeout=30)
            shown = subprocess.run(args, **opts)
            self.assertEqual(shown.returncode, 0, shown.stderr)
            self.assertIn("この比較では改善候補", shown.stdout.decode("utf8"))
            self.assertEqual(len(shown.stdout.splitlines()), 1)
            self.assertEqual(subprocess.run([*args, "--events", plan], **opts).returncode, 2)
            self.assertEqual(before.read_bytes(), prior)

    def test_counterbalanced_pairs_and_frozen_goals(self):
        events = self.observations()
        result = self.assert_same_delivery(events)
        self.assertEqual([p["difference"]["calls"] for p in result["pairs"]], [-2, -1])
        self.assertEqual((result["work_effect"], result["quality"], result["assessment"]),
                         ("improved", "maintained", "candidate"))
        self.assertFalse(result["automatic_adoption"])
        self.assertEqual(result["scores"]["candidate"]["correct"], 4)
        self.assertEqual(result["scores"]["baseline"]["expected"], 4)
        self.assertEqual(self.apply([], result), result)
        self.assertIn("changed_basis", self.apply([events[0], events[1], events[3]])["reasons"])
        for change in (dict(exclusions="変更"), dict(minimum=dict(calls=2, documents=1)),
                       dict(pairs=list(reversed(self.plan["pairs"])))):
            with self.assertRaises(ValueError):
                study(self.scope, dict(self.plan, **change), self.ready, [])
        with self.assertRaises(ValueError):
            self.apply([], self.old)
        a, b = self.plan["pairs"]
        for change in (dict(schema="study-3"), dict(minimum=dict(calls=True, documents=1)),
                       dict(pairs=[a]), dict(pairs=[a, dict(b, order="AB")]),
                       dict(pairs=[a, dict(b, expected=dict(x="maybe"))])):
            with self.assertRaises(ValueError):
                study(self.scope, dict(self.plan, **change))

    def test_known_harm_precedes_missing_metrics_or_outcomes(self):
        for key, wrong, metric in (("normal", "stop", "false_stops"), ("defect", "pass", "misses")):
            events = self.observations()
            events[2]["actual"][key] = wrong
            events[0].pop("actual")
            events[2].pop("work")
            end = self.assert_same_delivery(events)
            self.assertEqual((end["quality"], end["assessment"]), ("degraded", "degraded"))
            self.assertEqual(end["scores"]["candidate"][metric], 1)
            self.assertEqual(end["scores"]["baseline"]["unknown"], 2)
            self.assertEqual(end["pairs"][1]["regressions"], [key])
            events[3]["stop"] = ["budget"]
            self.assertEqual(self.apply(events)["assessment"], "stopped")

    def test_separate_burdens_and_missing_denominators(self):
        for field in ("documents", "calls", "reopen", "interventions", "returns", "inspect", "setup", "rejections"):
            rows = self.observations()
            del rows[1]["work"][field]
            self.assertEqual(self.apply(rows)["assessment"], "unknown")
            rows[1]["work"][field] = rows[0]["work"][field] + 1
            self.assertNotEqual(self.apply(rows)["assessment"], "candidate")
        rows = self.observations()
        rows[1]["work"]["documents"] = 4
        self.assertEqual(self.apply(rows)["assessment"], "inconclusive")
        rows[1]["work"] = rows[0]["work"].copy()
        rows[2]["work"] = rows[3]["work"].copy()
        self.assertEqual(self.apply(rows)["work_effect"], "unchanged")
        rows = self.observations()
        for row in rows:
            row.pop("actual")
        end = self.apply(rows)
        self.assertEqual((end["work_effect"], end["quality"], end["assessment"]),
                         ("improved", "unknown", "unknown"))
        for pair in self.plan["pairs"]:
            pair["expected"] = {"normal":"pass"}
        self.ready = study(self.scope, self.plan)
        rows = self.observations()
        for row in rows:
            del row["actual"]["defect"]
        self.assertEqual(self.apply(rows)["assessment"], "unknown")

    def test_conflict_overrun_retry_and_capacity(self):
        rows = self.observations()
        good = rows[0]
        bad = dict(good, checks=dict(good["checks"], regression="fail"))
        for a, b in ((bad, good), (good, bad)):
            end = self.assert_same_delivery([a, b])
            self.assertEqual(end["conflicting_critical"], ["regression"])
            self.assertEqual(end["assessment"], "stopped")
        failed = dict(rows[1], event="attempt", checks=dict(good["checks"], assignment="error"))
        rows[1].update(retry_of="attempt", fix_ref="repair")
        end = self.assert_same_delivery([good, failed, *rows[1:]])
        self.assertEqual(end["pairs"][0]["difference"]["calls"], 0)
        self.assertNotEqual(end["assessment"], "candidate")
        for block in range(4):
            end = self.apply([dict(bad, event=f"late-{block}-{i}") for i in range(128)], end)
        self.assertEqual(len(end["replay"]), 512)
        self.assertLess(len(json.dumps(end, ensure_ascii=False, indent=2).encode()), 262144)
        self.assertEqual(self.apply([], end), end)

    def test_improvement_threshold_and_no_tradeoff_across_examples(self):
        rows = self.observations()
        rows[0]["actual"]["normal"] = "stop"
        self.assertEqual(self.apply(rows)["quality"], "improved")
        rows[1]["actual"]["defect"] = "pass"
        self.assertEqual(self.apply(rows)["quality"], "degraded")
        rows = self.observations()
        rows[2]["work"]["rejections"] = 1
        rows[1]["work"]["inspect"] = None
        self.assertEqual(self.apply(rows)["assessment"], "degraded")
        self.plan["minimum"]["calls"] = 2
        self.ready = study(self.scope, self.plan)
        end = self.apply(self.observations())
        self.assertEqual((end["work_effect"], end["assessment"]), ("improved", "inconclusive"))

    def test_unknown_ids_unsafe_values_and_changed_design(self):
        row = self.observations()[0]
        for actual in ({"new":"pass"}, {"normal":"private-value"}, []):
            end = self.apply([dict(row, actual=actual)])
            self.assertEqual(end["reasons"], ["invalid_event"])
            self.assertNotIn("private-value", str(end))
        malformed = dict(row, work={"documents":"private-value"})
        end = self.assert_same_delivery([malformed, malformed])
        self.assertEqual(end["duplicates"], 1)
        self.assertEqual(end["assessment"], "stopped")
        self.assertNotIn("private-value", str(end))
        start = deepcopy(self.ready)
        start["design"][0]["expected"]["normal"] = "stop"
        del start["receipt"]
        with self.assertRaises(ValueError):
            self.apply([], dict(start, receipt=digest(start)))

    def test_cli_save_and_resume_without_board(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def put(name, data):
                path = root / name
                path.write_text(json.dumps(data), encoding="utf8")
                return path
            def cli(*args):
                process = subprocess.run([sys.executable, "-B", "-X", "utf8", ROOT / "eh.py",
                                          "--state", root / "unused", "--scope", "demo", "study", "study",
                                          put("plan", self.plan), *args],
                                         env=dict(os.environ, CODEX_THREAD_ID="parent"),
                                         capture_output=True, text=True, encoding="utf8", timeout=30)
                self.assertEqual(process.returncode, 0, process.stderr or process.stdout)
                self.assertFalse((root / "unused").exists())
                return json.loads(process.stdout)
            self.ready = cli()
            rows = self.observations()
            mid = cli("--before", put("start", self.ready), "--events", put("events", rows[:2]))
            self.assertEqual(mid["next"]["version"], "v8")
            end = cli("--before", put("middle", mid), "--events", put("events", rows[2:]))
            self.assertEqual(end, self.apply(rows))
            self.assertEqual(end["assessment"], "candidate")
