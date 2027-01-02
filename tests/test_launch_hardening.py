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

from agent_change_verifier import REPOSITORY_URI, __version__, criteria, repository
from agent_change_verifier.catalog import DEFAULT_LANG
from agent_change_verifier.repository import (
    VerificationError,
    _resolve_git_executable,
    _safe_resolve,
    compare,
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
        # PATHEXT で .EXE が優先されるため、実行可能な偽 git.exe も併設する。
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
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """安全な git が見つからない場合、素の 'git' へフォールバックせず失敗する。"""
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
    with pytest.raises(VerificationError):
        read_blobs(repo, {"a" * 40})
    assert not marker.exists()


def test_resolve_git_env_override_and_safe_resolve_oserror(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """env 引数の PATH/PATHEXT（Windows の大小文字違いを含む）と _safe_resolve の例外を扱う。"""
    assert _resolve_git_executable(repo, env={"PATH": ""}) is None

    win_bin = tmp_path / "win_git_bin"
    win_bin.mkdir()
    fake_exe = win_bin / "git.exe"
    fake_exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    fake_exe.chmod(0o755)

    with monkeypatch.context() as patch:
        patch.setattr(repository.sys, "platform", "win32")
        assert _resolve_git_executable(repo, env={"Path": ""}) is None
        assert _resolve_git_executable(repo, env={"OTHER": "1"}) is None
        assert repository._git_candidates({"pathext": ".exe;.cmd"}) == ("git.exe", "git.cmd")
        assert repository._git_candidates({"PATHEXT": ""}) == (
            "git.COM",
            "git.EXE",
            "git.BAT",
            "git.CMD",
        )
        found = _resolve_git_executable(repo, env={"Path": f'"{win_bin}"', "PATHEXT": ".exe"})
        assert found is not None
        assert Path(found).resolve() == fake_exe.resolve()

    def fail_resolve(self: Path, strict: bool = False) -> Path:
        raise OSError("cannot resolve")

    monkeypatch.setattr(Path, "resolve", fail_resolve)
    assert _safe_resolve(repo) is None


def test_resolve_taskkill_executable_uses_absolute_system32_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """taskkill.exe は常に SystemRoot\\System32\\taskkill.exe の絶対パスへ解決する。"""
    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.delenv("SYSTEMROOT", raising=False)
    assert criteria._resolve_taskkill_executable() == r"C:\Windows\System32\taskkill.exe"

    monkeypatch.setenv("SystemRoot", r"D:\WinNT")
    assert criteria._resolve_taskkill_executable() == r"D:\WinNT\System32\taskkill.exe"

    # 相対パスが設定されていても CWD 乗っ取りを防ぎ既定値へ戻す。
    monkeypatch.setenv("SystemRoot", ".")
    assert criteria._resolve_taskkill_executable() == r"C:\Windows\System32\taskkill.exe"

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
