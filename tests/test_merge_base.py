"""比較元の決め方（参照の解決と共通の祖先）を検証する。

文言の言語は後で変わりうるため、日本語の文は直接比べず、
終了コード・JSON の値・repository の定数・言語によらない語（参照名や fetch-depth: 0）で確かめる。
"""

import json
import subprocess
from pathlib import Path

import pytest
from conftest import commit, write

from agent_change_verifier.cli import main
from agent_change_verifier.repository import (
    VerificationError,
    is_shallow,
    renames,
    resolve,
    snapshot,
)

TEST = "def test_{0}():\n    assert {0} == {0}\n"
CHECK = ["check", "--base", "main", "--head", "HEAD"]
FETCH_DEPTH = "fetch-depth: 0"


def run(root: Path, *args: str) -> str:
    identity = (
        "-c",
        "user.name=テスト",
        "-c",
        "user.email=test@example.com",
        "-c",
        "commit.gpgsign=false",
    )
    return subprocess.run(
        ["git", "-C", str(root), *identity, *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def stale(repo: Path) -> Path:
    """main だけにテストが増え、作業ブランチ topic は README だけを変えた状態。"""
    write(repo, "tests/test_1.py", TEST.format(1))
    write(repo, "README.md", "変更前\n")
    commit(repo)
    run(repo, "branch", "-M", "main")
    run(repo, "switch", "-qc", "topic")
    write(repo, "README.md", "変更後\n")
    commit(repo)
    run(repo, "switch", "-q", "main")
    write(repo, "tests/test_2.py", TEST.format(2))
    write(repo, "LICENSE", "MIT\n")
    commit(repo)
    run(repo, "switch", "-q", "topic")
    return repo


def check_json(capsys, *args: str) -> tuple[int, dict]:
    """JSON 形式で検査する。機械向けの形式では標準エラーが常に空であることも確かめる。"""
    code = main([*args, "--format", "json"])
    captured = capsys.readouterr()
    assert captured.err == ""
    return code, json.loads(captured.out)


def test_not_a_repository(tmp_path: Path) -> None:
    assert is_shallow(tmp_path) is False
    with pytest.raises(VerificationError, match="HEAD") as error:
        resolve(tmp_path, "HEAD")
    assert FETCH_DEPTH not in str(error.value)


@pytest.mark.parametrize(
    ("ref", "shown"),
    [("missing", "missing"), ("機能/なし", "機能/なし"), ("\udcff", "\\udcff"), ("a\nb", "a\\nb")],
)
def test_unresolved_ref_is_named_safely(stale: Path, capsys, ref: str, shown: str) -> None:
    """UTF-8 でない参照名でも、エラーの出力に失敗して終了コード 1 にならない。"""
    for args in (["--base", ref], ["--base", "main", "--head", ref]):
        code, payload = check_json(capsys, "check", *args)
        assert code == 2
        assert payload["passed"] is False
        assert f" {shown} " in payload["error"]


def test_option_like_values_are_not_passed_as_options(stale: Path) -> None:
    for base, head in (("--stat", "HEAD"), ("HEAD", "--stat"), ("--stat", None)):
        with pytest.raises(VerificationError):
            renames(stale, base, head)
    # 「-」で始まる名前の参照は update-ref で実際に作れる。空の tree を指す -d を読み取る。
    empty = run(stale, "hash-object", "-w", "-t", "tree", "/dev/null")
    run(stale, "update-ref", "refs/tags/-d", empty)
    assert snapshot(stale, "-d") == {}
