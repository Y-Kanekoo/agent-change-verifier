"""比較元の決め方（参照の解決と共通の祖先）を検証する。

文言の言語は後で変わりうるため、日本語の文は直接比べず、
終了コード・JSON の値・repository の定数・言語によらない語（参照名や fetch-depth: 0）で確かめる。
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import commit, write

from agent_change_verifier.cli import main
from agent_change_verifier.repository import (
    BAD_GIT,
    MANY_BASES,
    NO_BASE,
    UNCERTAIN_BASE,
    Comparison,
    VerificationError,
    compare,
    has_diverged,
    is_shallow,
    merge_base,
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
    [
        ("missing", "missing"),
        ("機能/なし", "機能/なし"),
        ("a\nb", "a\\nb"),
        # UTF-8 でないバイトは元の値で示す。元のバイトに戻せないサロゲートと NUL は Git に渡せない。
        ("\udc80\udcff", "\\x80\\xff"),
        ("\ud800", "\\ud800"),
        ("a\x00b", "a\\x00b"),
        # 否定の指定は rev-parse では成功するが、コミットではない。
        ("^HEAD", "^HEAD"),
    ],
)
def test_unresolved_ref_is_named_safely(stale: Path, capsys, ref: str, shown: str) -> None:
    """解決できない参照は、どんな文字を含んでも名前を示して終了コード 2 にする。"""
    for args in (["--base", ref], ["--base", "main", "--head", ref]):
        code, payload = check_json(capsys, "check", *args)
        assert code == 2
        assert payload["passed"] is False
        assert f" {shown} " in payload["error"]


def test_option_like_values_are_not_passed_as_options(stale: Path) -> None:
    for base, head in (("--stat", "HEAD"), ("HEAD", "--stat"), ("--stat", None)):
        with pytest.raises(VerificationError):
            renames(stale, base, head)
    # 「-」で始まる名前の参照は update-ref で実際に作れる。
    run(stale, "update-ref", "refs/tags/-d", "main")
    expected = snapshot(stale, "main")
    assert set(expected) == {"LICENSE", "README.md", "tests/test_1.py", "tests/test_2.py"}
    assert snapshot(stale, "-d") == expected


def test_refs_git_cannot_receive_are_an_error(stale: Path) -> None:
    """NUL などで Git を起動できない場合も、想定外の例外にしない。"""
    for ref in ("a\x00b", "\ud800"):
        for call in (
            lambda ref=ref: snapshot(stale, ref),
            lambda ref=ref: merge_base(stale, ref, "HEAD"),
            lambda ref=ref: renames(stale, ref, "HEAD"),
        ):
            with pytest.raises(VerificationError) as error:
                call()
            assert error.value.args[0] == BAD_GIT


def test_file_named_like_object_is_not_a_path(stale: Path, capsys) -> None:
    """「SHA:パス」と同じ名前のファイルがあっても、コミットの内容を読み取る。"""
    base, head = run(stale, "merge-base", "main", "HEAD"), run(stale, "rev-parse", "HEAD")
    # Windows の NTFS はファイル名に「:」を置けないため、ディスクへの作成は POSIX のみで行う。
    if sys.platform != "win32":
        for commit_id in (base, head):
            write(stale, f"{commit_id}:tests/test_1.py", "")
    code, payload = check_json(capsys, *CHECK, "--merge-base")
    assert code == 0
    assert payload["changed_files"] == ["README.md"]


def test_stale_base_is_reported_without_option(stale: Path, capsys) -> None:
    """既定の直接比較の動作を固定する。"""
    code, payload = check_json(capsys, *CHECK)
    assert code == 1
    assert {f["file"] for f in payload["findings"]} == {"tests/test_2.py"}


def test_stale_base_passes_with_merge_base(stale: Path, capsys) -> None:
    code, payload = check_json(capsys, *CHECK, "--merge-base")
    assert code == 0
    assert payload["changed_files"] == ["README.md"]
    assert payload["comparison"] == {
        "base": run(stale, "merge-base", "main", "HEAD"),
        "head": run(stale, "rev-parse", "HEAD"),
        "merge_base": True,
        "base_diverged": False,
    }


def test_criteria_ignore_base_only_changes(stale: Path, tmp_path: Path, capsys) -> None:
    path = tmp_path / "criteria.toml"
    path.write_text(
        '[[criteria]]\nid = "license"\ndescription = "ライセンスを維持"\n'
        'kind = "diff_not_touches"\npattern = "LICENSE"\n',
        encoding="utf-8",
    )
    args = [*CHECK, "--criteria", str(path)]
    assert check_json(capsys, *args)[1]["criteria"][0]["status"] == "failed"
    code, payload = check_json(capsys, *args, "--merge-base")
    assert code == 0
    assert payload["criteria"][0]["status"] == "passed"


def test_deletion_in_branch_is_still_reported(stale: Path, capsys) -> None:
    (stale / "tests/test_1.py").unlink()
    commit(stale)
    code, payload = check_json(capsys, *CHECK, "--merge-base")
    assert code == 1
    assert {f["file"] for f in payload["findings"]} == {"tests/test_1.py"}


def test_ours_merge_dropping_tests_is_reported(stale: Path, capsys) -> None:
    """main を取り込んだことにして、main のテストを捨てても見逃さない。"""
    run(stale, "merge", "-q", "-s", "ours", "-m", "取り込み", "main")
    code, payload = check_json(capsys, *CHECK, "--merge-base")
    assert code == 1
    assert {f["file"] for f in payload["findings"]} == {"tests/test_2.py"}


def test_worktree_with_merge_base(stale: Path, capsys) -> None:
    args = ["check", "--base", "main", "--merge-base"]
    code, payload = check_json(capsys, *args)
    assert code == 0
    assert payload["changed_files"] == ["README.md"]
    assert payload["comparison"]["base"] == run(stale, "merge-base", "main", "HEAD")
    assert payload["comparison"]["head"] is None
    (stale / "tests/test_1.py").unlink()
    code, payload = check_json(capsys, *args)
    assert code == 1
    assert {f["file"] for f in payload["findings"]} == {"tests/test_1.py"}


def test_detached_head_in_linked_worktree(
    stale: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    linked = tmp_path / "linked"
    run(stale, "worktree", "add", "-q", "--detach", str(linked), "topic")
    monkeypatch.chdir(linked)
    for args in (CHECK, ["check", "--base", "main"]):
        code, payload = check_json(capsys, *args, "--merge-base")
        assert code == 0
        assert payload["changed_files"] == ["README.md"]


def test_unrelated_histories_are_an_error(stale: Path, capsys) -> None:
    run(stale, "switch", "-q", "--orphan", "alone")
    write(stale, "app.py", "x = 1\n")
    commit(stale)
    with pytest.raises(VerificationError) as error:
        compare(stale, "main", "HEAD", use_merge_base=True)
    assert error.value.args[0] == NO_BASE
    assert main([*CHECK, "--merge-base"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err
    code, payload = check_json(capsys, *CHECK, "--merge-base")
    assert code == 2
    assert payload["passed"] is False
    assert payload["error"]


def test_shallow_clone_explains_fetch_depth(
    stale: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    clone = tmp_path / "clone"
    run(tmp_path, "clone", "-q", "--depth=1", "--no-single-branch", stale.as_uri(), str(clone))
    monkeypatch.chdir(clone)
    # 共通の祖先が見つからない場合と、履歴にない SHA を指定した場合。
    for base in ("origin/main", run(stale, "merge-base", "main", "topic")):
        code, payload = check_json(capsys, "check", "--base", base, "--merge-base")
        assert code == 2
        assert FETCH_DEPTH in payload["error"]


@pytest.mark.parametrize("named", [None, "origin/main", "origin/topic"])
def test_shallow_clone_with_enough_history_is_compared(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, named: str | None
) -> None:
    """浅いクローンでも、共通の祖先までの履歴がそろっていれば比較する。

    比較する参照やその SHA と同じ名前のファイルがあっても、パスと解釈しない。
    """
    write(repo, "app.py", "x = 1\n")
    commit(repo)
    write(repo, "app.py", "x = 2\n")
    shared = commit(repo)
    run(repo, "branch", "-M", "main")
    run(repo, "switch", "-qc", "topic")
    run(repo, "commit", "-q", "--allow-empty", "-m", "topic の変更")
    run(repo, "switch", "-q", "main")
    write(repo, "tests/test_1.py", TEST.format(1))
    commit(repo)
    clone = tmp_path / "clone"
    run(tmp_path, "clone", "-q", "--depth=2", "--no-single-branch", repo.as_uri(), str(clone))
    assert is_shallow(clone) is True
    if named is not None:
        write(clone, named, "")
        write(clone, run(clone, "rev-parse", named), "")
        assert merge_base(clone, "origin/main", "origin/topic") == shared
    monkeypatch.chdir(clone)
    args = ["check", "--base", "origin/main", "--head", "origin/topic", "--merge-base"]
    code, payload = check_json(capsys, *args)
    assert code == 0
    assert payload["comparison"]["base"] == shared


@pytest.mark.parametrize("deletes_test", [False, True])
def test_shallow_pull_request_merge_is_compared(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, deletes_test: bool
) -> None:
    """GitHub Actions の pull_request と同じく、PR のマージコミットだけを浅く取得した場合。

    base が head の祖先なら、履歴が切れていても共通の祖先は base に決まる。
    """
    write(repo, "tests/test_1.py", TEST.format(1))
    commit(repo)
    run(repo, "branch", "-M", "main")
    run(repo, "switch", "-qc", "topic")
    write(repo, "app.py", "x = 1\n")
    if deletes_test:
        (repo / "tests/test_1.py").unlink()
    commit(repo)
    for number in range(3):
        run(repo, "commit", "-q", "--allow-empty", "-m", f"topic の変更 {number}")
    run(repo, "switch", "-q", "main")
    write(repo, "tests/test_2.py", TEST.format(2))
    base = commit(repo)
    run(repo, "switch", "-q", "--detach", "main")
    run(repo, "merge", "-q", "--no-ff", "-m", "PR のマージ", "topic")
    run(repo, "update-ref", "refs/pull/1/merge", "HEAD")
    clone = tmp_path / "clone"
    run(tmp_path, "init", "-q", str(clone))
    run(clone, "fetch", "-q", "--depth=2", repo.as_uri(), "refs/pull/1/merge")
    run(clone, "switch", "-q", "--detach", "FETCH_HEAD")
    # PR 側の履歴は途中で切れている。
    assert run(clone, "rev-parse", "HEAD^2") in (clone / ".git/shallow").read_text()
    monkeypatch.chdir(clone)
    code, payload = check_json(capsys, "check", "--base", base, "--head", "HEAD", "--merge-base")
    assert code == int(deletes_test)
    assert payload["comparison"]["base"] == base
    assert payload["changed_files"] == ["app.py", *["tests/test_1.py"] * deletes_test]


def test_shallow_head_behind_base_is_compared(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """head が base の祖先なら、base 側の履歴が切れていても共通の祖先は head に決まる。"""
    write(repo, "app.py", "x = 1\n")
    commit(repo)
    run(repo, "branch", "-M", "main")
    run(repo, "switch", "-qc", "older")
    for number in range(3):
        run(repo, "commit", "-q", "--allow-empty", "-m", f"older の変更 {number}")
    run(repo, "switch", "-q", "main")
    write(repo, "app.py", "x = 2\n")
    head = commit(repo)
    run(repo, "branch", "topic")
    run(repo, "merge", "-q", "--no-ff", "-m", "古い PR を取り込む", "older")
    write(repo, "tests/test_1.py", TEST.format(1))
    run(repo, "add", ".")
    run(repo, "commit", "-q", "--amend", "--no-edit")
    run(repo, "branch", "-q", "-D", "older")
    clone = tmp_path / "clone"
    run(tmp_path, "clone", "-q", "--depth=2", "--no-single-branch", repo.as_uri(), str(clone))
    # base 側の履歴は途中で切れている。
    cut = (clone / ".git/shallow").read_text()
    assert run(clone, "rev-parse", "origin/main^2") in cut
    monkeypatch.chdir(clone)
    args = ["check", "--base", "origin/main", "--head", "origin/topic", "--merge-base"]
    code, payload = check_json(capsys, *args)
    assert code == 0
    assert payload["comparison"]["base"] == head
    assert payload["changed_files"] == []


def test_shallow_clone_hiding_newer_base_is_an_error(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """切れた履歴に新しい共通の祖先が隠れていても、古い祖先と比べて見逃さない。"""
    write(repo, "tests/test_1.py", TEST.format(1))
    older = commit(repo)
    write(repo, "tests/test_2.py", TEST.format(2))
    commit(repo)
    run(repo, "branch", "-M", "main")
    run(repo, "switch", "-qc", "topic")
    (repo / "tests/test_2.py").unlink()
    commit(repo)
    for number in range(3):
        run(repo, "commit", "-q", "--allow-empty", "-m", f"topic の変更 {number}")
    # older から分かれたブランチを取り込み、topic から older への近道を作る。
    run(repo, "switch", "-qc", "side", older)
    run(repo, "commit", "-q", "--allow-empty", "-m", "side の変更")
    run(repo, "switch", "-q", "topic")
    run(repo, "merge", "-q", "-s", "ours", "-m", "side を取り込む", "side")
    run(repo, "branch", "-q", "-D", "side")
    args = ["check", "--base", "main", "--head", "topic", "--merge-base"]
    assert check_json(capsys, *args)[0] == 1
    clone = tmp_path / "clone"
    run(tmp_path, "clone", "-q", "--depth=3", "--no-single-branch", repo.as_uri(), str(clone))
    assert run(clone, "merge-base", "--all", "origin/main", "origin/topic") == older
    # 履歴が base 側と head 側のどちらで切れていても同じ。
    for base, head in (("origin/main", "origin/topic"), ("origin/topic", "origin/main")):
        with pytest.raises(VerificationError) as error:
            merge_base(clone, base, head)
        assert error.value.args[0] == UNCERTAIN_BASE
    monkeypatch.chdir(clone)
    args[2], args[4] = "origin/main", "origin/topic"
    code, payload = check_json(capsys, *args)
    assert code == 2
    assert FETCH_DEPTH in payload["error"]


def test_multiple_merge_bases_are_an_error(stale: Path) -> None:
    topic, latest = run(stale, "rev-parse", "topic"), run(stale, "rev-parse", "main")
    run(stale, "merge", "-q", "-m", "main を取り込む", latest)
    run(stale, "switch", "-q", "main")
    run(stale, "merge", "-q", "-m", "topic を取り込む", topic)
    run(stale, "switch", "-q", "topic")
    with pytest.raises(VerificationError) as error:
        compare(stale, "main", "HEAD", use_merge_base=True)
    assert error.value.args[0] == MANY_BASES
    assert main([*CHECK, "--merge-base"]) == 2


def test_hint_goes_to_stderr_only(stale: Path, capsys) -> None:
    assert main(CHECK) == 1
    captured = capsys.readouterr()
    assert len(captured.err.splitlines()) == 1
    assert "--merge-base" in captured.err
    assert "--merge-base" not in captured.out
    # 機械向けの形式では、標準エラーに出さず JSON の値で示す。
    comparison = check_json(capsys, *CHECK)[1]["comparison"]
    assert comparison == {
        "base": run(stale, "rev-parse", "main"),
        "head": run(stale, "rev-parse", "HEAD"),
        "merge_base": False,
        "base_diverged": True,
    }
    # 共通の祖先と比べる場合と、base が head の祖先である場合は出さない。
    main([*CHECK, "--merge-base"])
    main(["check", "--base", "HEAD~1", "--head", "HEAD"])
    assert capsys.readouterr().err == ""


def test_compare_never_prints(stale: Path, capfd) -> None:
    assert compare(stale, "main", "HEAD").base_diverged is True
    assert compare(stale, "main", "HEAD", use_merge_base=True).base_diverged is False
    assert capfd.readouterr() == ("", "")


def test_unborn_head_still_compares_directly(stale: Path, capsys) -> None:
    run(stale, "switch", "-q", "--orphan", "fresh")
    write(stale, "tests/test_1.py", TEST.format(1))
    code, payload = check_json(capsys, "check", "--base", "main")
    assert code == 1
    assert {f["file"] for f in payload["findings"]} == {"tests/test_2.py"}
    assert payload["comparison"]["base_diverged"] is False
    code, payload = check_json(capsys, "check", "--base", "main", "--merge-base")
    assert code == 2
    assert "HEAD" in payload["error"]


@pytest.mark.parametrize("value", ["--octopus", "--is-ancestor", "--help", "--base=main", "-n"])
def test_option_like_refs_are_not_options(stale: Path, capsys, value: str) -> None:
    for base, head in ((value, "HEAD"), ("HEAD", value)):
        with pytest.raises(VerificationError) as error:
            merge_base(stale, base, head)
        assert error.value.args[0] == BAD_GIT
        assert has_diverged(stale, base, head) is False
    for args in ([f"--base={value}"], ["--base=main", f"--head={value}"]):
        for mode in ([], ["--merge-base"]):
            code, payload = check_json(capsys, "check", *args, *mode)
            assert code == 2
            assert value in payload["error"]
    # 「=」なしでは値と認めず、引数エラーにする。
    with pytest.raises(SystemExit) as exit_error:
        main(["check", "--base", value])
    assert exit_error.value.code == 2


def test_existing_option_like_ref_is_compared(stale: Path) -> None:
    """「-」で始まる名前の参照が実在する場合は、その参照として比較する。"""
    run(stale, "update-ref", "refs/heads/--octopus", "main")
    expected = run(stale, "merge-base", "main", "topic")
    assert merge_base(stale, "--octopus", "topic") == expected
    assert has_diverged(stale, "--octopus", "topic") is True
    assert compare(stale, "--octopus", None, use_merge_base=True).base == expected


def test_positional_comparison_is_compatible(tmp_path: Path) -> None:
    value = Comparison(tmp_path, {}, [])
    assert (value.base, value.head) == ("", None)
    assert (value.merge_base, value.base_diverged) == (False, False)
