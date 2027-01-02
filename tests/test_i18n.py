"""日英カタログ、言語指定、出力境界（文字コード・サロゲート・Actions ログ）を検証する。"""

import io
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from pathlib import Path
from string import Formatter
from typing import Any, cast

import pytest
from conftest import commit, write

from agent_change_verifier import REPOSITORY_URI, TOOL_NAME, __version__
from agent_change_verifier.catalog import (
    CATALOG,
    DEFAULT_LANG,
    ERRORS,
    LANGS,
    NOTIFICATIONS,
    UI,
    Lang,
    Text,
    validate_lang,
)
from agent_change_verifier.cli import main
from agent_change_verifier.criteria import Criterion, evaluate, load, run_command
from agent_change_verifier.output import (
    clean_value,
    dump,
    escape_unencodable_output,
    is_utf8_stream,
    log_text,
    one_line,
)
from agent_change_verifier.output import (
    write as write_output,
)
from agent_change_verifier.repository import Change, Comparison, VerificationError
from agent_change_verifier.rules import inspect
from agent_change_verifier.sarif import to_sarif

REPOSITORY = Path(__file__).resolve().parents[1]
JAPANESE = re.compile(r"[\u3000-\u30ff\u3400-\u9fff\uff00-\uffef]")

# 自己検査の誤反応を避けるため、ルール検出用の文字列は分割して組み立てる。
SKIP_LINE = "@pytest.mark." + "skip(reason='hold')"
EMPTY_LINE = "assert " + "True"
NOQA_LINE = "x = 1  # " + "noqa"
BASE_TEST = "def test_a():\n    assert 1 == 1\n\ndef test_b():\n    assert 2 == 2\n"
FEWER_TEST = "def test_a():\n    assert 1 == 1\n"


def strings(value: object) -> Iterator[str]:
    """JSON 内のすべてのキーと文字列を列挙する。"""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from strings(key)
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def lone_surrogates(text: str) -> list[str]:
    return [char for char in text if 0xD800 <= ord(char) <= 0xDFFF]


def visible_text(output: str, fmt: str) -> str:
    return output if fmt == "text" else "\n".join(strings(json.loads(output)))


def placeholders(template: str) -> set[tuple[str, str | None]]:
    return {
        (field_name, format_spec)
        for _, field_name, format_spec, _ in Formatter().parse(template)
        if field_name is not None
    }


def git_run(root: Path, *args: str) -> str:
    identity = (
        "-c",
        "user.name=tester",
        "-c",
        "user.email=test@example.com",
        "-c",
        "commit.gpgsign=false",
    )
    return subprocess.run(
        ["git", "-C", str(root), *identity, *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def plumb(root: Path, *args: str, data: bytes = b"") -> str:
    identity = (
        "-c",
        "user.name=tester",
        "-c",
        "user.email=test@example.com",
        "-c",
        "commit.gpgsign=false",
    )
    return (
        subprocess.run(
            ["git", "-C", str(root), *identity, *args],
            input=data,
            check=True,
            capture_output=True,
        )
        .stdout.decode()
        .strip()
    )


def commit_raw_files(root: Path, files: dict[bytes, bytes]) -> str:
    records = b""
    for name, data in files.items():
        oid = plumb(root, "hash-object", "-w", "--stdin", data=data)
        records += f"100644 blob {oid}\t".encode() + name + b"\0"
    tree = plumb(root, "mktree", "-z", data=records)
    return plumb(root, "commit-tree", "-m", "fixture", tree)


# --- パッケージ情報・カタログ整合性 ---


def test_package_metadata_and_version_cli(capsys: pytest.CaptureFixture[str]) -> None:
    pyproject = tomllib.loads((REPOSITORY / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    assert DEFAULT_LANG == "ja"
    assert LANGS == ("en", "ja")
    assert __version__ == project["version"]
    assert TOOL_NAME == project["name"]
    assert project["dependencies"] == []
    assert REPOSITORY_URI == "https://github.com/Y-Kanekoo/agent-change-verifier"

    with pytest.raises(SystemExit) as exited:
        main(["--version"])
    assert exited.value.code == 0
    assert capsys.readouterr().out == f"acv {__version__}\n"

    result = subprocess.run(
        [sys.executable, "-m", "agent_change_verifier", "--version"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    assert result.stdout == f"acv {__version__}\n"


def test_package_main_module_in_process(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["acv", "--version"])
    with pytest.raises(SystemExit) as exited:
        runpy.run_module("agent_change_verifier", run_name="__main__")
    assert exited.value.code == 0
    assert capsys.readouterr().out == f"acv {__version__}\n"


def test_catalog_english_is_pure_ascii_and_placeholders_match() -> None:
    texts: list[tuple[str, Text]] = []
    for rule_id, rule in CATALOG.items():
        texts.append((f"CATALOG[{rule_id}].message", rule.message))
        texts.append((f"CATALOG[{rule_id}].detail", rule.detail))
    for notice_id, notice in NOTIFICATIONS.items():
        texts.append((f"NOTIFICATIONS[{notice_id}].summary", notice.summary))
        texts.append((f"NOTIFICATIONS[{notice_id}].detail", notice.detail))
    for key, text in UI.items():
        texts.append((f"UI[{key}]", text))
    for key, text in ERRORS.items():
        texts.append((f"ERRORS[{key}]", text))

    for label, text in texts:
        assert text.en and text.ja, label
        assert text.en.isascii(), f"{label} is not ASCII: {text.en!r}"
        assert not JAPANESE.search(text.en), f"{label} has Japanese in en: {text.en!r}"
        assert placeholders(text.en) == placeholders(text.ja), f"{label} placeholders differ"


# --- validate_lang と VerificationError の互換 ---


@pytest.mark.parametrize("bad", ["fr", "EN", "JA", "", "en-US", None, 123])
def test_validate_lang_rejects_unsupported_even_on_empty_inputs(tmp_path: Path, bad: Any) -> None:
    comparison = Comparison(tmp_path, {}, [])
    with pytest.raises(ValueError, match="unsupported language"):
        validate_lang(bad)
    with pytest.raises(ValueError, match="unsupported language"):
        inspect([], lang=bad)
    with pytest.raises(ValueError, match="unsupported language"):
        evaluate([], comparison, False, lang=bad)
    with pytest.raises(ValueError, match="unsupported language"):
        to_sarif(comparison, [], [], lang=bad)
    with pytest.raises(ValueError, match="unsupported language"):
        VerificationError("文字列").localized(bad)
    condition = Criterion("c", "d", "command", "error", command=(sys.executable, "-c", ""))
    with pytest.raises(ValueError, match="unsupported language"):
        run_command(condition, comparison, lang=bad)


def test_verification_error_plain_string_compatibility() -> None:
    plain = VerificationError("独自メッセージ {literal}")
    assert str(plain) == "独自メッセージ {literal}"
    assert plain.args == ("独自メッセージ {literal}",)
    assert plain.localized("ja") == "独自メッセージ {literal}"
    assert plain.localized("en") == "独自メッセージ {literal}"

    localized = VerificationError(ERRORS["uncertain_base"])
    assert str(localized) == ERRORS["uncertain_base"].ja
    assert localized.localized("ja") == ERRORS["uncertain_base"].ja
    assert localized.localized("en") == ERRORS["uncertain_base"].en
    assert not JAPANESE.search(localized.localized("en"))


# --- 全ルール・全条件・全エラーの日英出力 ---


RULE_CASES: dict[str, list[Change]] = {
    "TEST_FILE_DELETED": [Change("tests/test_del.py", BASE_TEST, "", True)],
    "TEST_COUNT_DECREASED": [Change("tests/test_cnt.py", BASE_TEST, FEWER_TEST, False)],
    "ASSERTION_DECREASED": [
        Change(
            "tests/test_assert.py",
            "def test_a():\n    assert 1 == 1\n    assert 2 == 2\n",
            "def test_a():\n    assert 1 == 1\n",
            False,
        )
    ],
    "TEST_DISABLED": [
        Change("tests/test_skip.py", "", f"{SKIP_LINE}\ndef test_x():\n    pass\n", False)
    ],
    "EMPTY_ASSERTION": [
        Change("tests/test_empty.py", "", f"def test_x():\n    {EMPTY_LINE}\n", False)
    ],
    "COVERAGE_LOWERED": [Change("coverage.toml", "fail_under = 90\n", "fail_under = 80\n", False)],
    "SUPPRESSION_ADDED": [Change("src/app.py", "x = 1\n", f"{NOQA_LINE}\n", False)],
    "SNAPSHOT_UPDATED": [Change("tests/ui.snap", "a\n", "b\n", False)],
}


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("rule_id", RULE_CASES)
def test_every_rule_in_inspect_and_sarif(tmp_path: Path, rule_id: str, lang: Lang) -> None:
    changes = RULE_CASES[rule_id]
    findings = inspect(changes, lang=lang)
    matched = [f for f in findings if f.rule_id == rule_id]
    assert matched
    files = {c.path: c.after.encode("utf-8") for c in changes if not c.deleted}
    sarif = to_sarif(Comparison(tmp_path, files, changes), findings, [], lang=lang)
    combined = "\n".join([*(f"{f.message}\n{f.evidence}" for f in findings), *strings(sarif)])
    assert bool(JAPANESE.search(combined)) == (lang == "ja")


@pytest.mark.parametrize("fmt", ["text", "json", "sarif"])
@pytest.mark.parametrize("lang", LANGS)
def test_full_cli_rules_criteria_renames_and_hint_have_no_leaked_japanese_in_en(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    lang: Lang,
    fmt: str,
) -> None:
    write(repo, "src/app.py", "value = 1\n")
    write(repo, "tests/test_del.py", BASE_TEST)
    write(repo, "tests/test_move.py", BASE_TEST)
    write(repo, "tests/test_out.py", BASE_TEST)
    write(repo, "coverage.toml", "fail_under = 90\n")
    write(repo, "state.snap", "before\n")
    write(repo, "README.md", "hello\n")
    write(repo, "LICENSE", "MIT\n")
    commit(repo)
    git_run(repo, "branch", "-M", "main")
    git_run(repo, "switch", "-qc", "topic")

    (repo / "tests/test_del.py").unlink()
    (repo / "tests/unit").mkdir()
    (repo / "tests/test_move.py").rename(repo / "tests/unit/test_move.py")
    (repo / "docs").mkdir()
    (repo / "tests/test_out.py").rename(repo / "docs/moved.py")
    write(
        repo,
        "tests/test_new.py",
        f"import pytest\n{SKIP_LINE}\ndef test_new():\n    {EMPTY_LINE}  # " + "noqa\n",
    )
    write(repo, "coverage.toml", "fail_under = 20\n")
    write(repo, "state.snap", "after\n")
    write(repo, "LICENSE", "Apache\n")
    commit(repo)

    # main 側にもコミットを進め、base_diverged 案内を発生させる。
    git_run(repo, "switch", "-q", "main")
    write(repo, "extra.txt", "base\n")
    commit(repo)
    git_run(repo, "switch", "-q", "topic")

    criteria = tmp_path / "criteria.toml"
    criteria.write_text(
        f"""
[[criteria]]
id = "exists"
description = "README exists"
kind = "file_exists"
path = "README.md"

[[criteria]]
id = "contains"
description = "README matches"
kind = "file_contains"
path = "README.md"
pattern = "missing-pattern"

[[criteria]]
id = "touch"
description = "Touch docs"
kind = "diff_touches"
pattern = "absent/*"

[[criteria]]
id = "keep"
description = "Keep license"
kind = "diff_not_touches"
pattern = "LICENSE"

[[criteria]]
id = "tests"
description = "Tests added"
kind = "test_added_for"
path = "LICENSE"

[[criteria]]
id = "cmd_not_run"
description = "Command criterion"
kind = "command"
command = [{json.dumps(sys.executable)}, "-c", "pass"]
""",
        encoding="utf-8",
    )

    code = main(
        [
            "check",
            "--base",
            "main",
            "--head",
            "HEAD",
            "--criteria",
            str(criteria),
            "--format",
            fmt,
            "--lang",
            lang,
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    out_text = visible_text(captured.out, fmt)
    if fmt == "text":
        assert captured.err
    else:
        assert captured.err == ""
    combined = out_text + "\n" + captured.err
    assert bool(JAPANESE.search(combined)) == (lang == "ja")
    if fmt == "json":
        payload = json.loads(captured.out)
        assert {f["rule_id"] for f in payload["findings"]} == set(RULE_CASES)
        assert all("paths" not in row for row in payload["criteria"])


@pytest.mark.parametrize("lang", LANGS)
def test_command_criterion_outcomes_are_localized(tmp_path: Path, lang: Lang) -> None:
    comparison = Comparison(tmp_path, {"a.py": b"x\n"}, [])
    cases = [
        Criterion("ok", "ok", "command", "error", command=(sys.executable, "-c", "print('hi')")),
        Criterion(
            "fail",
            "fail",
            "command",
            "error",
            command=(sys.executable, "-c", "raise SystemExit(3)"),
        ),
        Criterion(
            "timeout",
            "timeout",
            "command",
            "error",
            command=(sys.executable, "-c", "import time; time.sleep(5)"),
            timeout=0.03,
        ),
        Criterion("missing", "missing", "command", "error", command=("/nonexistent-acv-cmd",)),
    ]
    results = evaluate(cases, comparison, True, lang=lang)
    assert [r.status for r in results] == ["passed", "failed", "failed", "failed"]
    combined = "\n".join(r.evidence for r in results)
    assert bool(JAPANESE.search(combined)) == (lang == "ja")
    if lang == "en":
        assert "exit code 0" in results[0].evidence
        assert "exit code 3" in results[1].evidence
        assert "timed out after 0.03 seconds" in results[2].evidence
        assert "could not be started" in results[3].evidence


@pytest.mark.parametrize("lang", LANGS)
def test_all_errors_and_help_are_localized(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    lang: Lang,
) -> None:
    write(repo, "app.py", "x = 1\n")
    commit(repo)

    # 1. ERRORS カタログの全項目（PR-1 UNCERTAIN_BASE、PR-1B RESERVED_NAME/BAD_WORKTREE/BAD_OBJECT 含む）
    sample_values: dict[str, object] = {
        "ref": "missing",
        "path": "D:x",
        "oid": "0" * 40,
        "reason": "details",
        "key": "id",
        "id": "dup",
        "kind": "unknown",
    }
    for key, template in ERRORS.items():
        fields = {name for name, _ in placeholders(template.en)}
        values = {name: sample_values[name] for name in fields}
        err = VerificationError(template, **values)
        msg = err.localized(lang)
        assert bool(JAPANESE.search(msg)) == (lang == "ja"), (key, lang, msg)

    # 2. --help と check --help
    for help_args in (["--lang", lang, "--help"], ["check", "--help", "--lang", lang]):
        with pytest.raises(SystemExit) as exited:
            main(help_args)
        assert exited.value.code == 0
        out = capsys.readouterr().out
        assert bool(JAPANESE.search(out)) == (lang == "ja")

    # 3. 引数エラー（トップレベルと subparser の両方）
    for bad_args in (["--lang", lang], ["--lang", lang, "check"], ["check", "--lang", lang]):
        with pytest.raises(SystemExit) as exited:
            main(bad_args)
        assert exited.value.code == 2
        err_text = capsys.readouterr().err
        assert bool(JAPANESE.search(err_text)) == (lang == "ja")

    # 4. 参照解決エラー（text / json / sarif）
    for fmt in ("text", "json", "sarif"):
        assert main(["check", "--base", "nosuch", "--format", fmt, "--lang", lang]) == 2
        cap = capsys.readouterr()
        if fmt == "json":
            assert cap.err == ""
            text = json.loads(cap.out)["error"]
        else:
            assert cap.out == ""
            text = cap.err
        assert bool(JAPANESE.search(text)) == (lang == "ja")

    # 5. 条件ファイルエラー（全種別）
    for content in (
        "broken = [",
        "",
        "criteria = [1]",
        '[[criteria]]\nid = "a"',
        '[[criteria]]\nid = "a"\ndescription = "d"\nkind = "unknown"',
        '[[criteria]]\nid = "a"\ndescription = "d"\nkind = "file_exists"\npath = "../x"',
        '[[criteria]]\nid = "a"\ndescription = "d"\nkind = "file_contains"\npath = "a"\npattern = "["',
        '[[criteria]]\nid = "a"\ndescription = "d"\nkind = "command"\ncommand = "python"',
        '[[criteria]]\nid = "a"\ndescription = "d"\nkind = "command"\ncommand = ["python"]\ntimeout = -1',
        '[[criteria]]\nid = "a"\ndescription = "d"\nkind = "file_exists"\npath = "a"\nseverity = "info"',
        '[[criteria]]\nid = "a"\ndescription = "d"\nkind = "file_exists"\npath = "a"\n' * 2,
    ):
        criteria = tmp_path / "bad.toml"
        criteria.write_text(content, encoding="utf-8")
        with pytest.raises(VerificationError) as raised:
            load(criteria)
        msg = raised.value.localized(lang)
        assert bool(JAPANESE.search(msg)) == (lang == "ja")

    # 6. SARIF 出力先エラー
    assert main(["check", "--base", "HEAD", "--sarif-file", "", "--lang", lang]) == 2
    assert bool(JAPANESE.search(capsys.readouterr().err)) == (lang == "ja")

    # 7. OSError と想定外例外
    def raise_os(*args: object, **kwargs: object) -> None:
        raise PermissionError("denied")

    def raise_boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("boom")

    with monkeypatch.context() as patch:
        patch.setattr("agent_change_verifier.cli.compare", raise_os)
        assert main(["check", "--base", "HEAD", "--lang", lang]) == 2
        assert bool(JAPANESE.search(capsys.readouterr().err)) == (lang == "ja")

    caplog.clear()
    with monkeypatch.context() as patch:
        patch.setattr("agent_change_verifier.cli.compare", raise_boom)
        assert main(["check", "--base", "HEAD", "--lang", lang]) == 2
        assert bool(JAPANESE.search(caplog.text)) == (lang == "ja")


# --- --lang の優先順位と --base=--lang ---


def test_lang_precedence_and_base_equals_lang(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repo, "app.py", "x = 1\n")
    commit(repo)

    cases: list[tuple[list[str], str]] = [
        (["check", "--base", "HEAD"], "判定: 合格"),
        (["--lang", "en", "check", "--base", "HEAD"], "Result: PASSED"),
        (["check", "--lang", "en", "--base", "HEAD"], "Result: PASSED"),
        (["--lang", "ja", "check", "--lang", "en", "--base", "HEAD"], "Result: PASSED"),
        (["--lang", "en", "check", "--lang", "ja", "--base", "HEAD"], "判定: 合格"),
        (["--lang=en", "check", "--base", "HEAD"], "Result: PASSED"),
        (["check", "--base", "HEAD", "--lang=en"], "Result: PASSED"),
    ]
    for argv, expected in cases:
        assert main(argv) == 0
        assert expected in capsys.readouterr().out

    # --base=--lang が --lang 指定と誤認されないこと（存在しない場合と実在する場合の両方）
    assert main(["check", "--base=--lang"]) == 2
    err_ja = capsys.readouterr().err
    assert "参照 --lang を解決できません" in err_ja

    assert main(["check", "--base=--lang", "--lang", "en"]) == 2
    err_en = capsys.readouterr().err
    assert "Cannot resolve the ref --lang." in err_en
    assert not JAPANESE.search(err_en)

    git_run(repo, "update-ref", "refs/heads/--lang", "HEAD")
    assert main(["check", "--base=--lang"]) == 0
    assert "判定: 合格" in capsys.readouterr().out
    assert main(["--lang", "en", "check", "--base=--lang"]) == 0
    assert "Result: PASSED" in capsys.readouterr().out

    # 不正な --lang は終了コード 2
    with pytest.raises(SystemExit) as exited:
        main(["check", "--base", "HEAD", "--lang", "fr"])
    assert exited.value.code == 2
    capsys.readouterr()


# --- 日本語ゴールデン出力との1バイト一致 ---


GOLDEN_CRITERIA_GOOD = """[[criteria]]
id = "exists"
description = "README が存在する"
kind = "file_exists"
path = "README.md"

[[criteria]]
id = "contains"
description = "完了と記載されている"
kind = "file_contains"
path = "README.md"
pattern = "完了"

[[criteria]]
id = "touch"
description = "実装を変更する"
kind = "diff_touches"
pattern = "src/*"

[[criteria]]
id = "keep"
description = "ライセンスを維持する"
kind = "diff_not_touches"
pattern = "LICENSE"

[[criteria]]
id = "tests"
description = "テストを追加する"
kind = "test_added_for"
path = "src/*"

[[criteria]]
id = "cmd"
description = "コマンド条件"
kind = "command"
command = ["python", "-c", "pass"]
"""

GOLDEN_CRITERIA_BAD = """[[criteria]]
id = "exists"
description = "案内が存在する"
kind = "file_exists"
path = "MISSING.md"

[[criteria]]
id = "contains"
description = "完了と記載されている"
kind = "file_contains"
path = "README.md"
pattern = "完了"

[[criteria]]
id = "touch"
description = "文書を変更する"
kind = "diff_touches"
pattern = "docs/*"

[[criteria]]
id = "keep"
description = "ライセンスを維持する"
kind = "diff_not_touches"
pattern = "LICENSE"

[[criteria]]
id = "tests"
description = "テストを追加する"
kind = "test_added_for"
path = "src/*"

[[criteria]]
id = "cmd"
description = "コマンド条件"
kind = "command"
command = ["python", "-c", "pass"]
"""


@pytest.mark.parametrize("kind", ["good", "bad"])
@pytest.mark.parametrize("fmt", ["text", "json"])
def test_japanese_golden_output_is_byte_identical(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    kind: str,
    fmt: str,
) -> None:
    write(repo, "src/app.py", "value = 1\n")
    write(repo, "tests/test_old.py", "def test_old():\n    assert 1 == 1\n")
    write(repo, "tests/test_move.py", BASE_TEST)
    write(repo, "coverage.toml", "fail_under = 90\n")
    write(repo, "state.snap", "before\n")
    write(repo, "README.md", "準備中\n")
    write(repo, "LICENSE", "MIT\n")
    base = commit(repo)
    criteria = tmp_path / "criteria.toml"
    if kind == "good":
        write(repo, "src/app.py", "value = 2\n")
        write(repo, "tests/test_added.py", "def test_added():\n    assert 2 == 2\n")
        write(repo, "README.md", "完了\n")
        criteria.write_text(GOLDEN_CRITERIA_GOOD, encoding="utf-8")
    else:
        (repo / "tests/test_old.py").unlink()
        (repo / "tests/unit").mkdir()
        (repo / "tests/test_move.py").rename(repo / "tests/unit/test_move.py")
        write(
            repo,
            "tests/test_new.py",
            "import pytest\n"
            + "@pytest.mark."
            + "skip(reason='保留')\n"
            + "def test_new():\n"
            + "    assert "
            + "True  # "
            + "noqa\n",
        )
        write(repo, "coverage.toml", "fail_under = 20\n")
        write(repo, "state.snap", "after\n")
        write(repo, "LICENSE", "Apache\n")
        criteria.write_text(GOLDEN_CRITERIA_BAD, encoding="utf-8")

    code = main(["check", "--base", base, "--criteria", str(criteria), "--format", fmt])
    captured = capsys.readouterr()
    assert code == (0 if kind == "good" else 1)
    assert captured.err == ""
    actual = captured.out
    if fmt == "json":
        payload = json.loads(actual)
        payload.pop("comparison", None)
        actual = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    golden = (REPOSITORY / f"tests/golden/{kind}-repo.{fmt}").read_bytes()
    assert actual.encode("utf-8") == golden


# --- 出力境界（非 UTF-8、PYTHONUNBUFFERED、サロゲート、制御文字、GitHub Actions） ---


@pytest.mark.parametrize("fmt", ["text", "json", "sarif"])
@pytest.mark.parametrize("encoding", ["utf-8", "cp1252", "cp932", "ascii"])
@pytest.mark.parametrize("unbuffered", ["0", "1"])
def test_non_utf8_stdout_and_lone_surrogates_never_crash(
    repo: Path, tmp_path: Path, fmt: str, encoding: str, unbuffered: str
) -> None:
    test_bytes = BASE_TEST.encode("utf-8")
    base = commit_raw_files(repo, {b"test_\xff.py": test_bytes, b"k": b""})
    head = commit_raw_files(repo, {b"bad_\xff.py": test_bytes, b"k": b""})
    criteria = tmp_path / "c.toml"
    criteria.write_text(
        '[[criteria]]\nid = "a"\ndescription = "日本語の説明"\n'
        'kind = "diff_not_touches"\npattern = "bad*"\n',
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "PYTHONIOENCODING": encoding,
        "PYTHONUTF8": "0",
        "PYTHONUNBUFFERED": unbuffered,
    }
    env.pop("GITHUB_ACTIONS", None)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "agent_change_verifier",
            "check",
            "--base",
            base,
            "--head",
            head,
            "--format",
            fmt,
            "--criteria",
            str(criteria),
        ],
        cwd=repo,
        check=False,
        capture_output=True,
        env=env,
    )
    assert result.returncode == 1, result.stderr
    decoded = result.stdout.decode(encoding)
    assert "\\udc" not in decoded.lower()
    if fmt != "text":
        if encoding != "utf-8":
            assert decoded.isascii()
        data = json.loads(decoded)
        assert not [text for text in strings(data) if lone_surrogates(text)]
        json.dumps(data, ensure_ascii=False).encode("utf-8")


def test_cp1252_help_and_error_json_are_valid(repo: Path) -> None:
    write(repo, "a.py", "x = 1\n")
    commit(repo)
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0", "PYTHONUNBUFFERED": "1"}
    help_run = subprocess.run(
        [sys.executable, "-m", "agent_change_verifier", "--help"],
        cwd=repo,
        check=False,
        capture_output=True,
        env=env,
    )
    assert help_run.returncode == 0
    err_run = subprocess.run(
        [
            sys.executable,
            "-m",
            "agent_change_verifier",
            "check",
            "--base",
            "missing",
            "--format",
            "json",
        ],
        cwd=repo,
        check=False,
        capture_output=True,
        env=env,
    )
    assert err_run.returncode == 2
    out = err_run.stdout.decode("cp1252")
    assert out.isascii()
    assert json.loads(out)["passed"] is False


def test_output_helpers_edge_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    assert one_line("a\nb\r\x1b[1m\x7f\x85\u202e\udcff\ud800\tz") == (
        "a\\nb\\r\\x1b[1m\\x7f\\x85\\u202e\\xff\\ud800\tz"
    )
    assert clean_value({"k\udcff": ("v\ud800", 1)}) == {"k\\xff": ["v\\ud800", 1]}

    class FakeStream:
        def __init__(self, encoding: str | None) -> None:
            self.encoding = encoding
            self.written: list[str] = []

        def write(self, text: str) -> int:
            self.written.append(text)
            return len(text)

    assert is_utf8_stream(cast(Any, FakeStream(None))) is True
    assert is_utf8_stream(cast(Any, FakeStream("utf-8"))) is True
    assert is_utf8_stream(cast(Any, FakeStream("UTF8"))) is True
    assert is_utf8_stream(cast(Any, FakeStream(""))) is False
    assert is_utf8_stream(cast(Any, FakeStream("unknown-codec-xyz"))) is False
    assert is_utf8_stream(cast(Any, FakeStream("cp1252"))) is False
    assert is_utf8_stream(cast(Any, FakeStream("cp932"))) is False

    for encoding in ("", "unknown-codec-xyz", "ascii", "cp1252"):
        fake = FakeStream(encoding)
        write_output("判定→OK", cast(Any, fake))
        assert "".join(fake.written).isascii()

    utf8_stream = FakeStream("utf-8")
    write_output("判定→OK", cast(Any, utf8_stream))
    assert "".join(utf8_stream.written) == "判定→OK"

    # TextIOWrapper の reconfigure 復元と非 TextIOWrapper（StringIO）での安全動作
    buf = io.BytesIO()
    wrapper = io.TextIOWrapper(buf, encoding="ascii", errors="strict")
    monkeypatch.setattr(sys, "stdout", wrapper)
    with escape_unencodable_output():
        assert wrapper.errors == "backslashreplace"
        sys.stdout.write("判定")
    assert wrapper.errors == "strict"
    assert buf.getvalue() == b"\\u5224\\u5b9a"

    plain = io.StringIO()
    monkeypatch.setattr(sys, "stdout", plain)
    with escape_unencodable_output():
        sys.stdout.write("OK")
    assert plain.getvalue() == "OK"


def test_github_actions_log_command_neutralization(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base = commit_raw_files(repo, {b"a.py": b"x = 1\n"})
    head = commit_raw_files(
        repo,
        {
            b"a.py": b"x = 1  # " + b"noqa ##[error]fake\n",
            b"b\n::error::x.py": b"y = 1  # " + b"noqa\n",
        },
    )
    # Windows の NTFS は改行や「:」を含むファイル名を一時ディレクトリへ書き出せないため、
    # --run-commands の検証だけディスクに展開可能なコミットを使い、特殊ファイル名は全出力形式で検証する。
    head_for_cmd = (
        commit_raw_files(repo, {b"a.py": b"x = 1  # " + b"noqa ##[error]fake\n"})
        if sys.platform == "win32"
        else head
    )
    criteria = tmp_path / "c.toml"
    criteria.write_text(
        "[[criteria]]\n"
        'id = "i\\n::error::i"\n'
        'description = "##[error]desc"\n'
        'kind = "command"\n'
        f'command = [{json.dumps(sys.executable)}, "-c", '
        "\"print(1); print('  ::error::cmd'); print('###[error]c')\"]\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    args = [
        "check",
        "--base",
        base,
        "--head",
        head_for_cmd,
        "--run-commands",
        "--criteria",
        str(criteria),
    ]
    assert main(args) == 0
    captured = capsys.readouterr()
    for text in (captured.out, captured.err):
        assert "##[" not in text
        assert not [line for line in text.splitlines() if line.lstrip().startswith("::")]

    assert main(["check", "--base", base, "--head", head]) == 0
    text_out = capsys.readouterr()
    for text in (text_out.out, text_out.err):
        assert "##[" not in text
        assert not [line for line in text.splitlines() if line.lstrip().startswith("::")]

    for fmt in ("json", "sarif"):
        assert main(["check", "--base", base, "--head", head, "--format", fmt]) == 0
        raw = capsys.readouterr().out
        assert "##[" not in raw
        parsed = json.loads(raw)
        assert any("##[error]fake" in s for s in strings(parsed))

    assert main(["check", "--base", "x\n::error::##[error]"]) == 2
    err = capsys.readouterr().err
    assert "##[" not in err and err.count("\n") == 1
    assert not [line for line in err.splitlines() if line.lstrip().startswith("::")]

    # 英語の引数エラーも改行・制御文字・Actions コマンドが無害化されること（P2-6: one_line）
    with pytest.raises(SystemExit) as exited:
        main(["--lang", "en", "check", "--base", "HEAD", "--bad=##[error]x\n::error::pwn\x1b[31m"])
    assert exited.value.code == 2
    arg_err = capsys.readouterr().err
    assert "##[" not in arg_err
    assert arg_err.count("\n") == 1
    assert "\x1b" not in arg_err
    assert "\\n" in arg_err and "\\x1b" in arg_err
    assert not [line for line in arg_err.splitlines() if line.lstrip().startswith("::")]

    # GITHUB_ACTIONS 未設定時は加工しない（ただし英語の引数エラーの one_line 無害化は維持する）
    monkeypatch.delenv("GITHUB_ACTIONS")
    with pytest.raises(SystemExit) as exited:
        main(["--lang", "en", "check", "--base", "HEAD", "--bad=a\nb\x1b[1m"])
    assert exited.value.code == 2
    plain_arg_err = capsys.readouterr().err
    assert plain_arg_err.count("\n") == 1
    assert "\x1b" not in plain_arg_err
    assert "\\n" in plain_arg_err and "\\x1b" in plain_arg_err
    assert log_text("##[error]raw") == "##[error]raw"
    assert "##[" in dump({"v": "##[error]raw"})
    assert main(["check", "--base", base, "--head", head]) == 0
    assert "##[error]fake" in capsys.readouterr().out


def test_closed_stdout_stderr_and_broken_pipe_preserve_exit_code(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P2-4: 標準出力が閉じていても（>&- / closed / BrokenPipeError）終了コード 0/1 を維持する。"""
    write(repo, "tests/test_a.py", BASE_TEST)
    base = commit(repo)
    git_run(repo, "branch", "-M", "main")
    git_run(repo, "switch", "-qc", "topic")
    write(repo, "README.md", "ok\n")
    good_head = commit(repo)
    (repo / "tests/test_a.py").unlink()
    bad_head = commit(repo)
    git_run(repo, "switch", "-q", "main")
    write(repo, "base_only.txt", "diverged\n")
    commit(repo)
    git_run(repo, "switch", "-q", "topic")

    # 1. 実プロセスで fd 1 を閉じた実行（>&-）: 合格は 0、不合格は 1（2 にならない）
    bash = shutil.which("bash") or "bash"
    if sys.platform == "win32":
        for candidate in (
            Path(r"C:\Program Files\Git\usr\bin\bash.exe"),
            Path(r"C:\Program Files\Git\bin\bash.exe"),
        ):
            if candidate.is_file():
                bash = str(candidate)
                break
    py = json.dumps(sys.executable)
    ok_proc = subprocess.run(
        [
            bash,
            "-c",
            f"{py} -m agent_change_verifier check --base {base} --head {good_head} >&-",
        ],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr

    fail_proc = subprocess.run(
        [
            bash,
            "-c",
            f"{py} -m agent_change_verifier check --base {base} --head {bad_head} >&-",
        ],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )
    assert fail_proc.returncode == 1, fail_proc.stderr

    # 2. fd 2 を閉じた実行（2>&-）: stderr 向けの案内が stdout へ漏れ出ない
    no_err_proc = subprocess.run(
        [
            bash,
            "-c",
            f"{py} -m agent_change_verifier check --base main --head {good_head} --lang en 2>&-",
        ],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )
    assert no_err_proc.returncode == 0
    assert "Result: PASSED" in no_err_proc.stdout
    assert "The base has commits" not in no_err_proc.stdout

    # 3. sys.stdout is None / closed stream / BrokenPipeError のインプロセス検証
    class BrokenPipeStream:
        encoding = "utf-8"

        def write(self, text: str) -> int:
            raise BrokenPipeError("pipe closed")

    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", None)
        assert main(["check", "--base", base, "--head", good_head]) == 0
        write_output("ignored")

    buf = io.StringIO()
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", buf)
        write_output("dropped", None)
    assert buf.getvalue() == ""

    closed_sio = io.StringIO()
    closed_sio.close()
    write_output("ignored", closed_sio)

    closed_wrapper = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    closed_wrapper.close()
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", closed_wrapper)
        with escape_unencodable_output():
            write_output("ignored")

    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", cast(Any, BrokenPipeStream()))
        assert main(["check", "--base", base, "--head", good_head]) == 0
