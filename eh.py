"""A’s Spool local CLI. No scheduling, model invocation, or external delivery."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

sys.dont_write_bytecode = True

from ehlib.adapters import cards_list
from ehlib.brand import DISPLAY_NAME
from ehlib.board import Board
from ehlib.contracts import read_data, require
from ehlib.learning import candidates, learn
from ehlib.registry import registry


def parser():
    root = argparse.ArgumentParser(description=DISPLAY_NAME + " ｜ 公開版　部門ごとの助言を同じ版で照合します",
                                   allow_abbrev=False)
    root.add_argument("--state", type=Path, help="案件の保存先。専用の空フォルダまたはその再利用先")
    root.add_argument("--scope", nargs=2, metavar=("PROJECT", "CASE"),
                      help="親スレッド内で扱うプロジェクトと案件を固定")
    root.add_argument("--parent", help="親の識別子。CODEX_THREAD_ID がある時は一致が必要")
    verbs = root.add_subparsers(dest="action", required=True)
    def add(name, help_text, *args):
        sub = verbs.add_parser(name, help=help_text, description=help_text, allow_abbrev=False)
        for field in args:
            sub.add_argument(field, type=int if field in ("rev", "round") else str)
        return sub
    add("registry", "共通機能と部門ごとの宣言を検査して表示")
    add("cards", "作業カルテの番号と表題を表示")
    add("demo", "一時領域で合成案件を実行して破棄")
    console = add("console", "このPCだけでコンポーネント管理画面を開く")
    console.add_argument("--index", type=Path, required=True, help="知見インデックスの絶対パス")
    launch = console.add_mutually_exclusive_group()
    launch.add_argument("--no-open", action="store_true", help="ブラウザを開かず、秘密を含む一時URLを表示")
    launch.add_argument("--app", action="store_true", help="WindowsのEdgeで専用の独立窓を開く")
    console.add_argument("--idle-minutes", type=int, default=60, help="未使用時の終了までの分数（1～1440）")
    mcp = add("mcp", "標準入出力で知見インデックスのMCPサーバーを起動")
    mcp.add_argument("--index", type=Path, required=True, help="知見インデックスの絶対パス")
    add("probe", "合成案件で受け渡し順を変えて検査。同じ不具合を再現する手順を絞る").add_argument(
        "--replay", type=Path, help="失敗時の regression の JSON。実案件・外部コードは使用しない")
    from ehlib.director import SIGNALS
    planner = add("plan", "条件から難易度と必要な担当を選ぶ。登録・送信なし")
    planner.add_argument("signals", nargs="*", help=" / ".join(f"{k}={v}" for k,v in SIGNALS.items()))
    add("direct", "担当を選び、原依頼と推定を分けて案件を共有。外部送信なし", "file")
    add("expect", "実測前に案件固有の合格条件や別の実測者を指定", "file")
    measurement = add("measure", "受理した現版のカルテに検査結果と根拠を記録")
    measurement.add_argument("file", nargs="?", help="従来の結果JSON")
    measurement.add_argument("--evidence", type=Path, help="別に用意した合格の観測記録JSON")
    measurement.add_argument("--from-observation", type=Path, help="判定と観測を一度だけ記入したJSON")
    add("sample", "旧版と比較する対象を抽出。案件本文や結果は返さない", "file")
    add("holdout", "抽出した案件のうち、発見に使わず、由来が重ならない評価候補を数える", "file")
    add("waits", "明示した実停止区間だけを集計。常時監視や保存はしない", "file")
    add("gaps", "共有できる別案件で繰り返した手順から既存スキルの改善候補を抽出", "file")
    add("trial", "対照例と評価条件を確認。実行後は同じ条件で統合結果を判定", "file").add_argument(
        "--before", type=Path, help="実行前に保存した trial の JSON。対象プログラムは起動しない")
    add("contrast", "trial の事前記録または判定結果を二つ照合。差を説明するだけで採否は決めない",
        "first", "second")
    study = add("study", "最大2群で新旧を確認。試行の打ち切りと負担を記録。自動採用なし", "file")
    study.add_argument("--before", type=Path, help="同じ試行で直前に保存した study の JSON")
    study.add_argument("--events", type=Path, help="新しい観測・停止記録の順序付き配列")
    study.add_argument("--line", action="store_true", help="--before の試行を一行で確認。追記なし")
    add("retry", "同じ案件で試した仮説と条件を照合。再試行は実行しない", "file").add_argument(
        "--record", action="store_true", help="今回確認した結果と見直し条件を親の履歴に追記")
    guide = add("guide", "親が選んだ部門の現在の手順を確認")
    guide.add_argument("departments", nargs="*")
    change = add("switch", "新規の受け渡しについて一部門の経路を切り替える", "department")
    change.add_argument("mode", choices=["standard", "direct"])
    change.add_argument("--expect", type=int, required=True, help="guide で確認した generation")
    for name, help_text in {
        "publish": "案件の初版または次版を発行", "observe": "同じ版に観測を追加",
        "draft": "他の案を見る前の独立案を記録", "submit": "根拠を添えて助言を返却",
        "recheck": "待てる懸念を節目で照合", "respond": "技術的異議への再判定",
        "learn": "一般化した改善候補と個別の根拠を分離して保存",
    }.items():
        add(name, help_text + "（JSONファイル、標準入力は -）", "file")
    view = add("pull", "指定部門の公開範囲だけを読み出す", "case", "rev", "department", "worker")
    modes = view.add_mutually_exclusive_group()
    modes.add_argument("--since", help="同じ担当が以前に取得した番号。前の資料がなければ省略")
    modes.add_argument("--premises", action="store_true", help="独立案用の原依頼・前提・目的・維持条件だけを取得")
    claim_cmd = add("claim", "共同の書込先を一括確保", "rev")
    claim_cmd.add_argument("targets", nargs="+")
    claim_cmd.add_argument("--space", required=True)
    add("release", "書き込み停止後にこの案件の確保を解放", "rev").add_argument("claim_id")
    add("inbox", "担当から見える進行中の案件を確認", "department", "worker")
    compare = add("compare", "同じ入力で開示済みの助言を並べる", "first", "second")
    compare.add_argument("--independent", action="store_true", help="未見申告と初案の配布順を満たす組だけを比較")
    add("replace", "未提出の担当を交代する", "previous", "successor", "reason")
    add("adjudicate", "上限到達後の本人裁定を根拠番号とともに記録", "request", "ref", "reason")
    sub = add("lookup", "指定した索引の案件所属から要約だけを取得", "request")
    sub.add_argument("--index", required=True, type=Path)
    sub.add_argument("--query", required=True, action="append")
    add("feedback", "返答に対する親の判断と異議を確認", "request")
    add("decide", "親の判断を返す", "request", "round").add_argument(
        "decision", choices=["accept", "already", "defer", "dispute"])
    verbs.choices["decide"].add_argument("--expect", help="品質案の受理と同時に登録する条件JSON")
    add("reconcile", "旧回答の懸念を現版の対応と照合", "previous", "successor").add_argument(
        "--exceptions", help="旧版の未確認・不合格で現版から外れた検査ごとの根拠JSON")
    add("close", "監査の合否とは別に案件の受け付けを終了", "case", "rev").add_argument(
        "outcome", choices=["complete", "stopped"])
    verbs.choices["close"].add_argument("--space")
    for name in ("decide", "close", "reconcile"):
        verbs.choices[name].add_argument("reason")
    status = add("status", "次の対応・受付状況・必須検査の内訳を確認", "case")
    status.add_argument("--line", action="store_true", help="要約一行だけをテキストで表示")
    status.add_argument("--runtime-pending", action="store_true",
                        help="依頼に含まれる実機確認の根拠が未確認と今回だけ表示。記録は変更しない")
    add("report", "親用に現版の公開済み助言・履歴・検査案を取得", "case").add_argument(
        "--reuse", action="store_true", help="直前版の合格を再利用できる候補だけを表示。結果は登録しません")
    add("candidates", "棚卸し用に未採用の候補を表示").add_argument("--evidence", action="store_true")
    return root


def register(board, event, observation=False):
    require(isinstance(event, dict), "案件の入力形式を確認してください")
    if board.scope:
        binding = event.pop("space", None)
        require(binding == board.scope.space, "発行元と対象の space が一致しません")
    result = board.publish(event, observation=observation)
    if board.scope:
        result["space"] = board.scope.space
    return result


def execute(args):
    cmd = args.action
    from ehlib.store import Scope
    scope = None
    if args.scope:
        parent = os.environ.get("CODEX_THREAD_ID")
        require(not args.parent or not parent or args.parent == parent, "現在の親と指定した親が一致しません")
        scope = Scope(args.scope[0], parent or args.parent, args.scope[1])
        require(cmd not in ("switch", "console", "mcp"), "案件をまたぐ範囲の操作です。案件の引数を外してください")
    else:
        require(args.parent is None, "親を指定するには --scope を指定してください")
    if cmd == "console":
        from ehlib.console import serve
        return serve(args.index, args.state, no_open=args.no_open, app=args.app, idle_minutes=args.idle_minutes)
    if cmd == "mcp":
        from ehlib.console import directory
        from ehlib.mcp import serve
        return serve(directory(args.index))
    if cmd == "plan":
        from ehlib.director import plan
        return plan(args.signals)
    if cmd == "registry":
        return registry()
    if cmd == "cards":
        return cards_list()
    if cmd == "sample":
        from ehlib.sampling import sample
        return sample(read_data(args.file))
    if cmd == "holdout":
        from ehlib.holdout import holdout
        from ehlib.observations import local_file
        return holdout(read_data("-" if args.file == "-" else local_file(args.file)))
    if cmd == "waits":
        from ehlib.work_review import waits
        return waits(read_data(args.file))
    if cmd == "gaps":
        from ehlib.work_review import gaps
        return gaps(read_data(args.file))
    if cmd == "trial":
        from ehlib.trial import trial
        return trial(args.file, args.before)
    if cmd == "contrast":
        from ehlib.contrast import contrast
        from ehlib.observations import local_file
        return contrast(read_data(local_file(args.first)), read_data(local_file(args.second)))
    if cmd == "study":
        from ehlib.study import study
        from ehlib.observations import local_file
        if args.line:
            require(scope and args.before and not args.events,
                    "一行表示では --scope と --before だけを使い、観測一覧は指定しません")
            return study(scope, read_data(local_file(args.file)), read_data(local_file(args.before)), [])
        require(scope and bool(args.before) == bool(args.events),
                "--scope を指定し、追記時は --before と --events を対で指定してください")
        spec = read_data(local_file(args.file))
        if not args.before:
            return study(scope, spec)
        previous = read_data(local_file(args.before))
        events = read_data(local_file(args.events))
        require(type(previous) is dict and type(events) is list, "直前の試行記録と観測一覧が必要です")
        return study(scope, spec, previous, events)
    if cmd in ("guide", "switch"):
        from ehlib.routing import guide, switch
        require(args.state, "--state 専用フォルダを指定してください")
        if cmd == "guide":
            return guide(args.state, args.departments, scope=scope)
        return switch(args.state, args.department, args.mode, args.expect)
    if cmd == "demo":
        from ehlib.demo import demo
        return demo()
    if cmd == "probe":
        from ehlib.probe import probe
        from ehlib.observations import local_file
        if args.replay is None:
            return probe()
        data = read_data(local_file(args.replay))
        require(type(data) is dict, "再現用の操作列を指定してください")
        return probe(data)
    require(args.state, "--state 専用フォルダを指定してください")
    board = Board(args.state, scope=scope)
    if cmd == "retry":
        from ehlib.work_review import retry
        return retry(board, read_data(args.file), record=args.record)
    if cmd == "direct":
        from ehlib.director import direct
        return direct(board, read_data(args.file))
    if cmd == "expect":
        from ehlib.verification import expect
        return expect(board, read_data(args.file))
    if cmd == "measure":
        from ehlib.verification import measure
        if args.from_observation is not None:
            require(args.file is None and args.evidence is None,
                    "一括の観測記録と従来の入力は同時に指定できません")
            return measure(board, from_observation=args.from_observation)
        require(args.file is not None, "結果ファイルか --from-observation を指定してください")
        return measure(board, read_data(args.file), evidence=args.evidence)
    if cmd in ("claim", "close") and scope:
        require(args.space == scope.space, "入力元の space と実行先が一致しません")
    if cmd in ("claim", "release"):
        from ehlib.claims import claim, release
        return claim(board, args.rev, args.targets) if cmd == "claim" else release(board, args.rev, args.claim_id)
    if cmd in ("publish", "observe"):
        return register(board, read_data(args.file), observation=cmd == "observe")
    if cmd in ("draft", "submit", "recheck", "respond"):
        return getattr(board, cmd)(read_data(args.file))
    if cmd == "pull":
        return board.pull(args.case, args.rev, args.department, args.worker, since=args.since,
                          premises=args.premises)
    if cmd == "inbox":
        return board.inbox(args.department, args.worker)
    if cmd == "compare":
        return board.compare(args.first, args.second, independent=args.independent)
    if cmd == "replace":
        return board.replace(args.previous, args.successor, args.reason)
    if cmd == "adjudicate":
        return board.adjudicate(args.request, args.ref, args.reason)
    if cmd == "lookup":
        return board.lookup(args.request, args.index, args.query)
    if cmd == "decide":
        if args.expect is not None:
            plan = read_data(args.expect)
            require(type(plan) is dict, "受理する品質検査の条件を指定してください")
            return board.decide(args.request, args.round, args.decision, args.reason, expect_plan=plan)
        return board.decide(args.request, args.round, args.decision, args.reason)
    if cmd == "feedback":
        return board.feedback(args.request)
    if cmd == "reconcile":
        return board.reconcile(args.previous, args.successor, args.reason,
                               exceptions=read_data(args.exceptions) if args.exceptions else None)
    if cmd == "close":
        return board.close(args.case, args.rev, args.outcome, args.reason)
    if cmd == "learn":
        return learn(board, read_data(args.file))
    if cmd == "candidates":
        return candidates(board, args.evidence)
    result = board.status(args.case, details=cmd == "report", reuse=cmd == "report" and args.reuse)
    if cmd == "status":
        from ehlib.status_line import status_line
        return {"status_line": status_line(result, runtime_pending=args.runtime_pending), **result}
    return result


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        args = parser().parse_args()
        result = execute(args)
        if args.action == "mcp":
            return 0  # stdout is reserved for MCP messages, including at EOF.
        if args.action == "study" and args.line:
            from ehlib.study_quality import summary_line
            print(summary_line(result))
        elif args.action == "status" and args.line:
            print(result["status_line"])
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        if args.action in ("trial", "probe"):
            return {"ready": 0, "pass": 0, "fail": 1, "unknown": 2}[result["state"]]
        if args.action == "contrast" and result["state"] == "unknown":
            return 2
        if args.action == "study":
            if result["critical"] or result.get("conflicting_critical"):
                return 1
            if result["state"] in ("stopped", "retry") or result["reasons"]:
                return 2
    except (OSError, sqlite3.Error, RecursionError, UnicodeError, json.JSONDecodeError, OverflowError):
        print("入出力・状態・文字コード・JSON形式を確認してください", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
