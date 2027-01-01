# HUMAN TODO

`v1.0.0` の公開に向けて、以下の人間の判断・実機確認・公開操作が残っています。

- [ ] **H2**: GitHub Actions CI（`.github/workflows/ci.yml`）の PR・`main` 自動実行再開と `AGENTS.md` 改定を承認し、PR-3A をマージする #p1 #ci #pr-3a
- [ ] **H3**: 精度計測（G1）の誤検出判定をレビューし、公開基準（誤検出による不合格率 5% 以下）を承認して PR-2B をマージする #p1 #quality #pr-2b
- [ ] **G2**: テスト用リポジトリの実 PR で、古い base・テスト削除・fork PR・`merge_group`・SARIF のアップロードと Code Scanning 表示・リポジトリ外 criteria の表示を実機確認する #p1 #verification #g2
- [ ] **H1**: `v1.0.0`（PR-3B）で CLI の既定言語を `ja` から `en` へ切り替える破壊的変更と、既存テスト 8 関数への `--lang ja` / `lang="ja"` 明示追加を承認する #p1 #breaking #pr-3b
- [ ] **H4 / G3**: 公開直前に PyPI・TestPyPI・GitHub Marketplace で名前（`agent-change-verifier` / `Agent Change Verifier`）を再確認し、PyPI Trusted Publisher の設定、Marketplace 規約への同意、`v1.0.0` タグ作成と公開を行う #p2 #release #pr-3b
