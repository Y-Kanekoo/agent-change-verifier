# 変更履歴

## 未リリース

- Windows でのカレントディレクトリ経由の偽バイナリ起動（B12）を防ぐため、`git` はカレントディレクトリと検査対象リポジトリを除いた `PATH` の絶対ディレクトリのみから解決し（`run_git`・`read_blobs` 共通）、タイムアウト停止時の `taskkill.exe` も `%SystemRoot%\System32\taskkill.exe` の絶対パスで呼び出すようにした。
- PEP 639 形式のパッケージ設定（`hatchling>=1.27`、`license = "MIT"`、`license-files = ["LICENSE"]`、英語メタデータ、`[project.urls]`）、`py.typed` マーカー、sdist の厳格な `only-include`（`src`・`README.md`・`LICENSE`・`CHANGELOG.md` のみ）および `scripts/check_package.py` を整備した（版は `0.1.0`・CLI 既定言語は `ja` のまま）。
- `README.md` をグローバル向けの英語版（全 CLI 例に `--lang en` 明記・完全 URL のみ）にし、日本語版を `README.ja.md` へ分離した。あわせて `AGENTS.md`・`docs/TESTING.md`・`scripts/check.sh`・`HUMAN_TODO.md` の記述と実態の食い違いを解消した。
- `.github/workflows/ci.yml` を全面刷新し、PR・`main` 自動実行、SHA 固定・`persist-credentials: false`・`defaults.run.shell: bash`、静的検査・パッケージ検証・`actionlint`・`acv` 自己検査、Ubuntu / Windows × Python 3.11〜3.14 テストマトリクス（`PYTHONUTF8=1`・Windows B12 実機検証）、両 OS の `action-smoke`、`ci-pass` 集約ゲートを導入した。
- **判定が変わる点**: JS/TS のテストの件数で、`/x/.test(s)` や `shell.test()` のような、テストではない `.test()` を数えないようにした。`this.#test()` と、`regex. test(s)` のように `.` の後に空白がある形も数えない。受け手を付けた形は `Deno.test(`、`QUnit.test(`、`t.test(` だけを数える。ほかの受け手（`check.it(` など）は数えない。
- **判定が変わる点**: `COVERAGE_LOWERED` で、文書（`.md`、`.mdx`、`.markdown`、`.rst`、`.txt`、`.adoc`）、名前で決まるテストファイル（`test_*.py`、`*.test.ts` など）、変更前に NUL を含むファイル、コメント（同じ行で閉じる `/* */` を含む）の中の数値を調べないようにした。設定の例やテスト用の値の書き換えを、閾値の引き下げと報告しない。
- **判定が変わる点**: `Deno.test.ignore(` をテストの件数に数え、追加を `TEST_DISABLED` として報告するようにした。
- **判定が変わる点**: テストファイルの判定で、拡張子とファイル名の大文字と小文字を区別しないようにした（`test_app.PY`、`app.TEST.js`）。`jest.test.config.js` のように `.config` で終わる名前は、テスト用ディレクトリの外ではテストとして扱わない。
- 長い空白や改行を含む行で、検査時間が長さの2乗で増える問題を修正。5万文字の1行で数秒から十数秒かかっていた。
- 固定した PR の一覧で検出と所要時間を計測する `scripts/measure_precision.py` を追加。
- `--lang en|ja`（CLI の既定は `ja`）、`acv --version`、`python -m agent_change_verifier` を追加。全ルール・全受け入れ条件・全エラー・ヘルプを日英両対応にした（`inspect`・`evaluate`・`to_sarif`・`VerificationError.localized` で未対応言語を `ValueError` で拒否）。
- SARIF 2.1.0 出力（`--format sarif` および1回実行でログと SARIF を同時に出す `--sarif-file`）を追加。OASIS SARIF 2.1.0 公式スキーマ（errata01）で検証し、`originalUriBaseIds["%SRCROOT%"]`、変更前ルールの行マッピング、条件ファイルの `id` 行検出とリポジトリ外条件の振り分け、`--sarif-file` の事前検査（非通常ファイル・書き込み不可の親ディレクトリをコマンド実行前に拒否）に対応。
- 出力境界の保護を追加: UTF-8 以外の標準出力（`cp1252`・`cp932`・`ascii` 等）での安全な出力、閉じた標準出力（`>&-`）での終了コード維持、孤立サロゲートと制御文字の無害化、`GITHUB_ACTIONS=true` 時のログコマンド（`##[`・行頭の `::`）の無害化。
- GitHub Actions 用の複合 Action（`action.yml`）を追加（既定 `lang: en`・`merge-base: true`、1回実行、`python -I` 隔離、CSPRNG `::stop-commands::` と `EXIT`/`INT`/`TERM` trap、`run-commands` のイベント・fork PR 信頼境界（解決前・解決後の両パスでシンボリックリンクや親ディレクトリリンクによる迂回を拒否）、Python の初回起動失敗を含む起動エラーと検証不合格の `exit-code` 分離）。
- **今までと変わる点**: `\` を含む名前、`D:x` のようにドライブに見える名前、`.GIT` や `GIT~1` など `.git` を指しうる名前、`.` や空の要素を含む名前（`./a.py`、`a/` など）が比較元か比較先にあると、macOS と Linux でも終了コード 2 で止まるようにした。Windows でリポジトリの外や `.git` を指すことを防ぐ。受け入れ条件の `path` も同じ規則で検査する。エラーには原因の名前を示す。
- **今までと変わる点**: 作業ツリーとの比較に Git 2.34 以上が必要になった。
- サブモジュールのコミットが手元にないと終了コード 2 になる問題を修正。サブモジュールは比較しない。
- シンボリックリンクを、作業ツリーとの比較でも2つの参照の比較でも対象外にそろえた。変更のないリンクをテストの削除と報告しない。テストをリンクに置き換えた場合は削除として検出する。
- 改行変換や `filter` を使うリポジトリで、無変更のファイルを変更と扱わないようにした。
- sparse-checkout の範囲外でディスクにないファイルを、削除と報告しないようにした。範囲内のファイルと、sparse-checkout を使わないリポジトリのファイルは、`git update-index --skip-worktree` を付けて消しても削除として検出する（範囲の判定には Git 2.41 以上が必要）。
- ファイルごとに Git を起動しないようにし、ファイルの多いリポジトリの比較を速くした。対応言語以外のファイルでは、使わない差分計算を省く。
- オブジェクトの不足と `git add` の失敗で、原因を示すようにした。
- 想定外のエラーの終了コードを、検出ありと同じ 1 から 2 に変更。
- Windows で、時間切れになった `command` 条件を子プロセスごと停止するようにした（実機では未確認）。
- Windows で、装置を指す名前（`NUL`、`CON.txt` など）が比較先にあると、`command` 条件を実行せずに終了コード 2 で止まるようにした（実機では未確認）。
- `command` 条件が時間切れの直後に終了した場合に、「コマンドを起動できません」と誤って報告する問題を修正。
- `--merge-base` を追加。base と head の共通の祖先を比較元にし、分岐後に base へ入ったテストを削除と誤って報告しないようにした。共通の祖先を1つに決められない場合は終了コード 2。既定の直接比較は変わらない。
- 直接比較で base に head へ取り込まれていないコミットがある場合、テキスト形式では標準エラーに案内を出すようにした。JSON 出力に `comparison` を追加。
- 解決できない参照の名前をエラーに示し、浅いクローンでは `fetch-depth: 0` を案内するようにした。
- テストの移動・改名を Git の rename 検出で追跡し、TEST_FILE_DELETED などを誤って報告しないようにした。JSON 出力に `renamed_files` を追加。

## 0.1.0

- Git 参照間・作業ツリー差分を検証する `acv` / `agent-change-verifier` を追加。
- テスト削除・弱体化、カバレッジ引き下げ、抑制コメント、スナップショットの検査を追加。
- TOML の受け入れ条件6種、日本語テキスト・JSON 出力、実行期限付きコマンド検査を追加。
- ローカルデモ、ネットワーク不要のテストと品質チェックを追加。
