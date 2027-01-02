# テスト（agent-change-verifier）

development-hub のテスト標準（https://github.com/Y-Kanekoo/development-hub/blob/main/docs/testing-standard.md）に従います。段階は static → unit → api → e2e の順で、前の段階が失敗したら止めます。

## 段階とコマンド

| 段階 | コマンド |
| --- | --- |
| static | `uv run --locked ruff check .` / `uv run --locked ruff format --check .` / `uv run --locked mypy --strict src` / `uv run --locked mypy --strict --platform win32 src` / `uv run --locked mypy --strict scripts/measure_precision.py scripts/check_package.py` / `uv run --locked python scripts/scan_secrets.py .` |
| unit | `uv run --locked pytest --ignore=tests/api` |
| api | `uv run --locked pytest tests/api --no-cov`（外部通信は `fake_server` で代替） |
| e2e | `npx playwright test --grep @smoke`（CLI 専用で UI がないため `.local-ci.yml` でスキップ） |

まとめて実行: `./scripts/check.sh`（`--locked` 下で `ruff`・`mypy`（POSIX / `win32` / スクリプト）・`scripts/scan_secrets.py`・`pytest` 全件を実行）、またはコミット後に `local-ci run .`（段階の絞り込み: `--stage static,unit`）。

CI（`.github/workflows/ci.yml`）では、`ubuntu-latest`・`windows-latest` × Python 3.11〜3.14 のマトリクスで `PYTHONUTF8=1` のもと `-k` 除外なしに全テストを実行し、さらに両 OS で `action.yml` のスモークテストとパッケージ（wheel / sdist）の中身・隔離インストール検証を行います。

## カバレッジ

- unit 段階の下限: `pyproject.toml` の `--cov-fail-under=85`（導入時の実測値: 99.46%、現在値: 99.69%）
- 下限は引き下げない。計測から外したファイルと理由:（なし）

## スキップの記録

スキップは `.local-ci.yml` の `skip: true` と `skip_reason` に加えて、この表にも書きます。テストコードに `skip` を追加しません。

| 段階 | 理由 | 解除条件 | 記録日 |
| --- | --- | --- | --- |
| e2e | Playwright 設定がない（CLI ツールのための UI がない） | Web UI を追加したとき | 2027-01-02 |

## Windows での OS 制約に伴うテスト調整

テストへの `skip` / `xfail` は追加せず全件を実行しますが、以下の 3 箇所は Windows（NTFS / Win32 API）の制約により POSIX と完全には同一の条件を作れないため、同経路または代替対象で検証しています（POSIX 側では元の検証内容をすべて維持しています）。

| テスト箇所 | Windows での調整内容 | 理由（OS 制約） |
| --- | --- | --- |
| `tests/test_merge_base.py` (`test_file_named_like_object_is_not_a_path`) | `SHA:パス` 形式の作業ツリーファイルを作成せず、比較処理のみを実行 | NTFS はファイル名に `:` を配置できない |
| `tests/test_sarif.py` (`test_sarif_file_rejects_non_regular_files_and_preserves_them`) | FIFO・UNIX ドメインソケットの代わりにディレクトリ・ディレクトリリンク・`NUL` デバイスで通常ファイル以外の拒否を検証し、コマンド実行中の FIFO 作成競合テストは POSIX のみで実施 | Windows には `os.mkfifo` がない |
| `tests/test_repository.py` (`test_repository_path_that_is_not_utf8`) | 非 UTF-8 バイト列パスの代わりに、非 ASCII の UTF-8 日本語パス（`C:/acv-日本語`）で同一経路を検証 | Windows の `os.fsdecode` は厳格な UTF-8 のみを扱う |

## 弱体化の確認（レビュー時）

- [ ] `acv check --base origin/main --head HEAD --merge-base` が合格（テスト削除・件数減少・skip追加・閾値引き下げなし）
- [ ] 期待値を緩めていない（完全一致を部分一致や存在確認にしていない）
- [ ] カバレッジの除外・`.local-ci.yml` の skip・段階の削除を追加していない（追加したなら理由をこの文書に記録）
- [ ] 外部通信はモックかローカルのフェイクだけ
