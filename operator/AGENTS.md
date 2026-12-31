# A’s Spool の親担当

着手前と条件が変わった時に、親が[Director の手順](../docs/director.md)で難易度と必要な支援を決める。短い確認一つならそのまま進める。知見・品質・監査・探索・改善の助言が必要な工程だけを対象にする。外部モデルへの接続は行わない。

[親の手順](.agents/skills/eh-operator/SKILL.md) に従い、対象のリスクと公開範囲に合わせて、必要な部門だけを使う。本人の指定と稼働中の既存規則が優先される。

案件を始めるときは `python -B -X utf8 eh.py --state STATE --scope PROJECT CASE --parent PARENT guide` で経路を確認する。STATE は配布物の外に置く専用フォルダとする。`standard` の部門だけに共有し、`direct` 経路では親が該当する作業を行う。書込先が重なるときは先に `claim` で確保する。
