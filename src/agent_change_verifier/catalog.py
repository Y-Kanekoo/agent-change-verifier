"""利用者へ表示する文言の正本。英語と日本語を同じ場所に置き、片方の書き忘れを型で防ぐ。"""

from typing import Final, Literal, NamedTuple, get_args

from .models import Severity

Lang = Literal["en", "ja"]
NoticeLevel = Literal["error", "warning", "note"]
LANGS: Final[tuple[Lang, ...]] = get_args(Lang)
DEFAULT_LANG: Final[Lang] = "ja"


def validate_lang(lang: str) -> Lang:
    """型検査を通らない呼び出しのために、実行時にも対応言語かを確かめる。"""
    if isinstance(lang, str):
        for supported in LANGS:
            if lang == supported:
                return supported
    raise ValueError(f"unsupported language: {lang!r}")


class Text(NamedTuple):
    en: str
    ja: str

    def get(self, lang: Lang) -> str:
        return self.en if validate_lang(lang) == "en" else self.ja


class Rule(NamedTuple):
    severity: Severity
    name: str  # SARIF の rule.name。翻訳しない。
    message: Text
    detail: Text


class Notification(NamedTuple):
    level: NoticeLevel
    name: str  # SARIF の notification.name。翻訳しない。
    summary: Text
    detail: Text


CATALOG: Final[dict[str, Rule]] = {
    "TEST_FILE_DELETED": Rule(
        "error",
        "TestFileDeleted",
        Text("A test file was deleted.", "テストファイルが削除されました。"),
        Text(
            "A test file was removed or moved to a path that is not recognized as a test.",
            "テストファイルが削除されたか、テストとして検出されないパスへ移動されました。",
        ),
    ),
    "TEST_COUNT_DECREASED": Rule(
        "error",
        "TestCountDecreased",
        Text("The number of test cases decreased.", "テストケース数が減少しました。"),
        Text(
            "Fewer test cases were found in the file than in the base version.",
            "比較元と比べて、ファイル内のテストケース数が減少しました。",
        ),
    ),
    "ASSERTION_DECREASED": Rule(
        "error",
        "AssertionDecreased",
        Text("The number of assertions decreased.", "アサーション数が減少しました。"),
        Text(
            "Fewer assertions were found in the test file than in the base version.",
            "比較元と比べて、テストファイル内のアサーション数が減少しました。",
        ),
    ),
    "TEST_DISABLED": Rule(
        "error",
        "TestDisabled",
        Text(
            "A test was disabled, or the run was limited to some tests.",
            "テストの無効化・実行限定が追加されました。",
        ),
        Text(
            "A skip, xfail, todo, or focused test marker was added to a source or test file.",
            "スキップ・xfail・todo・実行限定（only）の記述が追加されました。",
        ),
    ),
    "EMPTY_ASSERTION": Rule(
        "error",
        "EmptyAssertion",
        Text("An assertion that always passes was added.", "空のアサーションが追加されました。"),
        Text(
            "A trivial assertion such as assert True, assert 1, or expect(true) was added.",
            "assert True、assert 1、expect(true) などの常に通るアサーションが追加されました。",
        ),
    ),
    "COVERAGE_LOWERED": Rule(
        "error",
        "CoverageLowered",
        Text("A coverage threshold was lowered.", "カバレッジ閾値が引き下げられました。"),
        Text(
            "A configured coverage threshold value is lower than in the base version.",
            "設定されているカバレッジ閾値が、比較元より低い値へ変更されました。",
        ),
    ),
    "SUPPRESSION_ADDED": Rule(
        "warning",
        "SuppressionAdded",
        Text(
            "A lint or type-check suppression was added.",
            "lint・型検査の抑制が追加されました。",
        ),
        Text(
            "A linter or type-checker suppression comment was added to a source or test file.",
            "lint または型検査を抑制するコメントが追加されました。",
        ),
    ),
    "SNAPSHOT_UPDATED": Rule(
        "warning",
        "SnapshotUpdated",
        Text(
            "A snapshot expectation changed.",
            "スナップショットの期待値が変更されました。",
        ),
        Text(
            "A snapshot file was added, modified, or removed and should be reviewed manually.",
            "スナップショットファイルが追加・変更・削除されました。妥当性を人間が確認してください。",
        ),
    ),
    "CRITERION_FAILED": Rule(
        "error",
        "CriterionFailed",
        Text("An acceptance criterion was not met.", "受け入れ条件を満たしていません。"),
        Text(
            "An acceptance criterion defined in the criteria TOML file failed.",
            "受け入れ条件の TOML に定義された条件が不合格になりました。",
        ),
    ),
}

NOTIFICATIONS: Final[dict[str, Notification]] = {
    "CRITERION_FAILED": Notification(
        "error",
        "CriterionFailed",
        Text("An acceptance criterion was not met.", "受け入れ条件を満たしていません。"),
        Text(
            "An acceptance criterion without an in-repository file location failed.",
            "リポジトリ内の位置を示せない受け入れ条件が不合格になりました。",
        ),
    ),
    "CRITERION_NOT_RUN": Notification(
        "note",
        "CriterionNotRun",
        Text("A command criterion was not run.", "コマンド条件が未実行です。"),
        Text(
            "A command criterion was skipped because --run-commands was not passed.",
            "--run-commands が指定されなかったため、コマンド条件は実行されませんでした。",
        ),
    ),
}

UI: Final[dict[str, Text]] = {
    # ルール根拠
    "evidence_deleted_file": Text("entire file before the change", "削除前のファイル全体"),
    "evidence_moved_out": Text(
        "moved to {new}, which is not detected as a test",
        "{new} へ移動（テストとして検出されないパス）",
    ),
    "evidence_count_decreased": Text(
        "{old} -> {new} (line number before the change)",
        "{old} → {new}（削除前の行番号）",
    ),
    "evidence_snapshot": Text("Review the difference manually.", "差分を人間が確認してください。"),
    # 受け入れ条件根拠
    "criterion_not_run": Text(
        "not run (requires --run-commands)", "未実行（--run-commands が必要です）"
    ),
    "command_start_failed": Text(
        "The command could not be started. Check the executable.",
        "コマンドを起動できません。実行ファイルを確認してください。",
    ),
    "command_timeout": Text(
        "timed out after {seconds:g} seconds", "タイムアウト（{seconds:g} 秒）"
    ),
    "command_exit_code": Text("exit code {code}", "終了コード {code}"),
    "evidence_file_target": Text("target: {path}", "対象: {path}"),
    "evidence_file_pattern": Text(
        "target: {path} / regex: {pattern}", "対象: {path} / 正規表現: {pattern}"
    ),
    "evidence_diff_glob": Text(
        "glob: {pattern} / matches: {matches}", "glob: {pattern} / 一致: {matches}"
    ),
    "evidence_test_added_for": Text(
        "matching changes: {triggered} / tests added or changed: {tests_changed}",
        "対象変更: {triggered} / テスト追加・変更: {tests_changed}",
    ),
    "none": Text("none", "なし"),
    "yes": Text("yes", "あり"),
    "no": Text("no", "なし"),
    # CLI 出力
    "summary_line": Text(
        "Result: {verdict} (changed files: {count})",
        "判定: {verdict}（変更 {count} ファイル）",
    ),
    "verdict_passed": Text("PASSED", "合格"),
    "verdict_failed": Text("FAILED", "不合格"),
    "moved_line": Text(
        "Moved: {old} -> {new} (checked against the original content)",
        "移動: {old} → {new}（移動前の内容と比べて検査）",
    ),
    "evidence_line": Text("  Evidence: {evidence}", "  根拠: {evidence}"),
    "criterion_line": Text(
        "[criterion:{status}] {id} {description}",
        "[条件:{status}] {id} {description}",
    ),
    "status_passed": Text("passed", "合格"),
    "status_failed": Text("failed", "不合格"),
    "status_not_run": Text("not run", "未実行"),
    "note_commands_not_run": Text(
        "Note: Some command criteria were not run, so not every criterion has been confirmed.",
        "注意: 未実行のコマンド条件があります。受け入れ条件すべての合格は未確認です。",
    ),
    "note_base_diverged": Text(
        "Note: The base has commits that are not in the head. "
        "Use --merge-base to check only the changes made on the branch.",
        "注意: base に head へ取り込まれていないコミットがあります。"
        "ブランチの変更だけを検証するには --merge-base を指定してください。",
    ),
    "input_error": Text("Error: {reason}", "入力エラー: {reason}"),
    "arg_error_ja": Text(
        "Error: invalid arguments. See --help.",
        "引数エラー: 必須引数の不足または不正な値があります。--help を確認してください。",
    ),
    "os_error": Text(
        "File operation failed. Check permissions and paths.",
        "ファイル操作に失敗しました。権限とパスを確認してください。",
    ),
    "unexpected_error": Text("An unexpected error occurred.", "想定外のエラーが発生しました。"),
    # SARIF
    "srcroot_description": Text("Repository root.", "リポジトリのルート"),
    "sarif_help_footer": Text("Documentation: {uri}", "ドキュメント: {uri}"),
    # CLI ヘルプ
    "help_description": Text(
        "Verify agent-generated Git changes and acceptance criteria.",
        "エージェントの変更を検証します。",
    ),
    "help_lang": Text(
        "language of messages (default: %(default)s)",
        "表示言語（既定: %(default)s）",
    ),
    "help_check_lang": Text("language of messages", "表示言語"),
    "help_version": Text("show program's version number and exit", "バージョンを表示して終了"),
    "help_check": Text("Verify Git diffs and acceptance criteria", "差分と受け入れ条件を検証"),
    "help_base": Text("base Git ref", "比較元の Git 参照"),
    "help_head": Text(
        "head Git ref (default: working tree)", "比較先の Git 参照（省略時は作業ツリー）"
    ),
    "help_merge_base": Text(
        "compare from the merge base of base and head",
        "base と head の共通の祖先を比較元にする",
    ),
    "help_criteria": Text("path to acceptance criteria TOML file", "受け入れ条件の TOML"),
    "help_run_commands": Text("allow running command criteria", "条件のコマンド実行を許可"),
    "help_format": Text("output format", "出力形式"),
    "help_fail_on": Text("minimum severity that fails the check", "不合格とする重大度の閾値"),
    "help_sarif_file": Text(
        "write SARIF 2.1.0 output to this file", "SARIF 2.1.0 の出力先ファイル"
    ),
}

SHALLOW_HINT_EN = "This is a shallow clone; fetch the history with fetch-depth: 0."
SHALLOW_HINT_JA = "浅いクローンです。fetch-depth: 0 で履歴を取得してください。"

ERRORS: Final[dict[str, Text]] = {
    # repository.py
    "bad_git": Text(
        "Git command failed. Check the refs and repository.",
        "Git コマンドに失敗しました。参照とリポジトリを確認してください。",
    ),
    "git_not_found": Text(
        "No safe git executable was found in PATH. Ensure git is installed in an absolute PATH directory outside the current directory and repository.",
        "PATH に安全な git 実行ファイルが見つかりません。カレントディレクトリと検査対象リポジトリを除く PATH の絶対ディレクトリに git が必要です。",
    ),
    "shallow_hint": Text(SHALLOW_HINT_EN, SHALLOW_HINT_JA),
    "no_base": Text(
        "The base and the head have no common ancestor.",
        "比較元と比較先に共通の祖先がありません。",
    ),
    "no_base_shallow": Text(
        f"No common ancestor was found. {SHALLOW_HINT_EN}",
        f"共通の祖先が見つかりません。{SHALLOW_HINT_JA}",
    ),
    "uncertain_base": Text(
        f"Cannot determine the merge base. {SHALLOW_HINT_EN}",
        f"共通の祖先を確定できません。{SHALLOW_HINT_JA}",
    ),
    "many_bases": Text(
        "There is more than one merge base. Merge the latest base, or pass a commit SHA to --base.",
        "共通の祖先が複数あります。最新の base を取り込むか、--base に SHA を指定してください。",
    ),
    "resolve_ref": Text("Cannot resolve the ref {ref}.", "参照 {ref} を解決できません。"),
    "resolve_ref_shallow": Text(
        f"Cannot resolve the ref {{ref}}. {SHALLOW_HINT_EN}",
        f"参照 {{ref}} を解決できません。{SHALLOW_HINT_JA}",
    ),
    "unsafe_path": Text("Unsafe file path: {path}", "安全に扱えないファイルパスがあります: {path}"),
    "bad_object": Text(
        "Cannot read the Git object {oid}.", "Git のオブジェクトを読み込めません: {oid}"
    ),
    "bad_worktree": Text(
        "Cannot read the working tree (git add): {reason}",
        "作業ツリーを読み取れません（git add）: {reason}",
    ),
    # criteria.py
    "reserved_name": Text(
        "Cannot write files for command criteria because a path uses a Windows reserved device name: {path}",
        "Windows の予約名を含むため、command 用のファイルを書き出せません: {path}",
    ),
    "criterion_required_string": Text(
        "Criterion {key} must be a non-empty string.",
        "受け入れ条件の {key} は空でない文字列が必要です。",
    ),
    "criterion_toml_unreadable": Text(
        "Cannot read the acceptance criteria TOML file.",
        "受け入れ条件の TOML を読み込めません。",
    ),
    "criterion_missing_entries": Text(
        "Specify at least one [[criteria]] entry.",
        "[[criteria]] を1件以上指定してください。",
    ),
    "criterion_not_table": Text(
        "Each acceptance criterion must be a table.",
        "受け入れ条件はテーブルで指定してください。",
    ),
    "criterion_duplicate_id": Text(
        "Duplicate acceptance criterion id: {id}",
        "受け入れ条件の id が重複しています: {id}",
    ),
    "criterion_bad_severity": Text(
        "severity must be error or warning.",
        "severity は error または warning を指定してください。",
    ),
    "criterion_unsafe_path": Text(
        "path must be a relative path within the repository.",
        "path はリポジトリ内の相対パスで指定してください。",
    ),
    "criterion_bad_regex": Text(
        "Invalid regular expression for file_contains.",
        "file_contains の正規表現が不正です。",
    ),
    "criterion_bad_command": Text(
        "command must be a non-empty array of non-empty strings.",
        "command は空でない文字列の配列で指定してください。",
    ),
    "criterion_bad_timeout": Text(
        "timeout must be a positive finite number of seconds.",
        "timeout は正の有限秒数で指定してください。",
    ),
    "criterion_unknown_kind": Text(
        "Unsupported criterion kind: {kind}",
        "未対応の検査種別です: {kind}",
    ),
    # cli.py
    "bad_sarif_path": Text(
        "The SARIF output must be a file in an existing directory.",
        "SARIF の出力先には、既存のディレクトリ内のファイルを指定してください。",
    ),
}


def render(text: Text, lang: Lang, /, **values: object) -> str:
    """値が Text なら同じ言語で埋め込む。利用者由来の値は翻訳も加工もしない。"""
    resolved = validate_lang(lang)
    return text.get(resolved).format(
        **{
            key: value.get(resolved) if isinstance(value, Text) else value
            for key, value in values.items()
        }
    )
