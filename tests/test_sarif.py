"""SARIF 2.1.0 出力・スキーマ契約・TOML 行番号・--sarif-file を検証する。"""

import hashlib
import json
import os
import re
import socket
import stat
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from conftest import commit, write

from agent_change_verifier import REPOSITORY_URI, TOOL_NAME, __version__
from agent_change_verifier.catalog import CATALOG, LANGS, NOTIFICATIONS, Lang
from agent_change_verifier.cli import main, write_atomic
from agent_change_verifier.models import CriterionResult, Finding
from agent_change_verifier.repository import Change, Comparison, VerificationError
from agent_change_verifier.sarif import (
    SCHEMA_URI,
    fingerprint,
    first_change,
    id_lines,
    region,
    to_sarif,
    uri,
)

REPOSITORY = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPOSITORY / "tests/data/sarif-schema-2.1.0.json"
# OASIS SARIF 2.1.0 errata01 公式スキーマの SHA256
# 出典: https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/schemas/sarif-schema-2.1.0.json
SCHEMA_SHA256 = "c3b4bb2d6093897483348925aaa73af03b3e3f4bd4ca38cef26dcb4212a2682e"
SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft4Validator(SCHEMA)
JAPANESE = re.compile(r"[\u3000-\u30ff\u3400-\u9fff\uff00-\uffef]")


def validate_sarif(document: dict[str, Any], lang: Lang) -> dict[str, Any]:
    """OASIS 公式スキーマと必須契約の両方を確かめる。"""
    VALIDATOR.validate(document)
    assert document["$schema"] == SCHEMA_URI
    assert document["version"] == "2.1.0"
    (run,) = document["runs"]
    driver = run["tool"]["driver"]
    assert driver["name"] == TOOL_NAME
    assert driver["version"] == __version__
    assert driver["informationUri"] == REPOSITORY_URI
    assert driver["language"] == run["language"] == lang
    assert [rule["id"] for rule in driver["rules"]] == list(CATALOG)
    assert [notice["id"] for notice in driver["notifications"]] == list(NOTIFICATIONS)
    assert "%SRCROOT%" in run["originalUriBaseIds"]
    assert run["automationDetails"]["id"] == f"{TOOL_NAME}/"
    assert run["columnKind"] == "utf16CodeUnits"
    (invocation,) = run["invocations"]
    assert invocation["executionSuccessful"] is True
    return run


def test_schema_file_hash_matches_oasis_errata01() -> None:
    digest = hashlib.sha256(SCHEMA_PATH.read_bytes()).hexdigest()
    assert digest == SCHEMA_SHA256


# --- id_lines() の境界と Stage 1-D Gotcha #4 ---


def test_id_lines_handles_comments_multiline_crlf_and_escaped_id() -> None:
    text = (
        '# id = "a"\n'
        "[[criteria]]\n"
        'description = """\n'
        'id = "a"\n'
        "[[criteria]]\n"
        '"""\n'
        'kind = "x"\n'
        "\"id\" = 'a' # inline comment\n"
        "[[criteria]]\r\n"
        'id = "b"\r\n'
        "[[criteria]]\n"
        '"i\\u0064" = "c"\n'
    )
    ids = [row["id"] for row in tomllib.loads(text)["criteria"]]
    assert ids == ["a", "b", "c"]
    assert id_lines(text, ids) == {"a": 8, "b": 10}


def test_id_lines_ignores_extra_table_after_escaped_id() -> None:
    """エスケープされた "i\\u0064" の後に [extra] テーブルの id があっても誤認しない。"""
    text = (
        "[[criteria]]\n"
        '"i\\u0064" = "c"\n'
        'description = "d"\n'
        'kind = "command"\n'
        'command = ["false"]\n'
        "\n"
        "[extra]\n"
        'id = "c"\n'
    )
    ids = [row["id"] for row in tomllib.loads(text)["criteria"]]
    assert ids == ["c"]
    assert id_lines(text, ids) == {}


def test_id_lines_ignores_subtables_and_duplicate_later_tables() -> None:
    text = (
        "[[criteria]]\n"
        'id = "a"\n'
        'description = "d"\n'
        'kind = "file_exists"\n'
        'path = "README.md"\n'
        "\n"
        "[criteria.meta]\n"
        'id = "a"\n'
        "\n"
        "[other]\n"
        'id = "a"\n'
    )
    assert id_lines(text, ["a"]) == {"a": 2}
    # 期待する id 数が不足していても例外にしない。
    assert id_lines(text, []) == {}


# --- ライブラリ直接呼び出し（Stage 1-D Gotcha #4）と行・列・URI ---


def test_to_sarif_direct_caller_missing_change_falls_back_to_line_1(tmp_path: Path) -> None:
    """changes に含まれないファイルの変更前ルールでも KeyError にせず 1 行目へフォールバックする。"""
    comparison = Comparison(tmp_path, {"tests/test_a.py": b"def test_x():\n    pass\n"}, [])
    finding = Finding(
        "TEST_COUNT_DECREASED",
        "error",
        "tests/test_a.py",
        5,
        "The number of test cases decreased.",
        "2 -> 1 (line number before the change)",
    )
    doc = to_sarif(comparison, [finding], [], lang="en")
    run = validate_sarif(doc, "en")
    (result,) = run["results"]
    location = result["locations"][0]["physicalLocation"]
    assert location["artifactLocation"]["uri"] == "tests/test_a.py"
    assert location["region"]["startLine"] == 1
    assert result["properties"] == {"baseLine": 5}
    assert "partialFingerprints" not in result


def test_to_sarif_direct_caller_unpaired_high_surrogate_is_safe(tmp_path: Path) -> None:
    """直接呼び出しで \\ud800 を含む名前や根拠を渡しても UnicodeEncodeError にしない。"""
    bad_name = "bad_\ud800.py"
    comparison = Comparison(tmp_path, {}, [])
    finding = Finding("TEST_FILE_DELETED", "error", bad_name, 1, "msg", "ev\ud800")
    doc = to_sarif(comparison, [finding], [], lang="en")
    validate_sarif(doc, "en")
    assert uri(bad_name) == "bad_%5Cud800.py"
    assert "primaryLocationLineHash" in fingerprint(bad_name, "ev\ud800")


def test_first_change_and_utf16_region(tmp_path: Path) -> None:
    assert first_change(Change("t", "a\nb\nc\nd\n", "a\nb\nd\n", False)) == 3
    assert first_change(Change("t", "a\nb\n", "a\n", False)) == 1
    assert first_change(Change("t", "a\nb\n", "", False)) == 1
    assert first_change(Change("t", "a\n", "a\nb\n", False)) == 2
    assert first_change(Change("t", "a\n", "a\n", False)) == 1

    # 絵文字は UTF-16 で 2 コード単位（サロゲートペア）になる。
    line = "x = '😀'"
    comparison = Comparison(tmp_path, {"a.py": (line + "\n").encode("utf-8")}, [])
    reg = region(comparison, "a.py", 1)
    assert reg == {"startLine": 1, "startColumn": 1, "endLine": 1, "endColumn": 9}
    # 存在しないファイルや範囲外の行は 1 行目・空行として安全に返す。
    assert region(comparison, "absent.py", 99) == {
        "startLine": 1,
        "startColumn": 1,
        "endLine": 1,
        "endColumn": 1,
    }


def test_before_line_rules_and_deleted_snapshot_in_sarif(tmp_path: Path) -> None:
    deleted_snap = Change("ui.snap", "before\n", "", True)
    shrunk = Change(
        "tests/test_app.py",
        "def test_1():\n    assert 1 == 1\n\ndef test_2():\n    assert 2 == 2\n",
        "def test_1():\n    assert 1 == 1\n",
        False,
    )
    deleted_test = Change("tests/test_gone.py", "def test_g():\n    assert 1 == 1\n", "", True)
    comparison = Comparison(
        tmp_path,
        {"tests/test_app.py": shrunk.after.encode("utf-8")},
        [deleted_snap, shrunk, deleted_test],
    )
    findings = [
        Finding("SNAPSHOT_UPDATED", "warning", "ui.snap", 1, "snap", "manual"),
        Finding("TEST_COUNT_DECREASED", "error", "tests/test_app.py", 1, "cnt", "2 -> 1"),
        Finding("TEST_FILE_DELETED", "error", "tests/test_gone.py", 1, "del", "entire"),
    ]
    doc = to_sarif(comparison, findings, [], lang="en")
    run = validate_sarif(doc, "en")
    by_rule = {row["ruleId"]: row for row in run["results"]}
    # 削除された .snap も 1 行目＋partialFingerprints になる。
    assert (
        by_rule["SNAPSHOT_UPDATED"]["locations"][0]["physicalLocation"]["region"]["startLine"] == 1
    )
    assert "partialFingerprints" in by_rule["SNAPSHOT_UPDATED"]
    # 残っているファイルの減少は変更箇所を指し、baseLine を properties に残す。
    assert (
        by_rule["TEST_COUNT_DECREASED"]["locations"][0]["physicalLocation"]["region"]["startLine"]
        == 2
    )
    assert by_rule["TEST_COUNT_DECREASED"]["properties"] == {"baseLine": 1}
    assert "partialFingerprints" not in by_rule["TEST_COUNT_DECREASED"]
    # 削除されたテストファイルは 1 行目＋partialFingerprints＋baseLine。
    assert by_rule["TEST_FILE_DELETED"]["properties"] == {"baseLine": 1}
    assert "partialFingerprints" in by_rule["TEST_FILE_DELETED"]


# --- 受け入れ条件 6 種の出し先（リポジトリ内・外、合格・不合格・未実行） ---


@pytest.mark.parametrize("lang", LANGS)
def test_outside_repo_criteria_routing_matches_spec_table(tmp_path: Path, lang: Lang) -> None:
    comparison = Comparison(
        tmp_path,
        {"README.md": b"hello\n", "src/app.py": b"x = 1\n"},
        [Change("src/app.py", "", "x = 1\n", False)],
    )
    results = [
        CriterionResult("ok", "passed", "file_exists", "passed", "ev", "error", ("README.md",)),
        CriterionResult(
            "f_exists", "missing", "file_exists", "failed", "ev", "error", ("no such.md",)
        ),
        CriterionResult(
            "f_contains_1", "c1", "file_contains", "failed", "ev", "error", ("README.md",)
        ),
        CriterionResult(
            "f_contains_2", "c2", "file_contains", "failed", "ev", "warning", ("README.md",)
        ),
        CriterionResult(
            "f_not_touch", "nt", "diff_not_touches", "failed", "ev", "error", ("src/app.py",)
        ),
        CriterionResult(
            "f_test_for", "tf", "test_added_for", "failed", "ev", "error", ("src/app.py",)
        ),
        CriterionResult("f_touch", "dt", "diff_touches", "failed", "ev", "warning", ()),
        CriterionResult("f_cmd", "cmd", "command", "failed", "ev", "error", ()),
        CriterionResult("n_cmd", "notrun", "command", "not_run", "ev", "error", ()),
    ]
    doc = to_sarif(comparison, [], results, criteria=None, lines=None, lang=lang)
    run = validate_sarif(doc, lang)
    if lang == "en":
        assert not JAPANESE.search(json.dumps(doc, ensure_ascii=False))

    # results: 5 件（f_exists, f_contains_1, f_contains_2, f_not_touch, f_test_for）
    sarif_results = run["results"]
    assert len(sarif_results) == 5
    uris = [
        row["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] for row in sarif_results
    ]
    assert uris == ["no%20such.md", "README.md", "README.md", "src/app.py", "src/app.py"]
    assert sarif_results[2]["level"] == "warning"
    # 同じ README.md の 1 行目を指す 2 条件で fingerprint が衝突しないこと。
    fp1 = sarif_results[1]["partialFingerprints"]["primaryLocationLineHash"]
    fp2 = sarif_results[2]["partialFingerprints"]["primaryLocationLineHash"]
    assert fp1 != fp2

    # notifications: 3 件（f_touch, f_cmd, n_cmd）
    notices = run["invocations"][0]["toolExecutionNotifications"]
    assert [(n["descriptor"]["id"], n["level"]) for n in notices] == [
        ("CRITERION_FAILED", "warning"),
        ("CRITERION_FAILED", "error"),
        ("CRITERION_NOT_RUN", "note"),
    ]


def test_inside_repo_criteria_uses_id_line_and_handles_missing_id_line(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repo, "app.py", "x = 1\n")
    criteria_text = (
        '# id = "first"\n'
        "[[criteria]]\n"
        'description = """\n'
        'id = "first"\n'
        '"""\n'
        'kind = "file_exists"\n'
        'path = "absent.md"\n'
        'id = "first"\n'
        "\n"
        "[[criteria]]\n"
        '"i\\u0064" = "escaped"\n'
        'description = "escaped id"\n'
        'kind = "diff_touches"\n'
        'pattern = "docs/*"\n'
        "\n"
        "[extra]\n"
        'id = "escaped"\n'
    )
    write(repo, "criteria.toml", criteria_text)
    base = commit(repo)
    write(repo, "app.py", "x = 2\n")

    code = main(
        [
            "check",
            "--base",
            base,
            "--criteria",
            "criteria.toml",
            "--format",
            "sarif",
            "--lang",
            "en",
        ]
    )
    assert code == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    doc = json.loads(captured.out)
    run = validate_sarif(doc, "en")
    assert len(run["results"]) == 2
    first, second = run["results"]
    # 1 件目: id = "first" は 8 行目、criteria.toml は比較先にあるので fingerprint 不要。
    assert first["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "criteria.toml"
    assert first["locations"][0]["physicalLocation"]["region"]["startLine"] == 8
    assert "partialFingerprints" not in first
    # 2 件目: エスケープ id + [extra].id は 1 行目へフォールバックし、fingerprint を付ける。
    assert second["locations"][0]["physicalLocation"]["region"]["startLine"] == 1
    assert "partialFingerprints" in second


# --- --sarif-file の順序・1 回実行・原子的置換・エラー時無変更 ---


def test_sarif_file_validated_before_running_commands_and_runs_once(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repo, "a.py", "x = 1\n")
    base = commit(repo)
    counter = tmp_path / "count.txt"
    criteria = tmp_path / "criteria.toml"
    script = (
        f"from pathlib import Path; p = Path({str(counter)!r}); "
        "n = int(p.read_text()) if p.exists() else 0; p.write_text(str(n + 1))"
    )
    criteria.write_text(
        f'[[criteria]]\nid = "cnt"\ndescription = "count"\nkind = "command"\n'
        f'command = [{json.dumps(sys.executable)}, "-c", {json.dumps(script)}]\n',
        encoding="utf-8",
    )

    for bad in ("", ".", "dir/", str(tmp_path), str(tmp_path / "no-such-dir/out.sarif")):
        assert (
            main(
                [
                    "check",
                    "--base",
                    base,
                    "--head",
                    base,
                    "--criteria",
                    str(criteria),
                    "--run-commands",
                    "--sarif-file",
                    bad,
                ]
            )
            == 2
        )
        capsys.readouterr()
    assert not counter.exists()

    target = tmp_path / "result.sarif"
    assert (
        main(
            [
                "check",
                "--base",
                base,
                "--head",
                base,
                "--criteria",
                str(criteria),
                "--run-commands",
                "--sarif-file",
                str(target),
                "--lang",
                "en",
            ]
        )
        == 0
    )
    assert "Result: PASSED" in capsys.readouterr().out
    assert counter.read_text(encoding="utf-8") == "1"
    validate_sarif(json.loads(target.read_text(encoding="utf-8")), "en")


def test_sarif_replace_failure_leaves_existing_file_and_no_temp(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write(repo, "a.py", "x = 1\n")
    base = commit(repo)
    out_dir = tmp_path / "sarif"
    out_dir.mkdir()
    existing = out_dir / "existing.sarif"
    existing.write_text("previous", encoding="utf-8")

    def fail_replace(*args: object) -> None:
        raise PermissionError("cannot replace")

    monkeypatch.setattr(os, "replace", fail_replace)
    code = main(["check", "--base", base, "--head", base, "--sarif-file", str(existing)])
    assert code == 2
    assert capsys.readouterr().out == ""
    assert [(p.name, p.read_text(encoding="utf-8")) for p in out_dir.iterdir()] == [
        ("existing.sarif", "previous")
    ]


def test_execution_error_does_not_emit_or_touch_sarif(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repo, "a.py", "x = 1\n")
    commit(repo)
    existing = tmp_path / "keep.sarif"
    existing.write_text("untouched", encoding="utf-8")
    code = main(
        [
            "check",
            "--base",
            "no-such-ref",
            "--format",
            "sarif",
            "--sarif-file",
            str(existing),
        ]
    )
    assert code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err
    assert existing.read_text(encoding="utf-8") == "untouched"


def test_sarif_non_utf8_filename_percent_encodes_raw_bytes(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    identity = (
        "-c",
        "user.name=tester",
        "-c",
        "user.email=test@example.com",
        "-c",
        "commit.gpgsign=false",
    )

    def plumb(*args: str, data: bytes = b"") -> str:
        import subprocess

        return (
            subprocess.run(
                ["git", "-C", str(repo), *identity, *args],
                input=data,
                check=True,
                capture_output=True,
            )
            .stdout.decode()
            .strip()
        )

    test_bytes = b"def test_a():\n    assert 1 == 1\n"
    oid_test = plumb("hash-object", "-w", "--stdin", data=test_bytes)
    oid_empty = plumb("hash-object", "-w", "--stdin", data=b"")
    tree_base = plumb(
        "mktree",
        "-z",
        data=f"100644 blob {oid_test}\t".encode()
        + b"test_\xff.py\0"
        + f"100644 blob {oid_empty}\t".encode()
        + b"keep\0",
    )
    base = plumb("commit-tree", "-m", "base", tree_base)
    tree_head = plumb(
        "mktree",
        "-z",
        data=f"100644 blob {oid_empty}\t".encode() + b"keep\0",
    )
    head = plumb("commit-tree", "-m", "head", tree_head)
    assert main(["check", "--base", base, "--head", head, "--format", "sarif", "--lang", "en"]) == 1
    doc = json.loads(capsys.readouterr().out)
    run = validate_sarif(doc, "en")
    uris = {
        row["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] for row in run["results"]
    }
    assert uris == {"test_%FF.py"}


def test_sarif_file_rejects_non_regular_files_and_preserves_them(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """P2-2: --sarif-file に FIFO・ソケット・デバイス・非通常リンクを渡しても置き換えず終了コード 2。"""
    write(repo, "a.py", "x = 1\n")
    base = commit(repo)
    counter = tmp_path / "count.txt"
    criteria = tmp_path / "criteria.toml"
    script = (
        f"from pathlib import Path; p = Path({str(counter)!r}); "
        "n = int(p.read_text()) if p.exists() else 0; p.write_text(str(n + 1))"
    )
    criteria.write_text(
        f'[[criteria]]\nid = "cnt"\ndescription = "count"\nkind = "command"\n'
        f'command = [{json.dumps(sys.executable)}, "-c", {json.dumps(script)}]\n',
        encoding="utf-8",
    )

    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "out.fifo"
        os.mkfifo(fifo)
        fifo_link = tmp_path / "link.fifo"
        fifo_link.symlink_to(fifo)

        sock_path = tmp_path / "out.sock"
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind("../out.sock")
            non_regular: list[Path] = [fifo, fifo_link, sock_path]
            if Path("/dev/null").exists():
                non_regular.append(Path("/dev/null"))
            for target in non_regular:
                assert (
                    main(
                        [
                            "check",
                            "--base",
                            base,
                            "--head",
                            base,
                            "--criteria",
                            str(criteria),
                            "--run-commands",
                            "--sarif-file",
                            str(target),
                            "--lang",
                            "en",
                        ]
                    )
                    == 2
                ), target
                capsys.readouterr()
            assert not counter.exists()
            assert stat.S_ISFIFO(fifo.lstat().st_mode)
            assert fifo_link.is_symlink()
            assert stat.S_ISSOCK(sock_path.lstat().st_mode)
        finally:
            sock.close()

        # write_atomic を直接 FIFO に呼んだ場合も、一時ファイルを残さず拒否して FIFO を保つ。
        with pytest.raises(VerificationError):
            write_atomic(fifo, "{}\n")
        assert stat.S_ISFIFO(fifo.lstat().st_mode)
        assert not list(tmp_path.glob(".acv-*.tmp"))

        # コマンド実行中に --sarif-file の位置へ FIFO が作られた場合も置き換えない。
        race_target = tmp_path / "race.sarif"
        race_criteria = tmp_path / "race.toml"
        race_script = f"import os; os.mkfifo({str(race_target)!r})"
        race_criteria.write_text(
            f'[[criteria]]\nid = "mk"\ndescription = "mkfifo"\nkind = "command"\n'
            f'command = [{json.dumps(sys.executable)}, "-c", {json.dumps(race_script)}]\n',
            encoding="utf-8",
        )
        assert (
            main(
                [
                    "check",
                    "--base",
                    base,
                    "--head",
                    base,
                    "--criteria",
                    str(race_criteria),
                    "--run-commands",
                    "--sarif-file",
                    str(race_target),
                    "--lang",
                    "en",
                ]
            )
            == 2
        )
        capsys.readouterr()
        assert stat.S_ISFIFO(race_target.lstat().st_mode)
        assert not list(tmp_path.glob(".acv-*.tmp"))
    else:
        # Windows には mkfifo がないため、ディレクトリ・ディレクトリへのリンク・NUL デバイスで検証する。
        out_dir = tmp_path / "out.dir"
        out_dir.mkdir()
        dir_link = tmp_path / "link.dir"
        dir_link.symlink_to(out_dir, target_is_directory=True)
        for target in (out_dir, dir_link, Path("NUL")):
            assert (
                main(
                    [
                        "check",
                        "--base",
                        base,
                        "--head",
                        base,
                        "--criteria",
                        str(criteria),
                        "--run-commands",
                        "--sarif-file",
                        str(target),
                        "--lang",
                        "en",
                    ]
                )
                == 2
            ), target
            capsys.readouterr()
        assert not counter.exists()
        assert out_dir.is_dir()
        assert dir_link.is_symlink()
        with pytest.raises(VerificationError):
            write_atomic(out_dir, "{}\n")
        assert not list(tmp_path.glob(".acv-*.tmp"))

    # 通常ファイルへのシンボリックリンクは従来どおりリンクだけを置換し、参照先は保つ。
    real_target = tmp_path / "real.sarif"
    real_target.write_text("original", encoding="utf-8")
    reg_link = tmp_path / "reg_link.sarif"
    reg_link.symlink_to(real_target)
    assert (
        main(
            [
                "check",
                "--base",
                base,
                "--head",
                base,
                "--sarif-file",
                str(reg_link),
                "--lang",
                "en",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert not reg_link.is_symlink() and reg_link.is_file()
    assert real_target.read_text(encoding="utf-8") == "original"
    validate_sarif(json.loads(reg_link.read_text(encoding="utf-8")), "en")


def test_sarif_file_unwritable_parent_fails_before_running_commands(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """P2-3: 書き込み不可の親ディレクトリはコマンド実行前に終了コード 2 で拒否する。"""
    write(repo, "a.py", "x = 1\n")
    base = commit(repo)
    counter = tmp_path / "count.txt"
    criteria = tmp_path / "criteria.toml"
    script = f"from pathlib import Path; Path({str(counter)!r}).write_text('ran')"
    criteria.write_text(
        f'[[criteria]]\nid = "cnt"\ndescription = "count"\nkind = "command"\n'
        f'command = [{json.dumps(sys.executable)}, "-c", {json.dumps(script)}]\n',
        encoding="utf-8",
    )

    readonly = tmp_path / "readonly"
    readonly.mkdir()
    icacls = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "icacls.exe")
    if sys.platform == "win32":
        subprocess.run(
            [icacls, str(readonly), "/deny", "*S-1-1-0:(W)"], check=True, capture_output=True
        )
    else:
        readonly.chmod(0o555)
    try:
        code = main(
            [
                "check",
                "--base",
                base,
                "--head",
                base,
                "--criteria",
                str(criteria),
                "--run-commands",
                "--sarif-file",
                str(readonly / "out.sarif"),
                "--lang",
                "en",
            ]
        )
        assert code == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "File operation failed" in captured.err
        assert not counter.exists()
        assert list(readonly.iterdir()) == []
    finally:
        if sys.platform == "win32":
            subprocess.run(
                [icacls, str(readonly), "/remove:d", "*S-1-1-0"], check=False, capture_output=True
            )
        else:
            readonly.chmod(0o755)


def test_sarif_file_keeps_actions_command_markers_unescaped_when_in_actions(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """P2-6: GITHUB_ACTIONS=true でも --sarif-file は actions_safe=False で ##[ を加工しない。"""
    write(repo, "a.py", "x = 1\n")
    base = commit(repo)
    write(repo, "a.py", "x = 1  # " + "noqa ##[error]fake\n")
    head = commit(repo)
    target = tmp_path / "out.sarif"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    code = main(
        [
            "check",
            "--base",
            base,
            "--head",
            head,
            "--format",
            "sarif",
            "--sarif-file",
            str(target),
            "--lang",
            "en",
        ]
    )
    assert code == 0
    stdout = capsys.readouterr().out
    assert "##[" not in stdout
    assert "#\\u0023[" in stdout

    raw_file = target.read_text(encoding="utf-8")
    assert "##[error]fake" in raw_file
    assert "#\\u0023[" not in raw_file
    validate_sarif(json.loads(raw_file), "en")
