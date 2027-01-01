"""言語別のパターンを使った差分のヒューリスティック検査。"""

import difflib
import re
from pathlib import PurePosixPath

from .catalog import CATALOG, DEFAULT_LANG, UI, Lang, render, validate_lang
from .models import Finding
from .repository import Change

# 検査するのは信頼できない PR の内容なので、以下の正規表現は長い空白などを与えられても
# 線形時間で終わるように書く。隣り合う繰り返しが同じ文字に一致してはならない。

# 対応言語はこの表に追加できる。
TEST_PATTERNS = {
    ".py": r"^[^\S\n]*(?:async\s+)?def\s+test_\w+\s*\(",
    # 正規表現の /x/.test(s) などを数えないよう、受け手はテストのものだけを認める。
    # 「.」の後の空白は同じ行だけを見る。改行まで見ると、句点で終わるコメントの次のテストを見逃す。
    ".js": (
        r"(?:(?<![.#\w$ \t])|(?<![. \t])[ \t]++)"
        r"(?:Deno\s*\.\s*test\s*\.\s*ignore|"
        r"(?:(?:Deno|QUnit|t)\s*\.\s*test|it|test)(?:\s*\.\s*(?:skip|only|todo))?)\s*\("
    ),
}
for suffix in (".jsx", ".ts", ".tsx", ".mjs", ".cjs"):
    TEST_PATTERNS[suffix] = TEST_PATTERNS[".js"]

SKIP = re.compile(
    r"pytest\s*\.\s*mark\s*\.\s*(?:skipif|skip|xfail)\b|"
    r"pytest\s*\.\s*(?:skip|xfail)\s*\(|"
    r"\b(?:it|test|describe)\s*\.\s*(?:skip|only|todo)\b|\b(?:xit|xtest|xdescribe)\s*\(|"
    r"\bDeno\s*\.\s*test\s*\.\s*ignore\b"
)
SUPPRESSION = re.compile(
    r"#\s*(?:noqa\b|type:\s*ignore\b)|eslint-disable|@ts-(?:ignore|expect-error)\b"
)
EMPTY_ASSERTION = re.compile(r"\bassert\s+(?:True|1)\s*(?:$|#|,)|\bexpect\s*\(\s*true\s*\)")
ASSERTION = re.compile(r"\bassert\b|\b(?:expect|assert\w*)\s*\(")
THRESHOLD = re.compile(
    r"(?P<key>--cov-fail-under|--fail-under|fail_under|statements|branches|functions|lines)"
    r"[\s\"']*+(?:[:=]\s*+|(?<=\s))(?P<value>\d+(?:\.\d+)?)"
)
# 閾値の例を書くだけで、設定としては読まれない文書。
PROSE_SUFFIXES = {".md", ".mdx", ".markdown", ".rst", ".txt", ".adoc"}
# 1行に収まるブロックコメントと、前の行から続くブロックコメントの終わりまで。
# src/* と */tests のような glob を消さないよう、名前や引用符などに続く「/*」は対象にしない。
BLOCK_COMMENT = re.compile(r"^\s*\*+\s.*?\*/|(?<![^\s\d{(\[,;:=])/\*.*?\*/")
# 行頭の「;」は INI、「/*」と「*」は次の行へ続くブロックコメント。
# 行の途中では、URL などと区別するため、空白に続く「#」と「//」だけをコメントとみなす。
COMMENT = re.compile(r"^\s*(?:[#;]|//|/?\*+(?:\s|$))|\s(?:#|//)")


def has_test_name(path: str) -> bool:
    """名前がテストのものか。jest.test.config.js のような設定は、名前に .test. があっても除く。"""
    file = PurePosixPath(path.lower())
    return (
        file.suffix in TEST_PATTERNS
        and not file.stem.endswith(".config")
        and (
            file.name.startswith("test_")
            or file.stem.endswith("_test")
            or ".test." in file.name
            or ".spec." in file.name
        )
    )


def is_test(path: str) -> bool:
    file = PurePosixPath(path)
    return has_test_name(path) or (
        file.suffix.lower() in TEST_PATTERNS
        and bool({"tests", "test", "__tests__"} & set(file.parts[:-1]))
    )


def may_set_threshold(change: Change) -> bool:
    """閾値の設定になりうるファイルか。文書、テストコード内の例、バイナリを除く。

    tests/jest.config.js のような設定もあるため、テストかどうかはディレクトリでは決めない。
    NUL は変更前だけを見る。変更後も見ると、設定のコメントに NUL を足すだけで検査を外せる。
    """
    return (
        PurePosixPath(change.path).suffix.lower() not in PROSE_SUFFIXES
        and not has_test_name(change.path)
        and "\0" not in change.before
    )


def added_lines(change: Change) -> list[tuple[int, str]]:
    before, after = change.before.splitlines(), change.after.splitlines()
    matcher = difflib.SequenceMatcher(a=before, b=after, autojunk=False)
    return [
        (index + 1, after[index])
        for tag, _, _, start, end in matcher.get_opcodes()
        if tag in ("insert", "replace")
        for index in range(start, end)
    ]


def strip_comment(line: str) -> str:
    """行からコメントを除く。

    最後の「*/」より後ろには閉じた組がないため、そこまでだけを置き換える。閉じない「/*」が
    並んでいても、そのたびに行末まで探すことがない。
    """
    head, close, tail = line.rpartition("*/")
    line = BLOCK_COMMENT.sub(" ", head + close) + tail
    comment = COMMENT.search(line)
    return line[: comment.start()] if comment else line


def thresholds(text: str) -> dict[tuple[str, int], tuple[float, int, str]]:
    values: dict[tuple[str, int], tuple[float, int, str]] = {}
    counts: dict[str, int] = {}
    has_coverage_threshold = "coverageThreshold" in text
    for number, line in enumerate(text.removeprefix("\ufeff").splitlines(), 1):
        for match in THRESHOLD.finditer(strip_comment(line)):
            key = match["key"]
            if (
                key in {"statements", "branches", "functions", "lines"}
                and not has_coverage_threshold
            ):
                continue
            index = counts.get(key, 0)
            counts[key] = index + 1
            values[key, index] = (float(match["value"]), number, line.strip())
    return values


def inspect(changes: list[Change], *, lang: Lang = DEFAULT_LANG) -> list[Finding]:
    resolved = validate_lang(lang)
    findings: list[Finding] = []
    for change in changes:

        def emit(
            rule_id: str,
            line: int,
            evidence: str,
            path: str = change.path,
        ) -> None:
            rule = CATALOG[rule_id]
            findings.append(
                Finding(rule_id, rule.severity, path, line, rule.message.get(resolved), evidence)
            )

        if change.renamed_to is not None and not (
            is_test(change.path) and not is_test(change.renamed_to)
        ):
            # 移動元は、移動先の Change で移動前の内容と比べて検査する。
            # テストがテストとして検出されないパスへ移った場合だけ、削除として扱う。
            continue
        suffix = PurePosixPath(change.path).suffix.lower()
        is_source = suffix in TEST_PATTERNS
        test = is_test(change.path)
        if test and change.deleted:
            evidence = (
                render(UI["evidence_moved_out"], resolved, new=change.renamed_to)
                if change.renamed_to is not None
                else UI["evidence_deleted_file"].get(resolved)
            )
            emit("TEST_FILE_DELETED", 1, evidence)
        if test:
            pattern = TEST_PATTERNS[suffix]
            for rule_id, expression in (
                ("TEST_COUNT_DECREASED", pattern),
                ("ASSERTION_DECREASED", ASSERTION.pattern),
            ):
                old = len(re.findall(expression, change.before, re.MULTILINE))
                new = len(re.findall(expression, change.after, re.MULTILINE))
                if new < old:
                    old_lines = change.before.splitlines()
                    old_line = next(
                        (i for i, value in enumerate(old_lines, 1) if re.search(expression, value)),
                        1,
                    )
                    emit(
                        rule_id,
                        old_line,
                        render(UI["evidence_count_decreased"], resolved, old=old, new=new),
                    )
        # 対応言語のファイルでしか使わないため、ほかでは重い差分計算をしない。
        for number, line in added_lines(change) if is_source else []:
            if SKIP.search(line):
                emit("TEST_DISABLED", number, line.strip())
            if test and EMPTY_ASSERTION.search(line):
                emit("EMPTY_ASSERTION", number, line.strip())
            if SUPPRESSION.search(line):
                emit("SUPPRESSION_ADDED", number, line.strip())
        if may_set_threshold(change):
            old_thresholds = thresholds(change.before)
            for key, (value, number, source) in thresholds(change.after).items():
                if key in old_thresholds and value < old_thresholds[key][0]:
                    emit("COVERAGE_LOWERED", number, source)
        if change.path.endswith((".snap", ".snapshot")):
            emit("SNAPSHOT_UPDATED", 1, UI["evidence_snapshot"].get(resolved))
    return findings
