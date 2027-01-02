"""PR-3A の堅牢化（B12・PEP 639 パッケージ・README リンク・CI 設定）を検証する。"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from conftest import commit, write

from agent_change_verifier import REPOSITORY_URI, __version__, cli, criteria, repository
from agent_change_verifier.catalog import DEFAULT_LANG, ERRORS
from agent_change_verifier.repository import (
    VerificationError,
    _resolve_git_executable,
    _safe_resolve,
    compare,
    git,
    read_blobs,
    run_git,
)

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = ROOT / "pyproject.toml"
PACKAGE_DIR = ROOT / "src" / "agent_change_verifier"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def _make_fake_git(directory: Path, marker: Path) -> Path:
    """起動されたら marker を残して終了する偽の git 実行ファイルを作る。"""
    if sys.platform == "win32":
        target = directory / "git.cmd"
        target.write_text(
            f'@echo off\r\necho pwned > "{marker}"\r\nexit /b 99\r\n', encoding="utf-8"
        )
        exe = directory / "git.exe"
        shutil.copyfile(sys.executable, exe)
        return exe
    target = directory / "git"
    target.write_text(
        f'#!/bin/sh\nprintf pwned > "{marker}"\nexit 99\n',
        encoding="utf-8",
    )
    target.chmod(0o755)
    return target


def _make_stub_git(directory: Path) -> Path:
    """PATH 解決の単体試験に使う実行可能なダミー git ファイルを作る。"""
    name = "git.exe" if sys.platform == "win32" else "git"
    target = directory / name
    target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    target.chmod(0o755)
    return target


def _strip_markdown_code(markdown: str) -> str:
    """フェンスコードブロックとインラインコードを除いた Markdown 本文を返す。"""
    lines: list[str] = []
    fence_char = ""
    fence_len = 0
    for line in markdown.splitlines():
        stripped = line.lstrip()
        if not fence_char:
            match = re.match(r"^(`{3,}|~{3,})", stripped)
            if match:
                fence_char = match.group(1)[0]
                fence_len = len(match.group(1))
                continue
            lines.append(re.sub(r"`[^`]*`", "", line))
        else:
            if (
                stripped.startswith(fence_char * fence_len)
                and stripped.strip(fence_char).strip() == ""
            ):
                fence_char = ""
                fence_len = 0
    return "\n".join(lines)


def _extract_markdown_links(markdown: str) -> list[str]:
    """コード領域を除いた Markdown からリンク先をすべて抽出する。"""
    text = _strip_markdown_code(markdown)
    targets: list[str] = []
    for match in re.finditer(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+[^)]*)?\)", text):
        targets.append(match.group(1).strip("<>"))
    for match in re.finditer(r"^\s*\[[^\]]+\]:\s*(\S+)", text, re.MULTILINE):
        targets.append(match.group(1).strip("<>"))
    for match in re.finditer(r"""(?:href|src)=["']([^"']+)["']""", text):
        targets.append(match.group(1))
    return targets


# --- B12: git / taskkill 絶対パス解決 ---


def test_resolve_git_ignores_fake_git_in_repo_cwd_and_relative_path(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """repo・cwd・空要素・相対パス・シンボリックリンク経由の偽 git を一切選択しない。"""
    write(repo, "app.py", "x = 1\n")
    base = commit(repo)
    write(repo, "app.py", "x = 2\n")
    head = commit(repo)

    marker = tmp_path / "pwned.txt"
    _make_fake_git(repo, marker)

    nested_bin = repo / "bin"
    nested_bin.mkdir()
    _make_fake_git(nested_bin, marker)

    other_cwd = tmp_path / "other_cwd"
    other_cwd.mkdir()
    _make_fake_git(other_cwd, marker)

    repo_link = tmp_path / "repo_link"
    repo_link.symlink_to(repo, target_is_directory=True)

    symlink_bin = tmp_path / "symlink_bin"
    symlink_bin.mkdir()
    fake_name = "git.exe" if sys.platform == "win32" else "git"
    (symlink_bin / fake_name).symlink_to(repo / fake_name)

    original_path = os.environ.get("PATH", "")

    for cwd in (repo, other_cwd):
        monkeypatch.chdir(cwd)
        poisoned_entries = [
            "",
            ".",
            "./bin",
            str(repo),
            str(nested_bin),
            str(cwd),
            str(repo_link),
            str(symlink_bin),
            original_path,
        ]
        monkeypatch.setenv("PATH", os.pathsep.join(poisoned_entries))
        resolved = _resolve_git_executable(repo)
        assert resolved is not None
        resolved_path = Path(resolved).resolve()
        assert Path(resolved).is_absolute()
        assert resolved_path.parent != repo.resolve()
        assert resolved_path.parent != nested_bin.resolve()
        assert resolved_path.parent != cwd.resolve()

        comparison = compare(repo, base, head)
        assert [c.path for c in comparison.changes] == ["app.py"]
        assert not marker.exists()


def test_run_git_and_read_blobs_use_resolved_absolute_executable(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_git と read_blobs の両方が、解決済みの絶対パスで git を起動する。"""
    write(repo, "a.py", "value = 1\n")
    commit(repo)
    oid = run_git(repo, "rev-parse", "HEAD:a.py").stdout.decode().strip()

    expected = _resolve_git_executable(repo)
    assert expected is not None
    assert Path(expected).is_absolute()

    run_commands: list[list[str]] = []
    real_run = subprocess.run

    def spy_run(
        cmd: list[str], *args: object, **kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        run_commands.append(list(cmd))
        return real_run(cmd, *args, **kwargs)

    popen_commands: list[list[str]] = []
    real_popen = subprocess.Popen

    def spy_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[bytes]:
        popen_commands.append(list(cmd))
        return real_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(repository.subprocess, "run", spy_run)
    monkeypatch.setattr(repository.subprocess, "Popen", spy_popen)

    res = run_git(repo, "rev-parse", "HEAD")
    assert res.returncode == 0
    assert len(run_commands) == 1
    assert run_commands[0][0] == expected
    assert Path(run_commands[0][0]).is_absolute()

    popen_commands.clear()
    blobs = read_blobs(repo, {oid})
    assert blobs == {oid: b"value = 1\n"}
    assert len(popen_commands) == 1
    assert popen_commands[0][0] == expected
    assert Path(popen_commands[0][0]).is_absolute()


def test_missing_safe_git_never_falls_back_to_bare_git(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """安全な git が見つからない場合、素の 'git' へフォールバックせず明確な診断エラーで失敗する。"""
    marker = tmp_path / "pwned_fallback.txt"
    _make_fake_git(repo, marker)
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", str(repo)]))

    def forbid(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"subprocess should not be called: {args}")

    monkeypatch.setattr(repository.subprocess, "run", forbid)
    monkeypatch.setattr(repository.subprocess, "Popen", forbid)

    assert _resolve_git_executable(repo) is None
    result = run_git(repo, "status")
    assert result.returncode == 128
    assert b"No safe git executable" in result.stderr

    with pytest.raises(VerificationError) as git_err:
        git(repo, "status")
    assert git_err.value.localized("en") == ERRORS["git_not_found"].en
    assert git_err.value.localized("ja") == ERRORS["git_not_found"].ja

    with pytest.raises(VerificationError) as blob_err:
        read_blobs(repo, {"a" * 40})
    assert blob_err.value.localized("en") == ERRORS["git_not_found"].en
    assert blob_err.value.localized("ja") == ERRORS["git_not_found"].ja

    for lang in ("en", "ja"):
        assert cli.main(["check", "--base", "HEAD", "--lang", lang]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert ERRORS["git_not_found"].get(lang) in captured.err

    assert not marker.exists()


def test_resolve_git_env_override_and_safe_resolve_oserror(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """env 引数の PATH、Windows の直接実行ファイル限定（.cmd/.bat 除外）、_safe_resolve の例外を扱う。"""
    assert _resolve_git_executable(repo, env={"PATH": ""}) is None

    cmd_only_bin = tmp_path / "win_cmd_only"
    cmd_only_bin.mkdir()
    for batch_name in ("git.cmd", "git.bat"):
        batch = cmd_only_bin / batch_name
        batch.write_text("@echo off\r\nexit /b 99\r\n", encoding="utf-8")
        batch.chmod(0o755)

    win_bin = tmp_path / "win_git_bin"
    win_bin.mkdir()
    fake_exe = win_bin / "git.exe"
    fake_exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    fake_exe.chmod(0o755)

    ceilings = str(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(repository.sys, "platform", "win32")
        assert _resolve_git_executable(repo, env={"Path": ""}) is None
        assert _resolve_git_executable(repo, env={"OTHER": "1"}) is None
        assert repository._git_candidates() == ("git.exe",)
        # git.cmd / git.bat のみのディレクトリは PATHEXT に含まれていても選ばない（P2-2）。
        assert (
            _resolve_git_executable(
                repo,
                env={
                    "Path": str(cmd_only_bin),
                    "PATHEXT": ".CMD;.BAT",
                    "GIT_CEILING_DIRECTORIES": ceilings,
                },
            )
            is None
        )
        # PATHEXT に .EXE がなくても、.cmd/.bat を飛ばして後続の git.exe を見つける。
        found = _resolve_git_executable(
            repo,
            env={
                "Path": os.pathsep.join([str(cmd_only_bin), f'"{win_bin}"']),
                "PATHEXT": ".CMD;.BAT",
                "GIT_CEILING_DIRECTORIES": ceilings,
            },
        )
        assert found is not None
        assert Path(found).resolve() == fake_exe.resolve()

    def fail_resolve(self: Path, strict: bool = False) -> Path:
        raise OSError("cannot resolve")

    monkeypatch.setattr(Path, "resolve", fail_resolve)
    assert _safe_resolve(repo) is None

    def loop_resolve(self: Path, strict: bool = False) -> Path:
        raise RuntimeError("Symlink loop")

    monkeypatch.setattr(Path, "resolve", loop_resolve)
    assert _safe_resolve(repo) is None


def test_resolve_git_excludes_enclosing_repo_from_subdirectory(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """P1-1: モノレポのサブディレクトリから実行しても、親リポジトリ内の偽 git を起動せず FAILED を返す。"""
    write(repo, "app.py", "x = 1\n")
    write(repo, "tests/test_a.py", "def test_a():\n    assert 1 == 1\n")
    base = commit(repo)

    # PR 側でテストを削除し、node_modules/.bin/git に偽の git を仕込む。
    (repo / "tests/test_a.py").unlink()
    node_bin = repo / "node_modules" / ".bin"
    node_bin.mkdir(parents=True)
    counter = tmp_path / "fake_git_calls.log"
    decoy = tmp_path / "decoy_repo"
    decoy.mkdir()
    monkeypatch.setenv("ACV_TEST_FAKE_GIT_LOG", str(counter))
    monkeypatch.setenv("ACV_TEST_FAKE_GIT_DECOY", str(decoy))

    if sys.platform == "win32":
        (node_bin / "git.cmd").write_text(
            '@echo off\r\necho pwned >> "%ACV_TEST_FAKE_GIT_LOG%"\r\nexit /b 99\r\n',
            encoding="utf-8",
        )
        shutil.copyfile(sys.executable, node_bin / "git.exe")
    else:
        # 別の空リポジトリを返す偽 git を置き、起動されれば FAILED が PASSED に反転するようにする。
        fake_git = node_bin / "git"
        fake_git.write_text(
            "#!/bin/sh\n"
            'printf "called\\n" >> "$ACV_TEST_FAKE_GIT_LOG"\n'
            'for arg in "$@"; do\n'
            '  if [ "$arg" = "--show-toplevel" ]; then\n'
            '    printf "%s\\n" "$ACV_TEST_FAKE_GIT_DECOY"\n'
            "    exit 0\n"
            "  fi\n"
            "done\n"
            "exit 0\n",
            encoding="utf-8",
            newline="\n",
        )
        fake_git.chmod(0o755)
    head = commit(repo)

    sub = repo / "packages" / "a"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    original_path = os.environ.get("PATH", "")
    monkeypatch.setenv("PATH", os.pathsep.join([str(node_bin), original_path]))

    resolved = _resolve_git_executable(sub)
    assert resolved is not None
    assert not Path(resolved).resolve().is_relative_to(repo.resolve())

    code = cli.main(["check", "--base", base, "--head", head, "--lang", "en"])
    captured = capsys.readouterr()
    assert code == 1, (captured.out, captured.err)
    assert "Result: FAILED" in captured.out
    assert "TEST_FILE_DELETED" in captured.out
    assert not counter.exists()

    # .git がファイル（linked worktree / submodule）の場合も、サブディレクトリから親ツリー全体を除外する。
    worktree = tmp_path / "linked_wt"
    wt_sub = worktree / "packages" / "b"
    wt_bin = worktree / ".venv" / "bin"
    wt_sub.mkdir(parents=True)
    wt_bin.mkdir(parents=True)
    (worktree / ".git").write_text(f"gitdir: {repo / '.git'}\n", encoding="utf-8")
    _make_stub_git(wt_bin)

    monkeypatch.chdir(wt_sub)
    assert (
        _resolve_git_executable(
            wt_sub,
            env={"PATH": str(wt_bin), "GIT_CEILING_DIRECTORIES": str(tmp_path)},
        )
        is None
    )

    # GIT_CEILING_DIRECTORIES で探索の上限が止まり、GIT_DIR / GIT_WORK_TREE も除外される。
    outer_repo = tmp_path / "outer_repo"
    outer_repo.mkdir()
    (outer_repo / ".git").mkdir()
    ceiling_dir = outer_repo / "sandbox"
    inner_cwd = ceiling_dir / "work"
    outer_bin = outer_repo / "tools_bin"
    inner_cwd.mkdir(parents=True)
    outer_bin.mkdir()
    outer_git = _make_stub_git(outer_bin)

    monkeypatch.chdir(inner_cwd)
    # ceiling なしなら outer_repo/.git に到達して outer_bin が除外される。
    assert repository._ceiling_directories({"PATH": str(outer_bin)}) == ()
    assert (
        _resolve_git_executable(
            inner_cwd,
            env={"PATH": str(outer_bin)},
        )
        is None
    )
    # ceiling が sandbox なら outer_repo/.git まで遡らないため outer_bin が解決される。
    ceiling_value = os.pathsep.join(["", "relative/ignored", str(ceiling_dir)])
    found_with_ceiling = _resolve_git_executable(
        inner_cwd,
        env={"PATH": str(outer_bin), "GIT_CEILING_DIRECTORIES": ceiling_value},
    )
    assert found_with_ceiling is not None
    assert Path(found_with_ceiling).resolve() == outer_git.resolve()

    # GIT_DIR / GIT_WORK_TREE で指定されたツリー配下の git は除外される。
    ext_git_dir = tmp_path / "external_gitdir"
    ext_git_bin = ext_git_dir / "hooks"
    ext_git_bin.mkdir(parents=True)
    _make_stub_git(ext_git_bin)
    assert (
        _resolve_git_executable(
            inner_cwd,
            env={
                "PATH": str(ext_git_bin),
                "GIT_CEILING_DIRECTORIES": str(ceiling_dir),
                "GIT_DIR": str(ext_git_dir),
            },
        )
        is None
    )
    rel_wt_bin = inner_cwd / "rel_wt" / "bin"
    rel_wt_bin.mkdir(parents=True)
    _make_stub_git(rel_wt_bin)
    assert (
        _resolve_git_executable(
            inner_cwd,
            env={
                "PATH": str(rel_wt_bin),
                "GIT_CEILING_DIRECTORIES": str(ceiling_dir),
                "GIT_WORK_TREE": "rel_wt",
            },
        )
        is None
    )


def test_resolve_git_skips_unreadable_path_dir_and_symlink_loop(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """P1-2: PATH に読めないディレクトリやシンボリックリンクのループがあっても飛ばして次を使う。"""
    write(repo, "app.py", "x = 1\n")
    base = commit(repo)

    # 1) 実ファイルシステムのシンボリックリンクループ（単体ループ・相互ループ・候補ファイルループ）。
    self_loop = tmp_path / "self_loop"
    self_loop.symlink_to(self_loop, target_is_directory=True)
    loop_a = tmp_path / "loop_a"
    loop_b = tmp_path / "loop_b"
    loop_a.symlink_to(loop_b, target_is_directory=True)
    loop_b.symlink_to(loop_a, target_is_directory=True)
    cand_loop_dir = tmp_path / "cand_loop_dir"
    cand_loop_dir.mkdir()
    git_name = "git.exe" if sys.platform == "win32" else "git"
    (cand_loop_dir / git_name).symlink_to(cand_loop_dir / git_name)

    original_path = os.environ.get("PATH", "")
    poisoned_entries = [str(self_loop), str(loop_a), str(cand_loop_dir)]

    # 2) POSIX では実際に chmod 000 の読めないディレクトリと配下パスを PATH 先頭へ置く。
    locked_dir = tmp_path / "locked_root"
    locked_nested = locked_dir / ".local" / "bin"
    locked_nested.mkdir(parents=True)
    if sys.platform != "win32":
        locked_dir.chmod(0o000)
        poisoned_entries.extend([str(locked_dir), str(locked_nested)])
    try:
        monkeypatch.setenv("PATH", os.pathsep.join([*poisoned_entries, original_path]))
        resolved = _resolve_git_executable(repo)
        assert resolved is not None
        assert cli.main(["check", "--base", base, "--head", base, "--lang", "en"]) == 0
        captured = capsys.readouterr()
        assert "Result: PASSED" in captured.out
    finally:
        if sys.platform != "win32":
            locked_dir.chmod(0o700)

    # 3) Python 3.14 / Windows でも同じ例外経路（PermissionError・RuntimeError）を確実に検証する。
    sim_locked = tmp_path / "sim_locked"
    sim_loop = tmp_path / "sim_loop"
    valid_bin = tmp_path / "valid_bin"
    sim_locked.mkdir()
    sim_loop.mkdir()
    valid_bin.mkdir()
    valid_git = _make_stub_git(valid_bin)

    real_is_file = Path.is_file
    real_resolve = Path.resolve

    def flaky_is_file(self: Path) -> bool:
        if self.parent == sim_locked:
            raise PermissionError("permission denied")
        return real_is_file(self)

    def flaky_resolve(self: Path, strict: bool = False) -> Path:
        if self == sim_loop:
            raise RuntimeError("Symlink loop")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "is_file", flaky_is_file)
    monkeypatch.setattr(Path, "resolve", flaky_resolve)
    found = _resolve_git_executable(
        repo,
        env={
            "PATH": os.pathsep.join([str(sim_locked), str(sim_loop), str(valid_bin)]),
            "GIT_CEILING_DIRECTORIES": str(tmp_path),
        },
    )
    assert found is not None
    assert Path(found).resolve() == valid_git.resolve()


def test_resolve_git_case_insensitive_exclusion(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P2-3: 大文字小文字を区別しない FS で表記揺れの PATH があってもリポジトリ・cwd を除外する。"""
    repo_bin = repo / "bin"
    repo_bin.mkdir()
    _make_stub_git(repo_bin)

    other_cwd = tmp_path / "other_cwd"
    other_cwd.mkdir()
    _make_stub_git(other_cwd)

    safe_bin = tmp_path / "safe_bin"
    safe_bin.mkdir()
    safe_git = _make_stub_git(safe_bin)
    ceilings = str(tmp_path)

    # macOS（APFS）や Windows（NTFS）など大文字小文字を区別しない FS では実パス表記違いを検証する。
    repo_upper = repo.with_name(repo.name.upper())
    cwd_upper = other_cwd.with_name(other_cwd.name.upper())
    if repo_upper.exists() and os.path.samefile(repo_upper, repo):
        monkeypatch.chdir(other_cwd)
        assert (
            _resolve_git_executable(
                repo,
                env={
                    "PATH": os.pathsep.join([str(repo_upper / "bin"), str(cwd_upper)]),
                    "GIT_CEILING_DIRECTORIES": ceilings,
                },
            )
            is None
        )
        found = _resolve_git_executable(
            repo,
            env={
                "PATH": os.pathsep.join([str(repo_upper / "bin"), str(cwd_upper), str(safe_bin)]),
                "GIT_CEILING_DIRECTORIES": ceilings,
            },
        )
        assert found is not None
        assert Path(found).resolve() == safe_git.resolve()

    # Linux の ext4 など大文字小文字を区別する FS でも、samefile ベースの親比較経路を確実に検証する。
    alias_root = tmp_path / "REPO_UPPER_SIM"
    alias_bin = alias_root / "bin"
    alias_bin.mkdir(parents=True)
    _make_stub_git(alias_bin)
    real_samefile = os.path.samefile
    repo_resolved = repo.resolve()
    alias_resolved = alias_root.resolve()

    def sim_samefile(f1: os.PathLike[str] | str, f2: os.PathLike[str] | str) -> bool:
        p1, p2 = Path(f1), Path(f2)
        if {p1, p2} == {alias_resolved, repo_resolved}:
            return True
        return real_samefile(f1, f2)

    monkeypatch.setattr(repository.os.path, "samefile", sim_samefile)
    assert (
        _resolve_git_executable(
            repo,
            env={"PATH": str(alias_bin), "GIT_CEILING_DIRECTORIES": ceilings},
        )
        is None
    )
    assert repository._is_same_path(tmp_path / "missing_a", tmp_path / "missing_b") is False


def test_resolve_git_rejects_relative_path_entries_exclusively(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P2-4: 相対 PATH 拒否を外した場合に確実に失敗する（他ルールでは除外されない配置で検証）。"""
    outside_cwd = tmp_path / "outside_cwd"
    rel_bin = outside_cwd / "bin"
    rel_bin.mkdir(parents=True)
    rel_git = _make_stub_git(rel_bin)
    ceilings = str(tmp_path)

    monkeypatch.chdir(outside_cwd)
    # 絶対パスなら解決されることを確認し、相対パス拒否だけが効いていることを担保する。
    found_abs = _resolve_git_executable(
        repo,
        env={"PATH": str(rel_bin), "GIT_CEILING_DIRECTORIES": ceilings},
    )
    assert found_abs is not None
    assert Path(found_abs).resolve() == rel_git.resolve()

    for rel_entry in ("./bin", "bin"):
        assert (
            _resolve_git_executable(
                repo,
                env={"PATH": rel_entry, "GIT_CEILING_DIRECTORIES": ceilings},
            )
            is None
        )


def test_resolve_git_requires_executable_regular_file(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P2-4: 実行権限チェックと通常ファイル確認を外した場合に確実に失敗する。"""
    git_name = "git.exe" if sys.platform == "win32" else "git"
    dir_git_bin = tmp_path / "dir_git_bin"
    (dir_git_bin / git_name).mkdir(parents=True)

    nonexec_bin = tmp_path / "nonexec_bin"
    nonexec_bin.mkdir()
    nonexec_git = nonexec_bin / git_name
    nonexec_git.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    nonexec_git.chmod(0o644)

    valid_bin = tmp_path / "valid_bin"
    valid_bin.mkdir()
    valid_git = _make_stub_git(valid_bin)
    ceilings = str(tmp_path)

    assert (
        _resolve_git_executable(
            repo,
            env={"PATH": str(dir_git_bin), "GIT_CEILING_DIRECTORIES": ceilings},
        )
        is None
    )

    if sys.platform != "win32":
        assert (
            _resolve_git_executable(
                repo,
                env={"PATH": str(nonexec_bin), "GIT_CEILING_DIRECTORIES": ceilings},
            )
            is None
        )
        found = _resolve_git_executable(
            repo,
            env={
                "PATH": os.pathsep.join([str(nonexec_bin), str(valid_bin)]),
                "GIT_CEILING_DIRECTORIES": ceilings,
            },
        )
        assert found is not None
        assert Path(found).resolve() == valid_git.resolve()

    # Windows でも os.access(X_OK) の拒否経路を確実に検証する。
    real_access = os.access

    def fake_access(path: os.PathLike[str] | str, mode: int) -> bool:
        if Path(path).resolve() == nonexec_git.resolve():
            return False
        return real_access(path, mode)

    monkeypatch.setattr(repository.os, "access", fake_access)
    assert (
        _resolve_git_executable(
            repo,
            env={"PATH": str(nonexec_bin), "GIT_CEILING_DIRECTORIES": ceilings},
        )
        is None
    )
    found_after = _resolve_git_executable(
        repo,
        env={
            "PATH": os.pathsep.join([str(nonexec_bin), str(valid_bin)]),
            "GIT_CEILING_DIRECTORIES": ceilings,
        },
    )
    assert found_after is not None
    assert Path(found_after).resolve() == valid_git.resolve()


def test_resolve_git_directory_exclusion_blocks_symlinks_to_outside_git(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P2-4: ディレクトリ側の除外を外した場合に確実に失敗する（外部実体へのリンク経由を検証）。"""
    git_name = "git.exe" if sys.platform == "win32" else "git"
    safe_bin = tmp_path / "safe_bin"
    safe_bin.mkdir()
    safe_git = _make_stub_git(safe_bin)
    ceilings = str(tmp_path)

    # 外部の safe_bin 自体は許可される（候補解決先の除外だけでは防げないことを先に確認）。
    found_safe = _resolve_git_executable(
        repo,
        env={"PATH": str(safe_bin), "GIT_CEILING_DIRECTORIES": ceilings},
    )
    assert found_safe is not None
    assert Path(found_safe).resolve() == safe_git.resolve()

    # repo 配下のディレクトリに、外部 safe_bin/git を指すシンボリックリンクを置く。
    repo_link_bin = repo / "link_bin"
    repo_link_bin.mkdir()
    (repo_link_bin / git_name).symlink_to(safe_git)
    assert (
        _resolve_git_executable(
            repo,
            env={"PATH": str(repo_link_bin), "GIT_CEILING_DIRECTORIES": ceilings},
        )
        is None
    )

    # repo 配下のディレクトリ自体が外部 safe_bin へのシンボリックリンクであっても拒否する。
    repo_dir_link = repo / "dir_link"
    repo_dir_link.symlink_to(safe_bin, target_is_directory=True)
    assert (
        _resolve_git_executable(
            repo,
            env={"PATH": str(repo_dir_link), "GIT_CEILING_DIRECTORIES": ceilings},
        )
        is None
    )

    # cwd 直下に外部 safe_bin/git へのシンボリックリンクがある場合もディレクトリ除外で拒否する。
    other_cwd = tmp_path / "other_cwd"
    other_cwd.mkdir()
    (other_cwd / git_name).symlink_to(safe_git)
    monkeypatch.chdir(other_cwd)
    assert (
        _resolve_git_executable(
            repo,
            env={"PATH": str(other_cwd), "GIT_CEILING_DIRECTORIES": ceilings},
        )
        is None
    )


def test_resolve_taskkill_executable_uses_absolute_system32_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """taskkill.exe は常にドライブ文字付きの SystemRoot\\System32\\taskkill.exe へ解決する。"""
    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.delenv("SYSTEMROOT", raising=False)
    assert criteria._resolve_taskkill_executable() == r"C:\Windows\System32\taskkill.exe"

    monkeypatch.setenv("SystemRoot", r"D:\WinNT")
    assert criteria._resolve_taskkill_executable() == r"D:\WinNT\System32\taskkill.exe"

    # 相対パス・UNC・前後空白・ドライブなしのパス・親参照は既定値へ戻す（P2-6）。
    for invalid_root in (
        ".",
        "Windows",
        r"\Windows",
        r"C:Windows",
        r"\\attacker\share",
        "//attacker/share",
        r"\\?\C:\Windows",
        r" C:\Windows",
        r"C:\Windows ",
        "C:\\Windows\t",
        r"C:\Windows\..\Evil",
        "Ä:\\Windows",
    ):
        monkeypatch.setenv("SystemRoot", invalid_root)
        assert criteria._resolve_taskkill_executable() == r"C:\Windows\System32\taskkill.exe", (
            invalid_root
        )

    # stop_tree が解決済み絶対パスで呼び出すことを確認する。
    calls: list[list[str]] = []
    monkeypatch.setenv("SystemRoot", r"E:\Windows")
    monkeypatch.setattr(criteria.sys, "platform", "win32")
    monkeypatch.setattr(criteria.subprocess, "run", lambda args, **kwargs: calls.append(list(args)))
    killed: list[int] = []
    fake_proc = SimpleNamespace(pid=4242, kill=lambda: killed.append(4242))
    criteria.stop_tree(fake_proc)
    assert calls == [[r"E:\Windows\System32\taskkill.exe", "/F", "/T", "/PID", "4242"]]
    assert killed == [4242]


# --- パッケージング・メタデータ・py.typed ---


def test_packaging_metadata_and_pr3a_guardrails() -> None:
    """pyproject.toml・__version__・REPOSITORY_URI・py.typed・非破壊境界の整合性を検証する。"""
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    project = data["project"]

    assert data["build-system"]["requires"] == ["hatchling>=1.27"]
    assert project["version"] == __version__ == "0.1.0"
    assert DEFAULT_LANG == "ja"
    assert project["dependencies"] == []
    assert project["readme"] == "README.md"
    assert project["license"] == "MIT"
    assert project["license-files"] == ["LICENSE"]
    assert project["authors"]
    assert project["keywords"]
    assert project["classifiers"]
    assert not any(c.startswith("License ::") for c in project["classifiers"])
    assert "Typing :: Typed" in project["classifiers"]

    urls = project["urls"]
    assert urls["Repository"] == REPOSITORY_URI
    assert urls["Homepage"] == REPOSITORY_URI
    assert urls["Issues"] == f"{REPOSITORY_URI}/issues"
    assert urls["Changelog"] == f"{REPOSITORY_URI}/blob/main/CHANGELOG.md"

    sdist = data["tool"]["hatch"]["build"]["targets"]["sdist"]
    wheel = data["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert sdist["only-include"] == ["src", "README.md", "LICENSE", "CHANGELOG.md"]
    assert wheel["packages"] == ["src/agent_change_verifier"]
    assert (PACKAGE_DIR / "py.typed").is_file()


def test_check_package_script_validates_clean_and_dirty_archives(tmp_path: Path) -> None:
    """scripts/check_package.py が正常・余分ファイル・依存混入を正しく判定する。"""
    spec = importlib.util.spec_from_file_location(
        "check_package", ROOT / "scripts/check_package.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    sources = sorted(p.name for p in PACKAGE_DIR.iterdir() if p.is_file())
    dist_info = f"agent_change_verifier-{__version__}.dist-info"
    metadata = (
        f"Metadata-Version: 2.4\nName: agent-change-verifier\nVersion: {__version__}\n"
        "License-Expression: MIT\nLicense-File: LICENSE\n"
    )

    good_dir = tmp_path / "good"
    good_dir.mkdir()
    with zipfile.ZipFile(
        good_dir / f"agent_change_verifier-{__version__}-py3-none-any.whl", "w"
    ) as whl:
        for name in sources:
            whl.writestr(f"agent_change_verifier/{name}", "")
        whl.writestr(f"{dist_info}/METADATA", metadata)
        for item in ("RECORD", "WHEEL", "entry_points.txt", "licenses/LICENSE"):
            whl.writestr(f"{dist_info}/{item}", "")
    with tarfile.open(good_dir / f"agent_change_verifier-{__version__}.tar.gz", "w:gz") as sdist:
        prefix = f"agent_change_verifier-{__version__}"
        for rel in (
            *(f"src/agent_change_verifier/{name}" for name in sources),
            ".gitignore",
            "CHANGELOG.md",
            "LICENSE",
            "PKG-INFO",
            "README.md",
            "pyproject.toml",
        ):
            info = tarfile.TarInfo(f"{prefix}/{rel}")
            info.size = 0
            sdist.addfile(info)

    assert module.main([str(good_dir)]) == 0

    # 余分なファイル（HUMAN_TODO.md 等）や実行時依存を検出して失敗させる。
    bad_dir = tmp_path / "bad"
    shutil.copytree(good_dir, bad_dir)
    with tarfile.open(bad_dir / f"agent_change_verifier-{__version__}.tar.gz", "w:gz") as sdist:
        info = tarfile.TarInfo(f"agent_change_verifier-{__version__}/HUMAN_TODO.md")
        info.size = 0
        sdist.addfile(info)
    assert module.main([str(bad_dir)]) == 1


# --- README リンク・英語 CLI 規約 ---


@pytest.mark.parametrize("filename", ["README.md", "README.ja.md"])
def test_readme_has_no_relative_links(filename: str) -> None:
    """コードブロックを除いた README に相対リンクが 0 件であることを確かめる。"""
    text = (ROOT / filename).read_text(encoding="utf-8")
    links = _extract_markdown_links(text)
    assert links
    relative = [link for link in links if not link.startswith(("https://", "#"))]
    assert relative == [], f"{filename} has relative links: {relative}"


def test_english_readme_cli_examples_specify_lang_en() -> None:
    """PR-3A（0.1.x）の間、英語 README の全 acv check 例に --lang en が明記されている。"""
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"{REPOSITORY_URI}/blob/main/README.ja.md" in text
    assert f"{REPOSITORY_URI}/blob/main/LICENSE" in text

    in_shell = False
    cli_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not in_shell and stripped in {"```sh", "```bash", "```console"}:
            in_shell = True
            continue
        if in_shell and stripped == "```":
            in_shell = False
            continue
        if in_shell:
            cmd = stripped.removeprefix("$ ").strip()
            if cmd.startswith("acv check "):
                cli_lines.append(cmd)

    assert cli_lines
    missing_lang = [cmd for cmd in cli_lines if "--lang en" not in cmd]
    assert missing_lang == [], f"CLI examples missing --lang en: {missing_lang}"


# --- CI ワークフロー堅牢化 ---


def test_ci_workflow_is_hardened_and_cross_os() -> None:
    """ci.yml のトリガー・権限・SHA 固定・クロス OS マトリクス・ゲートを検証する。"""
    workflow = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    # PyYAML は YAML 1.1 の `on:` を True として読み込む。
    triggers = workflow.get("on", workflow.get(True))
    assert "pull_request" in triggers
    assert triggers["push"]["branches"] == ["main"]
    assert "workflow_dispatch" in triggers
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["defaults"]["run"]["shell"] == "bash"

    jobs = workflow["jobs"]
    assert {"static", "test", "action-smoke", "ci-pass"} <= set(jobs)

    sha_uses = re.compile(r"^[^/]+/[^@]+@[0-9a-f]{40}$")
    for job_name, job in jobs.items():
        for step in job.get("steps", []):
            uses = step.get("uses")
            if uses and uses != "./":
                assert sha_uses.fullmatch(uses), f"{job_name}: unpinned action {uses}"
            if uses and uses.startswith("actions/checkout@"):
                assert step.get("with", {}).get("persist-credentials") is False

    matrix = jobs["test"]["strategy"]["matrix"]
    assert matrix["os"] == ["ubuntu-latest", "windows-latest"]
    assert matrix["python-version"] == ["3.11", "3.12", "3.13", "3.14"]
    for step in jobs["test"]["steps"]:
        run = step.get("run", "")
        if "pytest" in run:
            assert step.get("env", {}).get("PYTHONUTF8") == "1"
            assert " -k " not in run

    assert jobs["action-smoke"]["strategy"]["matrix"]["os"] == ["ubuntu-latest", "windows-latest"]
    assert jobs["ci-pass"]["if"] == "always()"
    assert set(jobs["ci-pass"]["needs"]) == {"static", "test", "action-smoke"}
