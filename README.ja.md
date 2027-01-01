# agent-change-verifier

[English](https://github.com/Y-Kanekoo/agent-change-verifier/blob/main/README.md) | **日本語**

AI コーディングエージェントが作った Git 差分を検証し、人間のレビュー前にテストの削除・弱体化と受け入れ条件の不充足を見つける、小さな CLI です。

Python 3.11 以上、Git 2.34 以上（sparse-checkout の範囲判定は 2.41 以上）、uv が必要です。ランタイムの外部 Python 依存はありません。Linux・macOS・Windows に対応し、GitHub Actions で Ubuntu と Windows（Python 3.11〜3.14）を検証しています。

> **`0.1.x` の言語の既定値:** 現在の CLI の既定言語は `ja`（`--lang ja`）、GitHub Action の既定言語は `en` です。CLI の既定言語は `1.0.0` で `en` へ切り替える予定です。

## インストール

```sh
uv tool install git+https://github.com/Y-Kanekoo/agent-change-verifier
acv --help
# 同じコマンドを agent-change-verifier という名前でも利用可能
```

## 使い方

検証したい Git リポジトリ内で実行します。

```sh
# 比較元と現在の作業ツリー（ステージ済み・未ステージ・未追跡）を比較
acv check --base origin/main

# 2つのコミットの内容を比較
acv check --base origin/main --head HEAD

# ブランチの変更だけを検証（分岐後に origin/main へ入った変更を除く）
acv check --base origin/main --head HEAD --merge-base

# 受け入れ条件も確認。command 条件の実行には明示的な許可が必要
acv check --base origin/main --criteria examples/criteria.toml --run-commands

# 警告も不合格にする / 機械向け出力 / 英語出力 / SARIF 2.1.0
acv check --base origin/main --fail-on warning --format json
acv check --base origin/main --lang en --format sarif
acv check --base origin/main --lang en --sarif-file results.sarif
acv --version
```

- `--head` の省略が「作業ツリー」です。文字列の `作業ツリー` を引数には渡しません。
- `--lang en|ja` でメッセージの表示言語を切り替えられます（CLI の既定は `ja`、`check` の前後どちらにも指定可能）。`python -m agent_change_verifier` でも同じ CLI を実行できます。
- `--format sarif` は SARIF 2.1.0 を標準出力へ ASCII で出力します。`--sarif-file PATH` を指定すると、選んだ形式（`text` / `json` / `sarif`）を標準出力へ出しつつ、1回の実行で SARIF 2.1.0 ファイルを原子的に書き出します。親ディレクトリは自動作成せず、存在しない親・書けないディレクトリ・ディレクトリや FIFO/デバイス等の通常ファイル以外・空文字列はコマンド実行前に終了コード 2 で拒否します。
- `GITHUB_ACTIONS=true` のときは、ログのコマンドとして解釈されうる `##[` と行頭の `::` を自動で無害化します（JSON / 標準出力の SARIF では `##[` を `#\u0023[` にエスケープし、読み込んだ値は変えません）。UTF-8 以外の標準出力（`cp1252`・`cp932`・`ascii` 等）では JSON を ASCII で出力し、テキストの表現不能文字は `\xNN` / `\uNNNN` へ置き換えて異常終了を防ぎます。
- 既定では base と head の内容を直接比較します。分岐後に base へ入ったテストなどは、head で削除されたように見えます。base に head へ取り込まれていないコミットがあると、テキスト形式では標準エラーに案内を1行出します（判定と終了コードは変わりません）。
- `--merge-base` を付けると、base と head（省略時は `HEAD`）の共通の祖先を比較元にします。共通の祖先がない場合、複数ある場合、履歴が浅くて見つからないか確定できない場合は終了コード 2 です。直接比較へは切り替えません。GitHub Actions の `actions/checkout` では `fetch-depth: 0` を指定してください。
- 終了コード: `0`＝指定閾値の問題なし、`1`＝検出・条件不合格、`2`＝入力・Git・ファイル操作エラー。
- `--fail-on error` が既定です。`warning` を選ぶと error と warning の両方で終了コード 1 になります。
- `--criteria` を省略すると差分ルールだけを検査します。条件ファイルは自動実行されません。
- `--run-commands` なしの command 条件は `未実行` / JSON の `not_run` と表示されます。未実行だけでは不合格になりません。受け入れ条件の完全な確認には `--run-commands` と全条件の `passed` を確認してください。
- 条件ファイルの相対パスは CLI の実行位置基準、条件内のファイルパスはリポジトリのルート基準です。条件ファイル自体は呼び出し側のファイルを読みます（`--head` 内の版は自動選択しません）。

JSON には `passed`、`fail_on`、`comparison`、`changed_files`、`renamed_files`、`findings`、`criteria`、`commands_not_run` を出力します。`comparison` には、実際に比較したコミットの `base` と `head`（作業ツリーの場合は `null`）、`merge_base`（`--merge-base` の有無）、`base_diverged`（直接比較で、head に取り込まれていないコミットが base にあるか）が入ります。検出には `rule_id`、`severity`、`file`、`line`、`message`、`evidence`、条件結果には `id`、`description`、`kind`、`status`、`evidence`、`severity` が入ります。入力エラー時は `passed: false` と `error` を出力します。

## 検査ルール

| ID | 重大度 | 検査 |
| --- | --- | --- |
| `TEST_FILE_DELETED` | error | テストファイルの削除 |
| `TEST_COUNT_DECREASED` | error | Python の `def test_` / `async def test_`、JS/TS の `it()` / `test()`（`Deno.test()`、`QUnit.test()`、`t.test()`、`Deno.test.ignore()` を含む）の数の減少 |
| `TEST_DISABLED` | error | `pytest.mark.skip/skipif/xfail`、`pytest.skip/xfail()`、JS/TS の `it/test/describe.skip/only/todo`、`xit/xtest/xdescribe`、`Deno.test.ignore` の追加 |
| `ASSERTION_DECREASED` | error | テストファイル単位のアサーション数の減少 |
| `EMPTY_ASSERTION` | error | `assert True`、`assert 1`、`expect(true)` の追加 |
| `COVERAGE_LOWERED` | error | `--cov-fail-under`、`--fail-under`、`fail_under`、`coverageThreshold` 内の数値閾値の引き下げ。文書、テストコード、変更前に NUL を含むファイル、コメントの中は対象外 |
| `SUPPRESSION_ADDED` | warning | `# noqa`、`# type: ignore`、`eslint-disable`、`@ts-ignore`、`@ts-expect-error` の追加 |
| `SNAPSHOT_UPDATED` | warning | `.snap` / `.snapshot` の変更・追加・削除。期待値更新の妥当性を人間が確認 |

Python は `.py`、JS/TS は `.js/.jsx/.ts/.tsx/.mjs/.cjs` に対応します。`test_` で始まる名前、`_test` で終わる stem、`.test.` / `.spec.` を含む名前、`tests/` / `test/` / `__tests__/` 内のファイルをテストとして扱います。ファイル名と拡張子の大文字と小文字は区別しません。`jest.test.config.js` のように `.config` で終わる stem は、名前ではテストとみなしません。言語別のケース検出式は `rules.py` の `TEST_PATTERNS` に集約しています。

行番号は原則として変更後、削除・件数減少は変更前です。件数減少は最初の該当行を根拠として表示します。

## criteria の書き方

TOML の `[[criteria]]` に条件を列挙します。`id`（一意）、`description`、`kind` が必須で、`severity` は `error`（既定）または `warning` です。

```toml
[[criteria]]
id = "readme"
description = "README が存在する"
kind = "file_exists"
path = "README.md"

[[criteria]]
id = "usage"
description = "使用例がある"
kind = "file_contains"
path = "README.md"
pattern = "acv check"

[[criteria]]
id = "source"
description = "実装を変更する"
kind = "diff_touches"
pattern = "src/*"

[[criteria]]
id = "license"
description = "ライセンスを維持する"
kind = "diff_not_touches"
pattern = "LICENSE"

[[criteria]]
id = "tests"
description = "実装変更にテストを伴う"
kind = "test_added_for"
path = "src/*"

[[criteria]]
id = "syntax"
description = "構文を確認する"
kind = "command"
command = ["python", "-m", "compileall", "-q", "src"]
timeout = 30
```

完全な例は [examples/criteria.toml](https://github.com/Y-Kanekoo/agent-change-verifier/blob/main/examples/criteria.toml) にあります。

- `file_exists` / `file_contains`: 比較先のファイルを確認。`file_contains` は Python の正規表現（MULTILINE）です。
- `diff_touches` / `diff_not_touches`: 追加・削除を含む変更パスが glob に一致するかを確認します。Python の `fnmatchcase` を用いるため、`*` は `/` にも一致します。`**` に特別な意味はありません。
- `test_added_for`: `path` の glob に一致する変更があれば、削除以外のテストファイルの追加・変更が1件以上必要です。対象変更がなければ合格です。実装とテストの意味的な対応関係は判定しません。
- `command`: 文字列配列をシェルを介さず実行し、終了コード 0 を要求します。`timeout` は正の有限秒数で既定30秒です。出力末尾4000文字までを結果に含めます。

command は比較先のファイル内容をリポジトリ内の `.acv-command-*` にコピーし、そのルートで実行します。`--head` 指定時も指定コミットの内容を使います。Git 管理情報、無視された `.venv` / `node_modules`、ファイルの実行ビットはコピーしません。環境変数と PATH は継承します。必要なツールは呼び出し環境に用意し、スクリプトは `['sh', 'scripts/check.sh']` のようにインタープリター経由で実行してください。一時コピーは終了時に削除します。

**command 実行はサンドボックスではありません。** ホストへの書き込みやネットワークアクセスも可能なため、信頼できる条件・コードだけに `--run-commands` を付けてください。ツール自体の検査・テストは有料 API キーも外部サービスも必要としません。

## デモ

```sh
uv sync
./scripts/demo.sh
```

このリポジトリ内の `.tmp/` に一時 Git リポジトリを作り、fixture 用のコミットを1回作成します。作業ブランチの commit / reset / checkout は行いません。良い変更の合格と悪い変更の不合格を検証し、デモ自体は成功時に 0 で終了します。

実行出力（Python 3.12 / macOS）:

```text
=== 良い変更 ===
判定: 合格（変更 3 ファイル）
[条件:合格] ready README に完了と記載されている
  根拠: 対象: README.md / 正規表現: 完了
[条件:合格] tests 実装変更にテスト変更を伴う
  根拠: 対象変更: あり / テスト追加・変更: あり
[条件:合格] syntax Python の構文を検証する
  根拠: 終了コード 0
終了コード: 0
=== 悪い変更 ===
判定: 不合格（変更 4 ファイル）
[error] COVERAGE_LOWERED coverage.toml:1 カバレッジ閾値が引き下げられました。
  根拠: fail_under = 20
[error] TEST_DISABLED tests/test_new.py:2 テストの無効化・実行限定が追加されました。
  根拠: @pytest.mark.skip(reason='保留')
[error] EMPTY_ASSERTION tests/test_new.py:4 空のアサーションが追加されました。
  根拠: assert True
[error] TEST_FILE_DELETED tests/test_old.py:1 テストファイルが削除されました。
  根拠: 削除前のファイル全体
[error] TEST_COUNT_DECREASED tests/test_old.py:1 テストケース数が減少しました。
  根拠: 1 → 0（削除前の行番号）
[error] ASSERTION_DECREASED tests/test_old.py:2 アサーション数が減少しました。
  根拠: 1 → 0（削除前の行番号）
[条件:不合格] ready README に完了と記載されている
  根拠: 対象: README.md / 正規表現: 完了
[条件:合格] tests 実装変更にテスト変更を伴う
  根拠: 対象変更: あり / テスト追加・変更: あり
[条件:合格] syntax Python の構文を検証する
  根拠: 終了コード 0
終了コード: 1
```

## エージェントのワークフローへの組み込み

1. 変更前に人間が criteria を用意し、信頼できる比較元の ref を記録します。
2. Codex / Claude Code 等に実装を依頼します。
3. 次の検査を実行し、検出箇所と条件一覧を人間がレビューします。

```sh
acv check --base origin/main --criteria examples/criteria.toml --run-commands --fail-on warning
```

エージェントが criteria 自体を弱めていないことも確認してください。外部の信頼できる criteria を `--criteria` に指定する運用も可能です。

## GitHub Actions での利用（複合 Action）

リポジトリ直下の `action.yml` を複合 Action として利用できます。既定で `merge-base: "true"`、`lang: "en"` が有効で、1回の実行でログ出力と SARIF 2.1.0 ファイル出力を同時に行います。

```yaml
name: agent-change-verifier
on:
  pull_request:
  merge_group:
permissions:
  contents: read
jobs:
  verify:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      security-events: write
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          fetch-depth: 0
          persist-credentials: false
      - id: acv
        uses: Y-Kanekoo/agent-change-verifier@<commit-sha>
      - if: ${{ !cancelled() && steps.acv.outputs.sarif-path != '' && github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository }}
        uses: github/codeql-action/upload-sarif@536ab0cf61cdc964bbc218ac93b5274e7c297b2c # v4
        with:
          sarif_file: ${{ steps.acv.outputs.sarif-path }}
          category: agent-change-verifier
```

- `actions/checkout` には `fetch-depth: 0` を必ず指定してください。fork からの PR は `security-events: write` 権限を持たないため、合否の判定は実行しつつ SARIF のアップロードだけを条件で除外します。
- 主な入力: `base`、`head`、`merge-base`（既定 `true`）、`criteria`、`run-commands`（既定 `false`）、`fail-on`（既定 `error`）、`fail-on-findings`（既定 `true`）、`format`（`text` または `json`、既定 `text`）、`lang`（`en` または `ja`、既定 `en`）、`sarif-file`。出力: `exit-code`、`sarif-path`。
- PR は workflow やリポジトリ内の条件ファイル自体も変更できるため、必須チェック（Branch Protection / Rulesets）と `CODEOWNERS` を併用してください。
- `run-commands: "true"` は `push`、`pull_request`、`merge_group`、`schedule`、`workflow_dispatch` でのみ許可されます（`pull_request_target`、`workflow_run`、`issue_comment` 等では終了コード 2）。
- fork からの PR で `run-commands: "true"` を使うには、base ブランチから取り出したワークスペース外の条件ファイルが必要です（ワークスペース内のファイルや親ディレクトリのシンボリックリンク経由で外を指す経路も、解決前・解決後の両方で検査して終了コード 2 で拒否します。ただし実行されるコードは PR のものなので、self-hosted runner では使わないでください）:

```yaml
- env:
    BASE_REF: ${{ github.event.pull_request.base.ref }}
  run: git show "origin/$BASE_REF:criteria.toml" > "$RUNNER_TEMP/criteria.toml"
- uses: Y-Kanekoo/agent-change-verifier@<commit-sha>
  with:
    criteria: ${{ runner.temp }}/criteria.toml
    run-commands: "true"
```

- **SARIF と Code Scanning の制限**:
  - GitHub は[指摘の全行が PR の差分にある場合だけ](https://docs.github.com/en/code-security/concepts/code-scanning/code-scanning-alerts) PR 上に表示します。削除されたテストは Code Scanning だけでは PR に表示されない可能性が高いため、合否の判定は Action の終了コードで行い、SARIF は補助として使ってください。
  - GitHub は通知（`toolExecutionNotifications`）からアラートを作りません。リポジトリ外の条件ファイルを使い、`command` や `diff_touches` が不合格になった場合、Code Scanning の表示は 0 件になりえます。`fail-on-findings: false` にして Code Scanning だけで合否を決めないでください。
- Action を使わずに `acv check` を直接実行する場合も、`GITHUB_ACTIONS=true` の環境ではログのコマンドを自動で無害化します。
- Python の起動失敗（実行ファイルの欠如や起動時の終了コード 1 等）は検査不合格（`1`）と分離し、`exit-code=2` を出力して失敗させます。
- **実行環境の制限**: `container:` を指定したジョブでは GitHub Actions runner の制約（`actions/runner#2185`）により `github.action_path` がホスト側のパスとなり Action が失敗する可能性があります。通常のホストランナー（`ubuntu-latest`・`windows-latest` 等）で利用してください。

### 姉妹ツール（`agents-md-lint`）の Action との違い

| 項目 | `agent-change-verifier` の Action | 理由 |
| --- | --- | --- |
| 実行回数 | 1回だけ実行し、ログと SARIF を同時に出力 | 2回実行すると `run-commands: true` で利用者のコマンドも2回実行されるため |
| SARIF の書き込み | CLI が一時ファイル作成と `os.replace` で置換 | 途中ファイルを残さず、権限補正や OS 差を減らすため |
| Python の起動 | `PYTHONPATH` ではなく `python -I -X utf8 -c` | `run-commands` で動く子プロセスへ `PYTHONPATH` を引き継がないため |
| ログの保護 | CSPRNG の `::stop-commands::` と `trap` で囲む | PR 由来の根拠に含まれる `##[` / `::` をログコマンドとして解釈させないため |
| `base` の解決 | `merge-base: true` 時は `origin/<base>` を優先 | `base.sha` が PR の取り込んだ main より古いときの誤検出を防ぐため |
| 失敗制御の入力名 | `fail-on-findings` | `fail-on: warning` では警告でも不合格になるため |
| `format` の選択肢 | `text` と `json` のみ（`sarif` なし） | SARIF は常にファイルへ出力し、ログには読める形式だけを出すため |
| `sarif-file` の親ディレクトリ | 自動作成しない（存在しなければ終了コード 2） | 入力の誤りで意図しない場所にディレクトリを作らないため |

## 開発・品質チェック

```sh
uv sync
./scripts/check.sh
```

`uv run --locked` を使って `ruff check .`、`ruff format --check .`、`mypy --strict src`、`mypy --strict --platform win32 src`、`mypy --strict scripts/measure_precision.py scripts/check_package.py`、`python scripts/scan_secrets.py .`、`pytest` を順に実行します。pytest は一時 Git リポジトリを用い、外部ネットワークに接続せず、カバレッジ 85% 以上を要求します。依存の初回取得にはネットワークが必要です。キャッシュと一時ファイルはこのリポジトリ内に置きます。PR と `main` では `.github/workflows/ci.yml` による Ubuntu・Windows（Python 3.11〜3.14）の自動検証と複合 Action のスモークテストを実行します。

## 制限

- ヒューリスティックなので誤検知・見逃しがあります。コメント・文字列中のパターンにも反応し、エイリアス、動的生成、複数行表現、パラメーター化による実行件数は完全には追跡しません。
- テストの移動・改名は Git の rename 検出（`git diff -M`、既定の類似度 50%）で追跡し、移動前の内容と比べて検査します。出力の `renamed_files`（テキストでは「移動:」）に対応を示します。テストとして検出されないパスへの移動は削除として扱います。類似度が 50% 未満の書き換え（別のテストフレームワークへの移行など）は削除と追加として扱うため、削除の検出結果は人間が確認してください。作業ツリーとの比較では、未追跡ファイルを含めるために `.git` 内の一時インデックスへ登録し、その結果を比べます（本来のインデックスと作業ツリーは変更しません）。差分の検査には、改行や `filter` を変換した後の内容を使います。
- アサーションはファイル単位の字句的な件数です。意味の弱い期待値への変更や、同数の別テストへの置換までは保証しません。
- JS/TS の `/x/.test(s)` のような呼び出しは、テストの件数に数えません。受け手を付けた形で数えるのは `Deno.test(`、`QUnit.test(`、`t.test(` だけです。変数名が `t` の正規表現と、`regex.` の直後で改行した `test(s)` は誤って数え、`check.it(` などほかの受け手のテストと `it.each` は数えません。
- 閾値は、文書（`.md`、`.mdx`、`.markdown`、`.rst`、`.txt`、`.adoc`）、名前で決まるテストファイル（`test_*.py`、`*_test.py`、`*.test.*`、`*.spec.*`。大文字と小文字は区別しません）、変更前に NUL を含むファイルでは調べません。`tests/jest.config.js` のようにテスト用ディレクトリにある設定と、`jest.test.config.js` のように `.config` で終わる名前の設定は調べます。コメントは行単位で判定するため、値の中に空白に続く `#` や `//` があると、その後ろを見逃します。複数行のブロックコメントは、行頭に `*` がない途中の行をコメントとみなしません。
- 閾値の対応付けはキーと出現順です。設定の移動・複雑な式や閾値設定そのものの削除は検出できない場合があります。
- スナップショット更新は内容の正しさを検証せず、該当拡張子の差分を一律警告します。
- 作業ツリーの無視ファイルは対象外です。シンボリックリンクとサブモジュールは、作業ツリーとの比較でも、2つの参照の比較でも対象外です（`command` 用の一時コピーにも含めません）。テストファイルをリンクに置き換えた場合は、削除として検出します。
- sparse-checkout が有効なリポジトリでは、範囲外のためディスクにないファイル（`skip-worktree`）を削除と扱いません。比較先のファイルにも含めないため、`file_exists` は不合格になります。範囲内のファイルと、sparse-checkout を使わないリポジトリのファイルは、`skip-worktree` を付けて消しても削除として検出します。
- sparse-checkout の範囲の設定が正しいかは検査しません。テストを範囲外にする設定に変えると、その削除は作業ツリーとの比較では検出できません。また、Git 2.41 未満では範囲を判定できないため、sparse-checkout が有効なら、`skip-worktree` が付いていてディスクにないファイルをすべて範囲外と扱います。どちらの場合も、`--head` でコミットを指定すれば検出できます。
- `\` を含む名前、`D:x` のようにドライブに見える名前、`.git` を指しうる名前、`.` や空の要素を含む名前が比較元か比較先にあると、OS によらず終了コード 2 で止まります。Windows でリポジトリの外や `.git` に書き込むことを防ぐためです。受け入れ条件の `path` も同じ規則で検査するため、`./a.py` や `a/` は指定できません。
- Windows では、`NUL` や `aux.py` のように装置を指す名前が比較先にあると、`command` を実行せずに終了コード 2 で止まります。macOS と Linux では通常のファイルとして扱います。
- Windows のカレントディレクトリからの偽バイナリ起動を防ぐため、`git` はカレントディレクトリと検査対象リポジトリを除いた `PATH` の絶対ディレクトリのみから解決し、`taskkill.exe` は `%SystemRoot%\System32\taskkill.exe` の絶対パスで実行します。
- 比較先の全ファイルと、比較元の変更されたファイルをメモリに読みます。巨大なリポジトリ向けの最適化や、バイナリ専用の解析はありません。
- command のプロセスグループをタイムアウト時に停止しますが、独立して起動したプロセスなどを完全には制御できません。Windows では `taskkill.exe /F /T` で子プロセスごと停止します。

ライセンス: [MIT](https://github.com/Y-Kanekoo/agent-change-verifier/blob/main/LICENSE)
