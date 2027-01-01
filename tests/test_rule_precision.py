"""ルールの精度の検証。誤検出をなくし、本物の弱体化を見逃さないことを対で確かめる。

自己検査（acv check）が文字列に反応しないよう、無効化の書き方は組み立てて作る。
"""

import re

import pytest

from agent_change_verifier.repository import Change
from agent_change_verifier.rules import TEST_PATTERNS, inspect, is_test

JS_SUFFIXES = [".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"]
KEPT = "it('残るテスト', () => {})\n"


def rule_ids(path: str, before: str, after: str) -> list[str]:
    return [finding.rule_id for finding in inspect([Change(path, before, after, False)])]


def count(line: str, suffix: str = ".js") -> int:
    return len(re.findall(TEST_PATTERNS[suffix], line, re.MULTILINE))


# FP-1: JS/TS のテストの件数


@pytest.mark.parametrize(
    "line",
    [
        "/x/.test(s)",
        "/x/giu.test(s)",
        "regex.test(value)",
        "obj?.test(x)",
        "shell.test('-f', path)",
        "new RegExp('x').test(s)",
        "/long/u\n    .test(name)",
        "$test(value)",
        "mytest(value)",
        "my$it(value)",
        "regexDeno.test(value)",
        "myQUnit.test(value)",
        "input.t.test(value)",
        "$t.test(value)",
        "format.test(value)",
        # テストの受け手でも、存在しない呼び方は数えない。
        "t.it('例')",
        "Deno.it('例')",
        "QUnit.it('例')",
        "submit(form)",
        "await(promise)",
        "test.each([1])('例', () => {})",
        "test",
    ],
)
def test_non_test_calls_are_not_counted(line: str) -> None:
    assert count(line) == 0
    assert rule_ids("app.test.js", KEPT + line, KEPT) == []


@pytest.mark.parametrize("receiver", ["", "Deno.", "QUnit.", "t.", "Deno . ", "t\n  ."])
@pytest.mark.parametrize("modifier", ["", "skip", "only", "todo"])
def test_receivers_and_modifiers_are_counted(receiver: str, modifier: str) -> None:
    suffix = f".{modifier}" if modifier else ""
    line = f"{receiver}test{suffix}('消えるテスト', () => {{}})"
    assert count(line) == 1
    assert rule_ids("app.test.js", KEPT + line, KEPT) == ["TEST_COUNT_DECREASED"]


@pytest.mark.parametrize("modifier", ["", ".skip", ".only", ".todo", " . skip", "\n.only"])
def test_it_is_counted(modifier: str) -> None:
    assert count(f"it{modifier} ('例', () => {{}})") == 1


@pytest.mark.parametrize("prefix", ["", "  ", "{", ";", "(", "await ", "=> ", "\t"])
def test_preceding_characters_do_not_hide_tests(prefix: str) -> None:
    for call in ("it('例')", "test('例')", "t.test('例')", "Deno.test('例')", "QUnit.test('例')"):
        assert count(prefix + call) == 1


@pytest.mark.parametrize("suffix", JS_SUFFIXES)
def test_all_javascript_suffixes_share_the_pattern(suffix: str) -> None:
    before = KEPT + "expect(/x/.test(s))\n"
    after = KEPT + "expect(s)\n"
    assert rule_ids(f"app.test{suffix}", before, after) == []
    assert rule_ids(f"app.test{suffix}", KEPT + "t.test('例')\n", KEPT) == ["TEST_COUNT_DECREASED"]


def test_removed_regex_check_does_not_hide_a_removed_test() -> None:
    before = KEPT + "test('消える', () => {})\nconst ok = /x/.test(s)\n"
    findings = inspect([Change("app.test.ts", before, KEPT, False)])
    assert [finding.rule_id for finding in findings] == ["TEST_COUNT_DECREASED"]
    assert "2 → 1" in findings[0].evidence


def test_added_regex_check_does_not_offset_a_removed_test() -> None:
    before = KEPT + "test('消える', () => {})\n"
    after = KEPT + "const ok = /x/.test(s)\n"
    assert rule_ids("app.test.ts", before, after) == ["TEST_COUNT_DECREASED"]


def test_comments_and_strings_are_still_counted() -> None:
    # 構文は解析しない。コメントと文字列の中の呼び出しに反応する制限は変わらない。
    for line in ("// it('例')", "const source = \"test('例')\""):
        assert rule_ids("app.test.ts", KEPT + line, KEPT) == ["TEST_COUNT_DECREASED"]


# FP-2: カバレッジの閾値


CONFIGS = [
    ("pyproject.toml", "[tool.coverage.report]\nfail_under = {}\n"),
    ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "--cov=app --cov-fail-under={}"\n'),
    ("setup.cfg", "[coverage:report]\nfail_under = {}\n"),
    (".coveragerc", "[report]\nfail_under={}\n"),
    ("pytest.ini", "[pytest]\naddopts = --cov-fail-under={}\n"),
    ("tox.ini", "[testenv]\ncommands = coverage report --fail-under={}\n"),
    ("Makefile", "test:\n\tpytest --cov-fail-under={}\n"),
    (".github/workflows/ci.yml", "      - run: pytest --cov-fail-under={}\n"),
    ("noxfile.py", 'session.run("coverage", "report", "--fail-under={}")\n'),
    ("scripts/ci.py", 'run(["pytest", "--cov-fail-under={}"])\n'),
    ("package.json", '{{"jest": {{"coverageThreshold": {{"global": {{"lines": {}}}}}}}}}\n'),
    ("jest.config.js", "coverageThreshold: {{\n  global: {{\n    branches: {},\n  }},\n}},\n"),
    ("jest.config.ts", "coverageThreshold: {{ global: {{ functions: {} }} }}\n"),
    ("vitest.config.ts", "coverageThreshold: {{ global: {{ statements: {} }} }}\n"),
    ("vitest.config.mjs", "coverageThreshold: {{ lines: {} }}\n"),
    # テスト用ディレクトリにあっても、名前がテストでなければ設定として扱う。
    ("tests/jest.config.js", "coverageThreshold: {{ global: {{ lines: {} }} }}\n"),
    ("test/conftest.py", 'OPTIONS = "--cov-fail-under={}"\n'),
]


@pytest.mark.parametrize(("path", "template"), CONFIGS)
def test_lowered_threshold_in_configuration_is_detected(path: str, template: str) -> None:
    assert rule_ids(path, template.format(90), template.format(80)) == ["COVERAGE_LOWERED"]
    assert rule_ids(path, template.format(80), template.format(90)) == []
    assert rule_ids(path, template.format(90), template.format(90) + "\n") == []


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "docs/guide.markdown",
        "docs/index.rst",
        "notes.txt",
        "manual.adoc",
        "README.MD",
        "docs/Guide.Rst",
    ],
)
def test_thresholds_in_documents_are_ignored(path: str) -> None:
    for template in ("pytest --cov-fail-under={}\n", "coverageThreshold: {{ lines: {} }}\n"):
        assert rule_ids(path, template.format(90), template.format(80)) == []


@pytest.mark.parametrize(
    "path", ["config", "ci/md", "a.mdc", "txt", "README.md.toml", "test_ci.toml", "ci.test.yml"]
)
def test_other_suffixes_are_not_ignored(path: str) -> None:
    assert rule_ids(path, "fail_under = 90", "fail_under = 80") == ["COVERAGE_LOWERED"]


@pytest.mark.parametrize(
    "path",
    [
        "test_report.py",
        "src/report_test.py",
        "src/report.test.js",
        "src/report.spec.ts",
        "__tests__/threshold.test.tsx",
    ],
)
def test_thresholds_in_test_code_are_ignored(path: str) -> None:
    assert is_test(path)
    before = "coverageThreshold\nlines: 90\nfail_under = 90\n"
    assert rule_ids(path, before, before.replace("90", "80")) == []


def test_lower_section_inserted_in_test_code_is_ignored() -> None:
    # 実際の PR で見つかった形。架空の閾値を前に足すと、出現順がずれて引き下げに見えた。
    before = "coverageThreshold: { statements: 100 }\n"
    after = "coverageThreshold: { statements: 50 }\n" + before
    assert rule_ids("reporter.test.js", before, after) == []


@pytest.mark.parametrize("binary_side", ["before", "after"])
def test_binary_content_is_ignored(binary_side: str) -> None:
    before, after = "fail_under = 90\n", "fail_under = 80\n"
    if binary_side == "before":
        before += "\0"
    else:
        after += "\0"
    assert rule_ids("data.bin", before, after) == []


@pytest.mark.parametrize(
    "template",
    [
        "# fail_under = {}",
        "  #fail_under = {}",
        "; fail_under = {}",
        "  ;fail_under = {}",
        "// --cov-fail-under={}",
        "  //--cov-fail-under={}",
        "/* --cov-fail-under={} */",
        "/** --cov-fail-under={}",
        " * --cov-fail-under={}",
        " ** --cov-fail-under={} */",
        "key = 1  # fail_under = {}",
        "key = 1\t#fail_under = {}",
        "key: 1, // --cov-fail-under={}",
    ],
)
def test_thresholds_in_comments_are_ignored(template: str) -> None:
    assert rule_ids("config", template.format(90), template.format(80)) == []


@pytest.mark.parametrize(
    "template",
    [
        "fail_under = {}  # 下限",
        "fail_under = {} // 下限",
        "url=https://example.com/#top --cov-fail-under={}",
        "echo 1; pytest --cov-fail-under={}",
        "echo 1 ; pytest --cov-fail-under={}",
        "pytest tests/* --cov-fail-under={}",
        "*.py --cov-fail-under={}",
        "/* 下限 */ --cov-fail-under={}",
        " * 下限 */ --cov-fail-under={}",
        "pytest -k 'a#b' --cov-fail-under={}",
    ],
)
def test_comment_markers_do_not_hide_settings(template: str) -> None:
    assert rule_ids("config", template.format(90), template.format(80)) == ["COVERAGE_LOWERED"]


def test_comment_does_not_shift_the_matching_order() -> None:
    # 元の値をコメントに残して下げる書き方。コメントも数えると順番がずれて見逃していた。
    before = "fail_under = 90\n"
    after = "# fail_under = 90\nfail_under = 80\n"
    findings = inspect([Change("pyproject.toml", before, after, False)])
    assert [(f.rule_id, f.line) for f in findings] == [("COVERAGE_LOWERED", 2)]
    assert findings[0].evidence == "fail_under = 80"


def test_added_comment_is_not_a_reduction() -> None:
    before = "fail_under = 90\n"
    assert rule_ids("pyproject.toml", before, "# 以前は fail_under = 50\n" + before) == []


def test_other_rules_still_inspect_test_files_and_directories() -> None:
    marker = "@pytest.mark." + "skip"
    assert rule_ids("test_app.py", "", marker) == ["TEST_DISABLED"]
    assert is_test("tests/helper.py")
    assert is_test("pkg/__tests__/helper.ts")
    assert not is_test("tests/data.json")
    assert not is_test("src/app.py")
    assert not is_test("tests.py")
