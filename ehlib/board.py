"""Publish a version, pull a restricted view, return advice, retain disagreements."""
from uuid import uuid4

from .adapters import cards_render, knowledge_summary
from .case_rules import (PENDING, SETTLED, blockers, fresh, match, policy_matches,
                         shown, ticket, visible)
from .contracts import (TICKET, audit_notes, code, count, digest, fields, instant, many,
                        note, require, stamp, validate_event, validate_facts)
from .routing_log import admit
from .store import apply_ceiling, by_request, checked_record, find, owner, save, transaction
from . import case_rules, director, verification


# Keep the original call signatures and a single board clock for all clients.
def expired(case):
    return case_rules.expired(case, clock=stamp)


def live(case):
    return case_rules.live(case, clock=stamp)


def guard(case, rev):
    return case_rules.guard(case, rev, clock=stamp)


def active(case, job):
    return case_rules.active(case, job, clock=stamp)


def log_reply(job, result, reason, **extra):
    job.setdefault("messages", []).append(dict(at=stamp(), action=result, reason=reason, **extra))


def evidence(case, job, basis):
    view = visible(case, job["department"])
    if job.get("premises_only"):
        view = director.premises_view(view)
    many(basis, {f["id"] for f in view["facts"]})


def full_issued(case, worker):
    # A new ticket, revision or role does not unteach an earlier recipient.
    return any(j["worker"] == worker and not j.get("premises_only")
               for j in case["jobs"].values())


class Board:
    _expired = staticmethod(expired)
    _guard = staticmethod(guard)
    _active = staticmethod(active)

    def __init__(self, path, departments=None, *, scope=None):
        if departments is None:
            from .registry import registry
            departments = registry()["departments"]
        self.path = path
        self.depts = departments
        self.scope = scope

    def _job(self, con, key):
        return by_request(con, key, scope=self.scope)

    def publish(self, data, observation=False, *, directed=False):
        if isinstance(data, dict) and "sources" in data:
            from .work_review import with_sources
            data = with_sources(data)
        validate_event(data, self.depts, observation)
        require(not directed or not observation, "観測で担当は変更できません")
        if self.scope:
            self.scope.key(data["case"])
            require(observation or data["project"] == self.scope.project, "案件のプロジェクトが一致しません")
        with transaction(self.path, create=not observation) as con:
            source = self.scope.key(data["case"]) + ":" + data["source"] if self.scope else data["source"]
            key = source, data["event"]
            record = con.execute("SELECT hash FROM events WHERE source=? AND id=?", key).fetchone()
            h = digest({"directed": data} if directed else data)
            if record:
                require(record[0] == h, "同じ更新元と更新IDに異なる内容があります")
                find(con, data["case"], scope=self.scope)  # A lost journal is not a successful retry.
                return {"case": data["case"], "rev": data["rev"], "duplicate": True}
            case = find(con, data["case"], optional=True, scope=self.scope)
            prior = verification.summary(case, self.depts) if case else None
            if observation:
                require(case, "初版を発行してください")
                guard(case, data["rev"])
                cur = case["current"]
                require(data["source"] in [cur["source"], *cur.get("contributors", [])],
                        "宣言された観測元ではありません")
                ids = validate_facts(data["facts"], cur["audience"])
                require(not cur.get("directed") or not any(k.startswith("brief-") for k in ids),
                        "予約された brief- 以外の根拠番号を指定してください")
                require(not any(f["id"] in ids for e in case["updates"] if e["rev"] == cur["rev"]
                                for f in e["facts"]), "既存の根拠IDとは別の番号を指定してください")
            else:
                admit(con, data["audience"], case)
                bindings = director.review_change(case, data, directed, self.depts, prior)
                if case:
                    cur = case["current"]
                    guard(case, data["rev"] - 1)
                    require(all(data[k] == cur[k] for k in ("project", "source")),
                            "発行元とプロジェクトは同じ案件内で変更できません")
                    if "until" in cur:
                        require("until" in data and instant(data["until"]) <= instant(cur["until"]),
                                "再発行で期限を延長できません")
                else:
                    require(data["rev"] == 1, "初版は1です")
                    case = dict(state="open", updates=[], jobs={}, history=[])
                    if self.scope:
                        case["space"] = self.scope.space
                case["current"] = {k: v for k, v in data.items() if k != "facts"}
                if directed:
                    case["current"]["directed"] = True
                    case["ordered_handoff"] = True
                    if bindings:
                        case["current"]["retest_definitions"] = bindings
                guard(case, data["rev"])
            case["updates"].append(data)
            if prior:
                verification.hold_stale(case, prior["remeasure"], self.depts)
            con.execute("INSERT INTO events VALUES(?,?,?)", (*key, h))
            save(con, case, "observe" if observation else "publish", source=data["source"], event=key[1])
            return {"case": data["case"], "rev": data["rev"], "duplicate": False, **blockers(case, self.depts)}

    def pull(self, case_id, rev, department, worker, *, since=None, premises=False):
        require(code(department) in self.depts, "部門が見つかりません")
        code(worker)
        with transaction(self.path) as con:
            case = find(con, case_id, scope=self.scope)
            guard(case, rev)
            view = visible(case, department)
            require(not premises or (since is None and case["current"].get("directed")),
                    "独立案用の前提取得は direct で始めた案件に使います。差分と併用できません")
            route = director.route_of(case)
            # Keep a worker's opt-in on new observations of the same revision.
            guarded = bool(route and (department in route["independent"] or any(
                other["rev"] == rev and other["department"] == department
                and other["worker"] == worker and (other.get("premises_only")
                                                   or other.get("draft_before_workflow"))
                for other in case["jobs"].values())))
            fingerprint = digest(view)
            spec = self.depts[department]
            job = next((j for j in case["jobs"].values()
                        if j["department"] == department and j["worker"] == worker
                        and j["snapshot"] == fingerprint and policy_matches(j, self.depts)
                        and j["state"] != "replaced"), None)
            if not job:
                token = uuid4().hex
                job = dict(case=case_id, rev=rev, department=department, worker=worker,
                           request=token, snapshot=fingerprint, state="pulled", round=0,
                           seen={f["id"]: digest(f) for f in view["facts"]},
                           capability=spec["capability"], policy=spec["version"])
                if premises or guarded:
                    job["premises_only"] = True
                    case["ordered_handoff"] = True
                con.execute("INSERT INTO requests VALUES(?,?)", (token, owner(case_id, self.scope)))
                case["jobs"][token] = job
                save(con, case, "pull", token)
            self._policy(job)
            packet = dict(ticket=ticket(job), state=job["state"], snapshot=fingerprint, view=view,
                          skill=spec["skill"], policy=job["policy"])
            # A subsequent ordinary pull must not switch a restricted ticket
            # to full access until this very ticket has a committed draft.
            locked = (guarded or job.get("premises_only")) and "draft" not in job
            if premises or locked:
                require(since is None, "独立案の確定前に差分は取得できません")
                if job.get("premises_only") and not case.get("ordered_handoff"):
                    case["ordered_handoff"] = True
                    save(con, case, "guard-handoff", job["request"])
                packet["view"] = director.premises_view(view)
                packet["premises_only"] = True
                packet["full_previously_issued"] = full_issued(case, worker)
                packet["draft_required"] = bool(locked and job["state"] == "pulled")
                packet.pop("snapshot")  # Not a baseline for subsequent deltas.
                return packet
            if job.get("premises_only"):
                require(since is None, "初案の後は通常の pull で手順と区切りを確認してください")
                job.pop("premises_only")
                save(con, case, "full-view", job["request"])
            if since is not None:
                prior = case["jobs"].get(code(since))
                require(prior and prior["department"] == department and prior["worker"] == worker
                        and not prior.get("premises_only") and prior["state"] != "replaced"
                        and policy_matches(prior, self.depts),
                        "同じ案件、部門、担当、手順の受け渡し番号を指定します")
                director.reduce_view(case, packet, prior)
            return packet

    def _policy(self, job):
        require(policy_matches(job, self.depts) and job["state"] != "replaced",
                "担当部門が無効または手順の版が変わっています")

    def draft(self, data):
        fields(data, TICKET + ("prior", "idea"))
        require(data["prior"] in ("unseen", "known", "unknown"), "他の見解を見たか記録してください")
        note(data["idea"])
        with transaction(self.path) as con:
            case, job = self._job(con, data["request"])
            active(case, job)
            self._policy(job)
            match(job, data)
            if "draft" in job:
                require(job["draft"] == data, "初案は上書きできません")
            else:
                require(job["state"] == "pulled", "初案の受け付けは終了しています")
                # For review only an opaque reference to the private draft is allowed.
                if job["capability"] == "review":
                    code(data["idea"])
                job.update(state="drafted", draft=data, earlier_full=full_issued(case, job["worker"]))
                if job.get("premises_only"):
                    job["draft_before_workflow"] = True
                    case["ordered_handoff"] = True
                save(con, case, "draft", job["request"], prior=data["prior"])
            return shown(job)

    def lookup(self, request, index, queries):
        with transaction(self.path, write=False) as con:
            case, job = self._job(con, request)
            active(case, job)
            self._policy(job)
            require(job["capability"] == "lookup" and job["state"] in ("pulled", "drafted"),
                    "知見部門が案を返す前だけ検索できます")
            require(not job.get("premises_only"), "初案の後に手順と区切りを取得して知見を照合してください")
            project = case["current"]["project"]
        # No catalog, query text or private summary is stored in the exchange.
        result = knowledge_summary(index, project, queries)
        with transaction(self.path) as con:
            case, job = self._job(con, request)
            active(case, job)
            require(job["state"] in ("pulled", "drafted"), "受け付けは終了しています")
            save(con, case, "lookup", request, matches=result["total_match_count"])
            return {"request": request, "project": project, **result}

    def submit(self, data):
        fields(data, TICKET + ("timing", "basis", "proposal", "unknowns"), ("selection", "urgent", "desk"))
        timing = data["timing"]
        require(timing in ("now", "later", "none"), "通知時期を確認してください")
        note(data["proposal"])
        note(data["unknowns"])
        with transaction(self.path) as con:
            case, job = self._job(con, data["request"])
            active(case, job)
            self._policy(job)
            match(job, data)
            if "reply_hash" in job:
                require(digest(data) == job["reply_hash"], "返答済みです。異議か新しい観測を使ってください")
                return shown(job)
            require(job["state"] in ("pulled", "drafted"), "この応答は受け付けられません")
            if job.get("premises_only"):
                require("urgent" in data, "通常の pull で実際の手順と区切りを照合してから回答します")
            evidence(case, job, data["basis"])
            if "urgent" in data:
                require(timing == "now" and "draft" not in job, "緊急の初報だけ初案を省略できます")
                note(data["urgent"])
            elif job["capability"] in ("cards", "review"):
                require("draft" in job, "先に独立案または非公開案の参照番号を記録してください")
            if job["capability"] == "cards":
                require("selection" in data, "検査選定が必要です")
                audit_notes(data["selection"])
                cards_render(data["selection"], case["current"])
                if verification.expected(case):
                    require("skip" not in data["selection"] and timing == "now",
                            "必要な実測を含む検査案を now で提示します")
            else:
                require("selection" not in data, "この部門から検査選定を受け付けられません")
            if timing == "later" and job["capability"] == "review":
                for field in ("proposal", "unknowns"):
                    code(data[field])
            self._record_desk(case, job, data)
            job.update(reply=data, reply_hash=digest(data), round=1,
                       state={"later": "queued", "now": "offered", "none": "clear"}[timing])
            save(con, case, "submit", job["request"], timing=timing)
            return shown(job)

    def recheck(self, data):
        fields(data, TICKET + ("action", "reason"), ("proposal", "unknowns", "basis"))
        action = data["action"]
        require(action in ("release", "resolved"), "照合結果は release または resolved です")
        note(data["reason"])
        with transaction(self.path) as con:
            case, job = self._job(con, data["request"])
            active(case, job)
            self._policy(job)
            match(job, data)
            if "recheck_hash" in job:
                require(digest(data) == job["recheck_hash"], "異なる照合が記録されています")
                return shown(job)
            require(job["state"] == "queued", "照合待ちではありません")
            if action == "resolved":
                fields(data, TICKET + ("action", "reason"))
                job["state"] = "withdrawn"
            else:
                fields(data, TICKET + ("action", "reason", "proposal", "unknowns", "basis"))
                evidence(case, job, data["basis"])
                job["reply"].update(timing="now", proposal=note(data["proposal"]), unknowns=note(data["unknowns"]),
                                    basis=data["basis"])
                job["state"] = "offered"
            job["recheck"] = action
            job["recheck_hash"] = digest(data)
            log_reply(job, action, data["reason"])
            save(con, case, action, job["request"])
            return shown(job)

    def decide(self, request, turn, action, reason, *, expect_plan=None):
        target = {"accept": "accepted", "already": "already", "dispute": "disputed", "defer": "deferred"}
        require(action in target, "判断を確認してください")
        note(reason)
        with transaction(self.path) as con:
            case, job = self._job(con, request)
            active(case, job)
            self._policy(job)
            require(job["round"] == count(turn) and job["state"] in ("offered", "deferred"),
                    "未提示、判断済みまたは応答の版が違います")
            require(job["state"] != target[action], "同じ判断を重ねられません")
            job["state"] = target[action]
            if action in ("accept", "already"):
                verification.activate(case, job)
            log_reply(job, action, reason)
            save(con, case, action, request)
            if expect_plan is not None:
                require(action == "accept" and "inspection" in job,
                        "条件の同時登録は現版の品質検査を受理するときだけ指定します")
                return verification.accept_plan(self, con, request, expect_plan)
            return shown(job)

    def respond(self, data):
        fields(data, TICKET + ("round", "action", "basis", "reason"),
               ("proposal", "unknowns", "selection", "desk"))
        action = data["action"]
        require(action in ("maintain", "revise", "withdraw"), "再判定を確認してください")
        note(data["reason"])
        with transaction(self.path) as con:
            case, job = self._job(con, data["request"])
            active(case, job)
            self._policy(job)
            match(job, data)
            if job.get("response_hash") == digest(data):
                return shown(job)
            require(job["state"] == "disputed" and job["round"] == count(data["round"]),
                    "異議が未着、上限到達または古い応答です")
            evidence(case, job, data["basis"])
            if action == "revise":
                require("proposal" in data and "unknowns" in data, "修正した案と未確認点が必要です")
                old = job["reply"].copy()
                job["reply"].update(proposal=note(data["proposal"]), unknowns=note(data["unknowns"]),
                                    basis=data["basis"])
                if job["capability"] == "cards":
                    require("selection" in data, "修正版の検査選定が必要です")
                    audit_notes(data["selection"])
                    cards_render(data["selection"], case["current"])
                    require(not verification.expected(case) or "skip" not in data["selection"],
                            "品質計画の修正には実施する検査を指定してください")
                    job["reply"]["selection"] = data["selection"]
                else:
                    require("selection" not in data, "担当範囲外の選定です")
                job.setdefault("previous", []).append(old)
            else:
                fields(data, TICKET + ("round", "action", "basis", "reason"), ("desk",))
            self._record_desk(case, job, data)
            job["response_hash"] = digest(data)
            job["round"] += 1
            job["state"] = "withdrawn" if action == "withdraw" else "offered"
            log_reply(job, action, data["reason"], basis=data["basis"])
            save(con, case, action, job["request"])
            return shown(job)

    def reconcile(self, request, successor, reason, *, exceptions=None):
        """Relate an old concern to a verified, explicitly handled successor."""
        note(reason)
        with transaction(self.path) as con:
            case, old = self._job(con, request)
            new = case["jobs"].get(code(successor))
            require(new and new["department"] == old["department"] and not fresh(case, old, self.depts)
                    and old["state"] in PENDING - {"limit"}, "旧版の未処理分と同じ部門で照合します")
            active(case, new)
            self._policy(new)
            require(new["state"] in SETTLED, "現版での照合と判断が必要です")
            if old["state"] == verification.VERIFYING:
                require(not any(r["request"] == successor for r in
                                verification.summary(case, self.depts)["remeasure"]),
                        "後継の検査に再実測が必要な旧記録があります")
                verification.reconcile_checks(old, new, {} if exceptions is None else exceptions)
            else:
                require(exceptions is None, "検査の照合時だけ例外を指定できます")
            changed = {k for k, v in new["seen"].items() if old["seen"].get(k) != v}
            require(not changed or changed.intersection(new["reply"]["basis"]),
                    "新しい根拠に触れた後継の回答が必要です")
            old["state"] = "superseded"
            detail = {"exceptions": exceptions} if exceptions else {}
            log_reply(old, "reconcile", reason, successor=successor, **detail)
            save(con, case, "reconcile", request, successor=successor, **detail)
            return shown(old)

    def feedback(self, request):
        """A department reads only the response to its own ticket."""
        with transaction(self.path, write=False) as con:
            case, job = self._job(con, request)
            active(case, job)
            self._policy(job)
            return {**shown(job), "messages": job.get("messages", [])}

    def status(self, case_id, *, details=False, reuse=False):
        with transaction(self.path, write=False) as con:
            case = find(con, case_id, scope=self.scope)
            cur = case["current"]
            past_due = expired(case)
            disclosed = not past_due and case["state"] != "stopped"
            rows = []
            for job in case["jobs"].values():
                current = fresh(case, job, self.depts)
                row = dict(shown(job), current=current, policy=job["policy"])
                if details and disclosed and job["state"] == "superseded" and not current:
                    last = job.get("messages", [])[-1:]
                    if last and last[0]["action"] == "reconcile" and "exceptions" in last[0]:
                        row["exceptions"] = last[0]["exceptions"]
                if details and disclosed and job["state"] == verification.VERIFYING and not current:
                    if "remeasure" in job["inspection"]:
                        row["remeasure"] = job["inspection"]["remeasure"]
                if details and disclosed and current and job["state"] not in (
                        "pulled", "drafted", "queued", "withdrawn"):
                    row["reply"] = job["reply"]
                    row["dialogue"] = job.get("messages", [])
                    row["prior"] = job.get("draft", {}).get("prior", "unknown")
                    row["independence"] = director.independence(job)
                    if job.get("draft_before_workflow"):
                        row["draft_before_workflow"] = True
                    if "selection" in job["reply"]:
                        row["plan"] = cards_render(job["reply"]["selection"], cur)
                        row["measured"] = False
                        if "inspection" in job:
                            row["inspection"] = verification.describe(job)
                            if reuse and case["state"] == "open" and job["state"] == verification.VERIFYING:
                                row["reuse_options"] = verification.reuse_options(case, job)
                            row["measured"] = all(c["result"].get("outcome") in ("pass", "fail")
                                                  for c in row["inspection"]["checks"])
                rows.append(row)
            out = dict(case=case_id, rev=cur["rev"], expired=past_due,
                       held=len(case.get("claims", {})), claim_id=case.get("claim_id"),
                       state="expired" if past_due and case["state"] == "open" else case["state"],
                       jobs=rows, desk_count=case.get("desk_count", 0), **blockers(case, self.depts))
            if disclosed and cur.get("directed"):
                out["direction"] = director.route_of(case)
                out["verification"] = verification.summary(case, self.depts)
                if details and out["verification"]:
                    invalid = {r["request"] for r in out["verification"]["remeasure"]}
                    for row in rows:
                        if row["request"] in invalid:
                            row["measured"] = False
            if details and disclosed:
                out["history"] = case["history"]
            return out

    def close(self, case_id, rev, outcome, reason):
        require(outcome in ("complete", "stopped"), "完了または中止を指定してください")
        note(reason)
        with transaction(self.path) as con:
            case = find(con, case_id, scope=self.scope)
            # An expired owner can record cancellation after explicitly
            # releasing writers. No renewal, disclosure or successful close.
            if outcome == "stopped" and self.scope and expired(case):
                require(case["state"] == "open" and count(rev) == case["current"]["rev"],
                        "終了済みか版が一致しません")
            else:
                guard(case, rev)
            require(not case.get("claims"), "書き込み停止を確認し、確保番号を照合して release してください")
            open_work = blockers(case, self.depts)
            if outcome == "complete":
                require(not open_work["required_missing"] and not open_work["unresolved"],
                        "必須部門の未回答・未照合・検査・異議が残っています")
                if verification.expected(case):
                    require(verification.summary(case, self.depts)["state"] == "verified",
                            "受理した現版の必須検査に適合記録が必要です")
            case["state"] = outcome
            save(con, case, outcome, reason=reason)
            return dict(case=case_id, rev=rev, state=outcome, **open_work)

    @staticmethod
    def _record_desk(case, job, data):
        """Mirror a reviewer's disclosed decision number. Never infer permission or send."""
        if "desk" not in data:
            return
        desk = data["desk"]
        fields(desk, ("ordinal", "ref"))
        code(desk["ref"])
        require(job["capability"] == "review" and data.get("timing") != "later",
                "開示された監査の第二判定だけを照合します")
        require(case.get("desk_count", 0) < count(desk["ordinal"]) <= 5,
                "再判定の案件通番が既出、または上限を超えています")
        require(desk["ref"] not in case.setdefault("desk_refs", []), "再判定は記録済みです")
        case["desk_count"] = desk["ordinal"]
        case["desk_refs"].append(desk["ref"])
        job["uses_desk"] = True
        log_reply(job, "desk", desk["ref"], ordinal=desk["ordinal"])

    def adjudicate(self, request, ref, reason):
        """Only record the owner's actual disposition. Never start another round."""
        code(ref)
        note(reason)
        with transaction(self.path) as con:
            case, job = self._job(con, request)
            require(live(case) and job["state"] == "limit", "本人裁定待ちの案件だけが対象です")
            job["state"] = "owner-closed"
            log_reply(job, "owner-closed", reason, ref=ref)
            save(con, case, "owner-closed", request, ref=ref, reason=reason)
            return shown(job)

    def replace(self, request, successor, reason):
        """Retire an unfinished assignment, preserving the record of its draft."""
        note(reason)
        with transaction(self.path) as con:
            case, old = self._job(con, request)
            new = case["jobs"].get(code(successor))
            require(old["state"] in ("pulled", "drafted") and new and new != old
                    and old["department"] == new["department"],
                    "交代は未提出の担当から同じ部門の担当へ行います")
            active(case, new)
            self._policy(new)
            old["state"] = "replaced"
            log_reply(old, "replaced", reason, successor=successor)
            save(con, case, "replace", request, successor=successor, reason=reason)
            return shown(old)

    def inbox(self, department, worker):
        require(code(department) in self.depts, "部門が見つかりません")
        code(worker)
        rows = []
        with transaction(self.path, write=False) as con:
            if self.scope:
                one = find(con, self.scope.case, optional=True, scope=self.scope)
                cases = [one] if one else []
            else:
                records = con.execute("SELECT id, data FROM cases WHERE id NOT GLOB '@*' ORDER BY id")
                cases = (apply_ceiling(checked_record(con, key, raw)) for key, raw in records)
            for case in cases:
                if not live(case) or department not in case["current"]["audience"]:
                    continue
                current = next((j for j in case["jobs"].values()
                                if j["department"] == department and j["worker"] == worker
                                and fresh(case, j, self.depts)), None)
                rows.append(dict(case=case["current"]["case"], rev=case["current"]["rev"],
                                 state=current["state"] if current else "unread"))
        return rows

    def compare(self, first, second, *, independent=False):
        with transaction(self.path, write=False) as con:
            case, a = self._job(con, first)
            b = case["jobs"].get(code(second))
            require(b and a != b and a["snapshot"] == b["snapshot"]
                    and a["department"] == b["department"] and a["policy"] == b["policy"],
                    "同じ部門・同じ資料・同じ手順版の別担当を指定してください")
            for job in (a, b):
                require(fresh(case, job, self.depts) and job["state"] in
                        ("offered", "already", "accepted", "clear", "deferred", verification.VERIFYING),
                        "同じ現版で両方の助言が開示されてから比較してください")
            require(not expired(case) and case["state"] != "stopped", "中止または期限切れです")
            left, right = director.independence(a), director.independence(b)
            eligible = a["worker"] != b["worker"] and left["eligible"] and right["eligible"]
            require(not independent or eligible,
                    "独立比較には別担当の未見申告と、親案の初回配布より先に初案を確定した記録が必要です")
            def choice(job):
                return {k: job["reply"][k] for k in ("basis", "selection", "proposal", "unknowns")
                        if k in job["reply"]}
            return dict(case=a["case"], rev=a["rev"], department=a["department"],
                        snapshot=a["snapshot"], policy=a["policy"],
                        independence=dict(eligible=eligible, left=left, right=right),
                        both_self_report_unseen=all(j.get("draft", {}).get("prior") == "unseen"
                                                   for j in (a, b)),
                        shared_basis=sorted(set(a["reply"]["basis"]) & set(b["reply"]["basis"])),
                        left=choice(a), right=choice(b))
