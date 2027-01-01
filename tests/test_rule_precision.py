"""ルールの精度の検証。誤検出をなくし、本物の弱体化を見逃さないことを対で確かめる。

自己検査（acv check）が文字列に反応しないよう、無効化の書き方は組み立てて作る。
"""

import importlib.util
import json
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from agent_change_verifier.repository import Change
from agent_change_verifier.rules import (
    TEST_PATTERNS,
    THRESHOLD,
    has_test_name,
    inspect,
    is_test,
    strip_comment,
)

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
        # ES2022 のプライベートメソッド。
        "this.#test(value)",
        "this.#it(value)",
        # 「.」の後に空白があっても、メソッドの呼び出しとして扱う。
        "regex. test(value)",
        "regex.\ttest(value)",
        "regex.\t  test(value)",
        "obj ?. test(value)",
        "map. it(value)",
        "input. t.test(value)",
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


@pytest.mark.parametrize("call", ["Deno.test.{}(", "Deno . test . {} ("])
def test_deno_ignore_is_counted_and_reported_as_disabled(call: str) -> None:
    # 件数に数えるだけだと、有効なテストを無効にしたときに減少として現れず、見逃す。
    ignored = call.format("ignore") + "'例', () => {})\n"
    assert count(ignored) == 1
    assert rule_ids("app.test.ts", "Deno.test('例', () => {})\n", ignored) == ["TEST_DISABLED"]
    assert rule_ids("app.test.ts", KEPT + ignored, KEPT) == ["TEST_COUNT_DECREASED"]


@pytest.mark.parametrize("receiver", ["", "it.", "QUnit.", "t."])
def test_ignore_is_counted_only_for_deno(receiver: str) -> None:
    assert count(f"{receiver}test.ignore('例')") == 0


@pytest.mark.parametrize("call", ["it('例')", "test('例')", "Deno.test('例')"])
def test_sentence_end_does_not_hide_the_test_on_the_next_line(call: str) -> None:
    for before in ("// 説明. \n", "// See foo.\n  ", "/* Note. */ ", "const a = 1.\n\t"):
        assert count(before + call) == 1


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


@pytest.mark.parametrize(
    "prefix", ["", "    ", "\t", "\f", "\n", "x\n\n  \n    ", "async ", "  async  "]
)
def test_python_tests_are_counted_regardless_of_indentation(prefix: str) -> None:
    line = f"{prefix}def test_a():\n"
    assert count(line, ".py") == 1
    assert count(line + line.replace("test_a", "helper"), ".py") == 1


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
    ("pytest.ini", "[pytest]\naddopts = --cov-fail-under {}\n"),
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
        "docs/coverage.mdx",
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
        "jest.config.test.js",
        # 大文字の拡張子と名前。
        "test_report.PY",
        "src/report.test.TS",
        "Report.TEST.JS",
        "src/Report_Test.py",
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


@pytest.mark.parametrize(
    "path",
    [
        "jest.test.config.js",
        "vitest.test.config.ts",
        "vitest.spec.config.mjs",
        "Jest.Test.Config.JS",
        "test_app.config.js",
    ],
)
def test_configuration_named_like_a_test_is_inspected(path: str) -> None:
    template = "export default {{ coverageThreshold: {{ global: {{ lines: {} }} }} }}\n"
    assert rule_ids(path, template.format(90), template.format(80)) == ["COVERAGE_LOWERED"]
    assert not has_test_name(path)
    assert not is_test(path)
    # テスト用ディレクトリにあるものは、今までどおりテストとしても扱う。
    assert is_test(f"tests/{path}")


@pytest.mark.parametrize("path", ["test_app.PY", "tests/helper.Py", "src/app.test.TS"])
def test_uppercase_suffix_is_inspected_as_a_test(path: str) -> None:
    kept, removed = (
        ("def test_a(): pass\n", "def test_b(): pass\n")
        if path.lower().endswith(".py")
        else (KEPT, "it('消える', () => {})\n")
    )
    assert rule_ids(path, kept + removed, kept) == ["TEST_COUNT_DECREASED"]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("fail_under = 90\n\0", "fail_under = 80\n\0"),
        ("fail_under = 90\n\0", "fail_under = 80\n"),
        ("", "fail_under = 80\n\0"),
    ],
    ids=["変更", "変更後はテキスト", "追加"],
)
def test_binary_content_is_ignored(before: str, after: str) -> None:
    assert rule_ids("data.bin", before, after) == []


@pytest.mark.parametrize(
    ("path", "before", "after"),
    [
        (".coveragerc", "[report]\nfail_under = 90\n", "# \0\n[report]\nfail_under = 10\n"),
        (".coveragerc", "fail_under = 90\n", "# \0\nfail_under = 10\n"),
        ("setup.cfg", "fail_under = 90\n", "fail_under = 10 # \0\n"),
        (
            "jest.config.js",
            "module.exports = { coverageThreshold: { global: { lines: 90 } } }\n",
            "// \0\nmodule.exports = { coverageThreshold: { global: { lines: 10 } } }\n",
        ),
    ],
)
def test_added_nul_does_not_hide_a_lowered_threshold(path: str, before: str, after: str) -> None:
    # coverage.py も Node.js も、コメントの中の NUL を受け入れて低い閾値を使う。
    assert rule_ids(path, before, after) == ["COVERAGE_LOWERED"]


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
        # 閉じないブロックコメントは、次の行へ続くコメントとして扱う。
        "/* fail_under = {}",
        "  /* /* fail_under = {}",
        "/*fail_under = {}*/",
        "const x = 1; /* fail_under = {} */",
        "const x = 1/* fail_under = {} */",
        "/* a */ // fail_under = {}",
        "key = 1/* a */// fail_under = {}",
        "/* a */ /* fail_under = {} */",
        "// /* a */ fail_under = {}",
        "# /* a */ fail_under = {}",
        " * #1 fail_under = {} */",
        # BOM は行頭のコメントの判定を妨げない。
        "\ufeff# fail_under = {}",
        "\ufeff// fail_under = {}",
        "\ufeff/* fail_under = {} */",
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
        # ブロックコメントの中の記号で、後ろの設定を隠せない。
        "/* #1 */ fail_under = {}",
        "/* a # b */ fail_under = {}",
        "/* a // b */ fail_under = {}",
        "/* a /* #1 */ fail_under = {}",
        "/* a */ /* #1 */ fail_under = {}",
        "/* a */ fail_under = {} /* #1 */",
        "/** #1 **/ fail_under = {}",
        " * #1 */ fail_under = {}",
        "key = 1/* #1 */, fail_under = {}",
        "fail_under = /* #1 */ {}",
        "fail_under = {} /* 閉じない",
        # glob の「/*」と「*/」の組はコメントではない。
        "coverage report --include=src/* --fail-under={} --omit=*/tests/*",
        "coverage report --include='src/*' --fail-under={} --omit='*/tests/*'",
        "coverage report --include='/*' --fail-under={} --omit='*/tests/*'",
        "*.py --cov-fail-under={} --ignore=*/slow",
        "pytest $(TESTS)/* --cov-fail-under={} --ignore=$(TESTS)/*/slow",
        "\ufefffail_under = {}",
    ],
)
def test_comment_markers_do_not_hide_settings(template: str) -> None:
    assert rule_ids("config", template.format(90), template.format(80)) == ["COVERAGE_LOWERED"]


@pytest.mark.parametrize(
    "template", ["fail_under{}", "fail_under'{}'", "global: {{ lines: {} }}", "functions = {}"]
)
def test_values_that_are_not_thresholds_are_ignored(template: str) -> None:
    # 区切りのない数値と、coverageThreshold のないファイルの lines など。
    assert rule_ids("config", template.format(90), template.format(80)) == []


def test_comment_does_not_shift_the_matching_order() -> None:
    # 元の値をコメントに残して下げる書き方。コメントも数えると順番がずれて見逃していた。
    before = "fail_under = 90\n"
    after = "# fail_under = 90\nfail_under = 80\n"
    findings = inspect([Change("pyproject.toml", before, after, False)])
    assert [(f.rule_id, f.line) for f in findings] == [("COVERAGE_LOWERED", 2)]
    assert findings[0].evidence == "fail_under = 80"


def test_inline_block_comment_does_not_shift_the_matching_order() -> None:
    before = "coverageThreshold: { lines: 90 }\n"
    for after in (
        "/* lines: 99 */ coverageThreshold: { lines: 50 }\n",
        "coverageThreshold: {/* lines: 99 */ lines: 50 }\n",
        "coverageThreshold: { branches: 1/* lines: 99 */, lines: 50 }\n",
    ):
        findings = inspect([Change("jest.config.js", before, after, False)])
        assert [(f.rule_id, f.evidence) for f in findings] == [("COVERAGE_LOWERED", after.strip())]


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


# 長い入力: 信頼できない PR の1行で検査を止められないこと。


SIZE = 50_000
LIMIT_SECONDS = 0.05


def fastest(action: Callable[[], object]) -> float:
    """ほかの処理の負荷に左右されないよう、3回のうち最短を採る。"""
    elapsed = []
    for _ in range(3):
        started = time.perf_counter()
        action()
        elapsed.append(time.perf_counter() - started)
    return min(elapsed)


@pytest.mark.parametrize(
    ("suffix", "content"),
    [
        (".js", "test" + " " * SIZE + "x"),
        (".js", "it" + "\n" * SIZE + "x"),
        (".js", "Deno." + " " * SIZE + "test" + " " * SIZE + "x"),
        (".js", "Deno" + " " * SIZE + "." + " " * SIZE + "test" + " " * SIZE + "x"),
        (".js", "Deno.test" + " " * SIZE + "." + " " * SIZE + "x"),
        (".js", "t" + " " * SIZE + ".test" + " " * SIZE + ".only" + " " * SIZE + "x"),
        (".js", "regex." + " " * SIZE + "test" + " " * SIZE + "("),
        (".js", "t " * SIZE),
        (".py", "\n" * SIZE + "x"),
        (".py", " \n" * SIZE + "x"),
        (".py", "def" + " " * SIZE + "x"),
        (".py", "def test_" + "a" * SIZE + " " * SIZE + "x"),
    ],
)
def test_test_patterns_finish_in_linear_time(suffix: str, content: str) -> None:
    pattern = re.compile(TEST_PATTERNS[suffix], re.MULTILINE)
    assert fastest(lambda: pattern.findall(content)) < LIMIT_SECONDS


@pytest.mark.parametrize(
    "line",
    [
        "fail_under" + " " * SIZE + "x",
        "fail_under" + '"' * SIZE + "x",
        "fail_under" + " \"'" * SIZE + "x",
        "fail_under" + " " * SIZE + "=" + " " * SIZE + "x",
        "--cov-fail-under" + "\t" * SIZE + "x",
        "lines " * SIZE,
        " " * SIZE + "x",
        "/*" * SIZE,
        " /*" * SIZE,
        "*/" + " /*" * SIZE,
        "/* " * SIZE + "*/",
        "/* */ " * SIZE,
        "*" * SIZE + "x",
        "* " * SIZE + "*/" + " " * SIZE,
    ],
)
def test_threshold_patterns_finish_in_linear_time(line: str) -> None:
    assert fastest(lambda: list(THRESHOLD.finditer(strip_comment(line)))) < LIMIT_SECONDS


@pytest.mark.parametrize(
    ("path", "unit"),
    [("app.test.js", "test" + " " * SIZE + "x\n"), (".coveragerc", "lines" + " " * SIZE + "x\n")],
)
def test_inspection_of_long_input_finishes(path: str, unit: str) -> None:
    change = Change(path, unit, unit + unit, False)
    assert fastest(lambda: inspect([change])) < LIMIT_SECONDS


# 計測用のスクリプト


CASE = {"repo": "owner/name", "pr": 1, "base": "a" * 40, "head": "b" * 40}
REPORT = {"comparison": {"base": "c" * 40}, "changed_files": ["a.py"], "findings": [{}, {}]}


@pytest.fixture
def script() -> ModuleType:
    path = Path(__file__).parents[1] / "scripts" / "measure_precision.py"
    spec = importlib.util.spec_from_file_location("measure_precision", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_script(
    script: ModuleType, tmp_path: Path, corpus: object, *options: str
) -> tuple[int, list[dict[str, Any]]]:
    (tmp_path / "corpus.json").write_text(json.dumps(corpus), encoding="utf-8")
    (tmp_path / "repos" / "owner__name").mkdir(parents=True, exist_ok=True)
    output = tmp_path / "result.json"
    paths = [str(tmp_path / "corpus.json"), str(tmp_path / "repos"), str(output)]
    code = script.main([*paths, *options])
    return code, json.loads(output.read_text(encoding="utf-8"))


def fake_run(
    monkeypatch: pytest.MonkeyPatch, code: int, stdout: bytes, stderr: bytes = b""
) -> list[list[str]]:
    commands: list[list[str]] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        commands.append(command)
        return subprocess.CompletedProcess(command, code, stdout, stderr)

    monkeypatch.setattr(subprocess, "run", run)
    return commands


def test_script_records_the_report(
    script: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    commands = fake_run(monkeypatch, 1, json.dumps(REPORT).encode())
    code, rows = run_script(script, tmp_path, [CASE, {**CASE, "base": "--help"}])
    assert code == 0
    assert [(row["exit"], row["changed"], len(row["findings"])) for row in rows] == [(1, 1, 2)] * 2
    assert "2 件 / 終了コード {0: 0, 1: 2, 2: 0} / 検出 4 件" in capsys.readouterr().out
    # オプションに見える値も、値としてだけ渡す。対象のコードを実行する指定は渡さない。
    prefix = ["-I", "-X", "utf8", "-m", "agent_change_verifier", "check", "--merge-base"]
    assert sorted(command[1:] for command in commands) == [
        [*prefix, base, f"--head={'b' * 40}", "--format", "json"]
        for base in ("--base=--help", f"--base={'a' * 40}")
    ]


@pytest.mark.parametrize(
    "repo",
    [
        "..",
        ".",
        "../name",
        "owner/..",
        "./name",
        "owner",
        "",
        "/etc",
        "a/b/c",
        "..\\evil",
        "owner\\name",
        "C:\\Windows",
        "C:/Windows",
        "owner/name\n",
        "owner/link",
    ],
)
def test_script_rejects_repositories_outside_the_root(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repo: str
) -> None:
    commands = fake_run(monkeypatch, 0, json.dumps(REPORT).encode())
    (tmp_path / "repos").mkdir()
    (tmp_path / "repos" / "owner__link").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(SystemExit) as error:
        run_script(script, tmp_path, [CASE, {**CASE, "repo": repo}])
    assert error.value.code == 2
    assert commands == []


@pytest.mark.parametrize("corpus", [{}, None, [1], [{"repo": "owner/name"}], [{**CASE, "base": 1}]])
def test_script_rejects_a_malformed_corpus(
    script: ModuleType, tmp_path: Path, corpus: object
) -> None:
    with pytest.raises(SystemExit) as error:
        run_script(script, tmp_path, corpus)
    assert error.value.code == 2


@pytest.mark.parametrize("jobs", ["0", "-1", "x"])
def test_script_rejects_invalid_jobs(script: ModuleType, tmp_path: Path, jobs: str) -> None:
    with pytest.raises(SystemExit) as error:
        run_script(script, tmp_path, [CASE], f"--jobs={jobs}")
    assert error.value.code == 2


@pytest.mark.parametrize("output", ["missing/result.json", "corpus.json/result.json", "repos"])
def test_script_checks_the_output_before_measuring(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str
) -> None:
    commands = fake_run(monkeypatch, 0, json.dumps(REPORT).encode())
    (tmp_path / "corpus.json").write_text(json.dumps([CASE]), encoding="utf-8")
    (tmp_path / "repos").mkdir()
    paths = [str(tmp_path / name) for name in ("corpus.json", "repos", output)]
    with pytest.raises(SystemExit) as error:
        script.main(paths)
    assert error.value.code == 2
    assert commands == []


def test_script_continues_when_a_repository_is_missing(
    script: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, rows = run_script(script, tmp_path, [{**CASE, "repo": "owner/missing"}] * 2)
    assert code == 1
    assert [row["exit"] for row in rows] == [None, None]
    assert all("起動できません" in row["error"] for row in rows)
    output = capsys.readouterr()
    assert "終了コード {0: 0, 1: 0, 2: 0, None: 2}" in output.out
    assert "owner/missing" in output.err


@pytest.mark.parametrize(
    "stdout", [b"null", b"[]", b"1", b"", b"{", b'{"comparison": [1]}', b'{"findings": null}']
)
def test_script_records_unreadable_reports(
    script: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdout: bytes
) -> None:
    fake_run(monkeypatch, 0, stdout)
    code, rows = run_script(script, tmp_path, [CASE])
    assert (code, rows[0]["findings"]) == (1, [])
    assert "JSON ではありません" in rows[0]["error"]


def test_script_counts_unexpected_exit_codes(
    script: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_run(monkeypatch, 127, b"", "見つかりません".encode())
    code, rows = run_script(script, tmp_path, [CASE])
    assert (code, rows[0]["exit"], rows[0]["error"]) == (1, 127, "見つかりません")
    assert "終了コード {0: 0, 1: 0, 2: 0, 127: 1}" in capsys.readouterr().out


def test_script_runs_the_real_command(script: ModuleType, tmp_path: Path) -> None:
    # Git リポジトリではないため、acv は終了コード 2 を返す。起動の指定が正しいことを確かめる。
    code, rows = run_script(script, tmp_path, [CASE], f"--python={sys.executable}")
    assert (code, rows[0]["exit"]) == (1, 2)
    assert rows[0]["error"]
