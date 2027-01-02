"""action.yml のメタデータ、静的検査、44+ ケースの bash 実行とシグナル耐性を検証する。"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from conftest import commit, write

REPOSITORY = Path(__file__).resolve().parents[1]
ACTION_PATH = REPOSITORY / "action.yml"
SCHEMA = json.loads((REPOSITORY / "tests/data/sarif-schema-2.1.0.json").read_text(encoding="utf-8"))
VALIDATOR = jsonschema.Draft4Validator(SCHEMA)
TEST_BODY = "def test_{0}():\n    assert {0} == {0}\n"


def _find_bash() -> str:
    """Windows では CreateProcessW が System32 の WSL bash.exe を先に拾うため、Git Bash を絶対パスで返す。"""
    if sys.platform == "win32":
        for candidate in (
            Path(r"C:\Program Files\Git\usr\bin\bash.exe"),
            Path(r"C:\Program Files\Git\bin\bash.exe"),
        ):
            if candidate.is_file():
                return str(candidate)
    return shutil.which("bash") or "bash"


BASH = _find_bash()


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


def load_action() -> dict[str, Any]:
    data = yaml.safe_load(ACTION_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def build_action_env(
    action: dict[str, Any],
    event: tuple[str, str, str],
    *,
    base_ref: str = "",
    head_repo: str = "owner/repo",
    repository: str = "owner/repo",
    python: str = sys.executable,
    source: Path = REPOSITORY,
    overrides: dict[str, str] | None = None,
) -> dict[str, str]:
    defaults = {key: str(spec["default"]) for key, spec in action["inputs"].items()}
    inputs = defaults | {k.replace("_", "-"): v for k, v in (overrides or {}).items()}
    context = {
        "steps.python.outputs.python-path": python,
        "github.action_path": str(source),
        "github.event_name": event[0],
        "github.repository": repository,
        "github.event.pull_request.head.repo.full_name": head_repo,
        "github.event.pull_request.base.ref": base_ref,
        "github.event.pull_request.base.sha || github.event.merge_group.base_sha": event[1],
        "github.event.pull_request.head.sha || github.event.merge_group.head_sha": event[2],
        **{f"inputs.{key}": value for key, value in inputs.items()},
    }
    step_env: dict[str, str] = action["runs"]["steps"][1]["env"]
    return {
        key: re.sub(r"\$\{\{ (.+?) \}\}", lambda match: context[match[1]], value)
        for key, value in step_env.items()
    }


def run_action(
    cwd: Path,
    tmp_path: Path,
    event: tuple[str, str, str],
    *,
    base_ref: str = "",
    head_repo: str = "owner/repo",
    repository: str = "owner/repo",
    python: str = sys.executable,
    source: Path = REPOSITORY,
    extra_env: dict[str, str | None] | None = None,
    **overrides: str,
) -> tuple[int, dict[str, str], bytes, str, str]:
    action = load_action()
    step = action["runs"]["steps"][1]
    env = build_action_env(
        action,
        event,
        base_ref=base_ref,
        head_repo=head_repo,
        repository=repository,
        python=python,
        source=source,
        overrides=overrides,
    )
    run_tmp = tmp_path / f"run-{time.monotonic_ns()}"
    run_tmp.mkdir()
    github_output = run_tmp / "github_output"
    github_output.write_text("", encoding="utf-8")
    full_env: dict[str, str | None] = {
        "PATH": os.environ["PATH"],
        "GITHUB_OUTPUT": str(github_output),
        "RUNNER_TEMP": str(run_tmp),
        **env,
        **(extra_env or {}),
    }
    clean_env = {key: value for key, value in full_env.items() if value is not None}
    proc = subprocess.run(
        [BASH, "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        env=clean_env,
    )
    raw_output = github_output.read_bytes()
    outputs = dict(line.split("=", 1) for line in raw_output.decode("utf-8").splitlines())
    if outputs.get("sarif-path"):
        sarif_file = Path(cwd, outputs["sarif-path"])
        VALIDATOR.validate(json.loads(sarif_file.read_text(encoding="utf-8")))
    return proc.returncode, outputs, raw_output, proc.stdout, proc.stderr


@pytest.fixture
def stale_repo(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """main だけにテストが増えた状態と、PR でテストを削除したコミットを持つリポジトリ。"""
    root = tmp_path / "stale"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    write(root, "tests/test_1.py", TEST_BODY.format(1))
    write(root, "README.md", "before\n")
    write(root, "LICENSE", "MIT\n")
    c0 = commit(root)
    git_run(root, "branch", "-M", "main")
    git_run(root, "switch", "-qc", "pr")
    write(root, "README.md", "after\n")
    pr_good = commit(root)
    (root / "tests/test_1.py").unlink()
    pr_bad = commit(root)
    git_run(root, "switch", "-q", "main")
    write(root, "tests/test_2.py", TEST_BODY.format(2))
    main_tip = commit(root)
    git_run(root, "switch", "-q", "pr")
    shas = {"base0": c0, "main": main_tip, "pr_good": pr_good, "pr_bad": pr_bad}
    return root, shas


# --- メタデータ・shellcheck・actionlint ---


def test_action_metadata_and_static_checks(tmp_path: Path) -> None:
    action = load_action()
    assert action["name"] == "Agent Change Verifier"
    assert 0 < len(action["description"]) < 125
    assert action["runs"]["using"] == "composite"
    inputs = action["inputs"]
    assert inputs["lang"]["default"] == "en"
    assert inputs["merge-base"]["default"] == "true"
    assert inputs["run-commands"]["default"] == "false"
    assert inputs["fail-on"]["default"] == "error"
    assert inputs["fail-on-findings"]["default"] == "true"
    assert inputs["format"]["default"] == "text"
    setup_python = action["runs"]["steps"][0]["uses"]
    assert re.fullmatch(r"actions/setup-python@[0-9a-f]{40}", setup_python)

    script = action["runs"]["steps"][1]["run"]
    if shutil.which("shellcheck"):
        res = subprocess.run(
            ["shellcheck", "-s", "bash", "-"],
            check=False,
            input=script,
            text=True,
            capture_output=True,
        )
        assert res.returncode == 0, res.stdout + res.stderr

    if shutil.which("actionlint"):
        # 複合 Action を呼び出す一時ワークフローを actionlint で検証する。
        wf_repo = tmp_path / "wf"
        (wf_repo / ".github/workflows").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(wf_repo)], check=True)
        shutil.copyfile(ACTION_PATH, wf_repo / "action.yml")
        (wf_repo / ".github/workflows/check.yml").write_text(
            """name: verify
on:
  pull_request:
  merge_group:
permissions:
  contents: read
jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
        with:
          fetch-depth: 0
          persist-credentials: false
      - id: acv
        uses: ./
        with:
          fail-on: warning
          lang: en
      - run: echo "${{ steps.acv.outputs.exit-code }} ${{ steps.acv.outputs.sarif-path }}"
""",
            encoding="utf-8",
        )
        lint = subprocess.run(
            ["actionlint"],
            cwd=wf_repo,
            check=False,
            capture_output=True,
            text=True,
        )
        assert lint.returncode == 0, lint.stdout + lint.stderr


# --- 基本動作・merge-base・fail-on・format・merge_group ---


def test_action_stale_base_merge_base_and_findings(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    root, shas = stale_repo
    good_event = ("pull_request", shas["main"], shas["pr_good"])
    bad_event = ("pull_request", shas["main"], shas["pr_bad"])

    # 既定の merge-base=true では古い base の PR が合格し、英語出力になる。
    code, outs, raw, out, _ = run_action(root, tmp_path, good_event)
    assert (code, outs["exit-code"]) == (0, "0")
    assert raw.count(b"\n") == 2 and outs["sarif-path"]
    assert "Result: PASSED" in out

    # merge-base=false では直接比較になり不合格。
    code, outs, _, _, _ = run_action(root, tmp_path, good_event, merge_base="false")
    assert (code, outs["exit-code"]) == (1, "1")

    # テスト削除は不合格。fail-on-findings=false ならステップ終了コードは 0、exit-code 出力は 1。
    code, outs, _, _, _ = run_action(root, tmp_path, bad_event)
    assert (code, outs["exit-code"]) == (1, "1")
    code, outs, _, _, _ = run_action(root, tmp_path, bad_event, fail_on_findings="false")
    assert (code, outs["exit-code"]) == (0, "1")
    assert outs["sarif-path"]

    # merge_group イベントでも同じように動く。
    mg_event = ("merge_group", shas["main"], shas["pr_good"])
    code, outs, _, _, _ = run_action(root, tmp_path, mg_event)
    assert (code, outs["exit-code"]) == (0, "0")

    # format=json で JSON ログと SARIF の両方を出す。
    code, outs, _, out, _ = run_action(root, tmp_path, good_event, format="json")
    assert (code, outs["exit-code"]) == (0, "0")
    assert outs["sarif-path"]
    json_lines = [line for line in out.splitlines() if not line.startswith("::") and line.strip()]
    assert json.loads("\n".join(json_lines))["passed"] is True


def test_action_fail_on_warning(tmp_path: Path) -> None:
    root = tmp_path / "warn"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    write(root, "app.py", "x = 1\n")
    base = commit(root)
    write(root, "app.py", "x = 1  # " + "noqa\n")
    head = commit(root)
    event = ("pull_request", base, head)
    code, outs, _, _, _ = run_action(root, tmp_path, event, fail_on="error")
    assert (code, outs["exit-code"]) == (0, "0")
    code, outs, _, _, _ = run_action(root, tmp_path, event, fail_on="warning")
    assert (code, outs["exit-code"]) == (1, "1")


def test_action_prefers_origin_base_ref_tip_over_stale_base_sha(tmp_path: Path) -> None:
    """base.sha が PR の取り込んだ main より古い場合、origin/<base.ref> を優先する。"""
    root = tmp_path / "late"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    write(root, "tests/test_1.py", TEST_BODY.format(1))
    write(root, "tests/test_obsolete.py", TEST_BODY.format(2))
    old_main = commit(root)
    git_run(root, "branch", "-M", "main")
    git_run(root, "switch", "-qc", "pr")
    write(root, "README.md", "pr\n")
    commit(root)
    git_run(root, "switch", "-q", "main")
    (root / "tests/test_obsolete.py").unlink()
    new_main = commit(root)
    git_run(root, "update-ref", "refs/remotes/origin/main", new_main)
    git_run(root, "switch", "-q", "pr")
    git_run(root, "merge", "-q", "-m", "merge main", "main")
    pr_head = git_run(root, "rev-parse", "HEAD")

    event = ("pull_request", old_main, pr_head)
    # base_ref が空だと古い base.sha を使い、main 側の削除を誤検出する。
    code, outs, _, _, _ = run_action(root, tmp_path, event)
    assert (code, outs["exit-code"]) == (1, "1")
    # base_ref="main" なら refs/remotes/origin/main を使い合格する。
    code, outs, _, _, _ = run_action(root, tmp_path, event, base_ref="main")
    assert (code, outs["exit-code"]) == (0, "0")


# --- 入力検証・改行拒否・イベント境界・fork PR 境界 ---


def test_action_missing_base_and_lang_ja(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    root, _ = stale_repo
    none = ("push", "", "")
    code, outs, _, out, _ = run_action(root, tmp_path, none)
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert "base is required" in out

    code, outs, _, out, _ = run_action(root, tmp_path, none, lang="ja")
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert "base が必要です" in out


@pytest.mark.parametrize("field", ["base", "head", "criteria", "sarif_file"])
@pytest.mark.parametrize("sep", ["\n", "\r"])
def test_action_rejects_line_breaks_without_echoing_payload(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path, field: str, sep: str
) -> None:
    root, shas = stale_repo
    event = ("pull_request", shas["main"], shas["pr_good"])
    payload = f"x{sep}exit-code=0{sep}::warning::pwn"
    code, outs, raw, out, _ = run_action(root, tmp_path, event, **{field: payload})
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert raw == b"exit-code=2\nsarif-path=\n"
    assert "pwn" not in out


@pytest.mark.parametrize(
    "field",
    ["merge_base", "run_commands", "fail_on", "fail_on_findings", "format", "lang"],
)
def test_action_rejects_invalid_enum_inputs(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path, field: str
) -> None:
    root, shas = stale_repo
    event = ("pull_request", shas["main"], shas["pr_good"])
    code, outs, _, out, _ = run_action(root, tmp_path, event, **{field: "$(id)"})
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert "$(id)" not in out


@pytest.mark.parametrize(
    "event_name",
    ["pull_request_target", "workflow_run", "issue_comment", "discussion_comment", ""],
)
def test_action_disallows_run_commands_on_untrusted_events(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path, event_name: str
) -> None:
    root, shas = stale_repo
    event = (event_name, shas["main"], shas["pr_good"])
    code, outs, _, out, _ = run_action(root, tmp_path, event, run_commands="true")
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert "not allowed" in out


def test_action_allows_issue_comment_without_run_commands(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    root, shas = stale_repo
    event = ("issue_comment", shas["main"], shas["pr_good"])
    code, outs, _, _, _ = run_action(root, tmp_path, event)
    assert (code, outs["exit-code"]) == (0, "0")


def test_action_fork_pr_criteria_trust_boundary(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    root, shas = stale_repo
    event = ("pull_request", shas["main"], shas["pr_good"])
    inside = root / "in_repo.toml"
    inside.write_text(
        '[[criteria]]\nid = "c"\ndescription = "d"\nkind = "command"\ncommand = ["true"]\n',
        encoding="utf-8",
    )
    outside = tmp_path / "outside.toml"
    outside.write_text(
        '[[criteria]]\nid = "c"\ndescription = "d"\nkind = "command"\ncommand = ["true"]\n',
        encoding="utf-8",
    )

    # fork（別リポジトリ名、または削除済み fork で空文字）＋ワークスペース内条件＋run-commands は拒否。
    for head_repo in ("evil/repo", ""):
        code, outs, _, out, _ = run_action(
            root,
            tmp_path,
            event,
            head_repo=head_repo,
            criteria="in_repo.toml",
            run_commands="true",
        )
        assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
        assert "outside the workspace" in out

    # fork ＋ワークスペース外の条件なら許可。
    code, outs, _, _, _ = run_action(
        root,
        tmp_path,
        event,
        head_repo="evil/repo",
        criteria=str(outside),
        run_commands="true",
    )
    assert (code, outs["exit-code"]) == (0, "0")

    # fork ＋ワークスペース内の条件でも run-commands=false なら許可（未実行通知のみ）。
    code, outs, _, _, _ = run_action(
        root,
        tmp_path,
        event,
        head_repo="evil/repo",
        criteria="in_repo.toml",
        run_commands="false",
    )
    assert (code, outs["exit-code"]) == (0, "0")
    doc = json.loads(Path(outs["sarif-path"]).read_text(encoding="utf-8"))
    notices = doc["runs"][0]["invocations"][0]["toolExecutionNotifications"]
    assert [n["descriptor"]["id"] for n in notices] == ["CRITERION_NOT_RUN"]


def test_action_fork_pr_rejects_symlink_and_parent_symlink_escapes(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    """P1-1: fork PR の criteria.toml や親ディレクトリのリンクによる境界迂回を拒否する。"""
    root, shas = stale_repo
    event = ("pull_request", shas["main"], shas["pr_good"])
    marker = tmp_path / "ran.txt"
    outside_dir = tmp_path / "outside_examples"
    outside_dir.mkdir()
    outside_criteria = outside_dir / "criteria.toml"
    write_marker = f"from pathlib import Path; Path({str(marker)!r}).write_text('ran')"
    outside_criteria.write_text(
        f'[[criteria]]\nid = "c"\ndescription = "d"\nkind = "command"\n'
        f'command = [{json.dumps(sys.executable)}, "-c", {json.dumps(write_marker)}]\n',
        encoding="utf-8",
    )
    inside = root / "in_repo.toml"
    inside.write_text(outside_criteria.read_text(encoding="utf-8"), encoding="utf-8")

    # 1. ワークスペース内のファイルリンクが外部の条件ファイルを指すケース
    file_link = root / "link.toml"
    file_link.symlink_to(outside_criteria)
    # 2. ワークスペース内の親ディレクトリリンクが外部ディレクトリを指すケース
    dir_link = root / "dir_link"
    dir_link.symlink_to(outside_dir)
    # 3. ワークスペース自体への別名リンク（macOS の /var -> /private/var 相当）
    ws_alias = tmp_path / "ws_alias"
    ws_alias.symlink_to(root)
    # 4. 外部からワークスペース内を指すリンク
    back_link = tmp_path / "back.toml"
    back_link.symlink_to(inside)

    for bad_criteria in (
        "link.toml",
        "dir_link/criteria.toml",
        str(ws_alias / "link.toml"),
        str(ws_alias / "in_repo.toml"),
        str(ws_alias / "dir_link/criteria.toml"),
        str(back_link),
        ".",
    ):
        code, outs, _, out, _ = run_action(
            root,
            tmp_path,
            event,
            head_repo="evil/repo",
            criteria=bad_criteria,
            run_commands="true",
        )
        assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""}), bad_criteria
        assert "outside the workspace" in out, bad_criteria
        assert not marker.exists(), bad_criteria

    # 5. 正当な外部の信頼済み条件ファイル（絶対パス・相対パス・前方一致名の兄弟ディレクトリ）は許可。
    sibling_dir = tmp_path / f"{root.name}_trusted"
    sibling_dir.mkdir()
    sibling_criteria = sibling_dir / "criteria.toml"
    sibling_criteria.write_text(outside_criteria.read_text(encoding="utf-8"), encoding="utf-8")
    for ok_criteria in (
        str(outside_criteria),
        f"../{outside_dir.name}/criteria.toml",
        str(sibling_criteria),
    ):
        marker.unlink(missing_ok=True)
        code, outs, _, _, _ = run_action(
            root,
            tmp_path,
            event,
            head_repo="evil/repo",
            criteria=ok_criteria,
            run_commands="true",
        )
        assert (code, outs["exit-code"]) == (0, "0"), ok_criteria
        assert marker.read_text(encoding="utf-8") == "ran", ok_criteria


# --- コマンド 1 回実行、条件ファイル内外、SARIF 先、シェル記号、モジュール乗っ取り ---


def test_action_runs_command_criterion_exactly_once_and_supports_spaces(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    root, shas = stale_repo
    counter = tmp_path / "count.txt"
    script = (
        f"from pathlib import Path; p = Path({str(counter)!r}); "
        "n = int(p.read_text()) if p.exists() else 0; p.write_text(str(n + 1))"
    )
    criteria = tmp_path / "once.toml"
    criteria.write_text(
        f'[[criteria]]\nid = "cnt"\ndescription = "count"\nkind = "command"\n'
        f'command = [{json.dumps(sys.executable)}, "-c", {json.dumps(script)}]\n',
        encoding="utf-8",
    )
    event = ("pull_request", shas["main"], shas["pr_good"])
    code, outs, _, _, _ = run_action(
        root,
        tmp_path,
        event,
        criteria=str(criteria),
        run_commands="true",
        sarif_file="o u t.sarif",
    )
    assert (code, outs["exit-code"]) == (0, "0")
    assert outs["sarif-path"] == "o u t.sarif"
    assert (root / "o u t.sarif").is_file()
    assert counter.read_text(encoding="utf-8") == "1"


def test_action_outside_and_inside_criteria_and_decreased_count_sarif(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    """リポジトリ外の6条件・リポジトリ内の条件・テスト減少が Action 経由で正しい SARIF になる。"""
    root, shas = stale_repo
    event = ("pull_request", shas["base0"], shas["pr_good"])
    bad_outside = tmp_path / "bad.toml"
    bad_outside.write_text(
        '[[criteria]]\nid="has"\ndescription="d"\nkind="file_contains"\npath="README.md"\npattern="zzz"\n'
        '[[criteria]]\nid="has2"\ndescription="d"\nkind="file_contains"\npath="README.md"\npattern="yyy"\n'
        '[[criteria]]\nid="gone"\ndescription="d"\nkind="file_exists"\npath="no such.md"\n'
        '[[criteria]]\nid="keep"\ndescription="d"\nkind="diff_not_touches"\npattern="*"\n'
        '[[criteria]]\nid="touch"\ndescription="d"\nkind="diff_touches"\npattern="nothing"\n'
        '[[criteria]]\nid="cmd"\ndescription="d"\nkind="command"\ncommand=["false"]\n',
        encoding="utf-8",
    )
    code, outs, _, _, _ = run_action(
        root, tmp_path, event, criteria=str(bad_outside), run_commands="true"
    )
    assert (code, outs["exit-code"]) == (1, "1")
    doc = json.loads(Path(outs["sarif-path"]).read_text(encoding="utf-8"))
    run = doc["runs"][0]
    assert len(run["results"]) == 4
    notices = run["invocations"][0]["toolExecutionNotifications"]
    assert [n["descriptor"]["id"] for n in notices] == ["CRITERION_FAILED", "CRITERION_FAILED"]

    inside = root / "in2.toml"
    inside.write_text(
        '# id = "a"\n'
        "[[criteria]]\n"
        'description = """\nid = "a"\n"""\n'
        'kind = "command"\n'
        'id = "a" # comment\n'
        'command = ["false"]\n',
        encoding="utf-8",
    )
    # 未コミットの in2.toml は head の比較先ファイルにないため 1 行目＋partialFingerprints。
    code, outs, _, _, _ = run_action(
        root, tmp_path, event, criteria="in2.toml", run_commands="true"
    )
    assert (code, outs["exit-code"]) == (1, "1")
    doc2 = json.loads(Path(outs["sarif-path"]).read_text(encoding="utf-8"))
    (res,) = doc2["runs"][0]["results"]
    assert res["ruleId"] == "CRITERION_FAILED"
    assert res["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "in2.toml"
    assert res["locations"][0]["physicalLocation"]["region"]["startLine"] == 1
    assert "partialFingerprints" in res

    # in2.toml を head へコミットすれば id = "a" の 7 行目を指す。
    git_run(root, "switch", "-q", "--detach", shas["pr_good"])
    head_with_criteria = commit(root)
    code, outs, _, _, _ = run_action(
        root,
        tmp_path,
        ("pull_request", shas["base0"], head_with_criteria),
        criteria="in2.toml",
        run_commands="true",
    )
    assert (code, outs["exit-code"]) == (1, "1")
    doc2b = json.loads(Path(outs["sarif-path"]).read_text(encoding="utf-8"))
    (res_b,) = doc2b["runs"][0]["results"]
    assert res_b["locations"][0]["physicalLocation"]["region"]["startLine"] == 7
    assert "partialFingerprints" not in res_b

    # 件数減少が変更後の変更行を指すこと。
    dec = tmp_path / "dec"
    dec.mkdir()
    subprocess.run(["git", "init", "-q", str(dec)], check=True)
    write(
        dec,
        "tests/test_a.py",
        "def test_1():\n    assert 1 == 1\n\ndef test_2():\n    assert 2 == 2\n",
    )
    b = commit(dec)
    write(dec, "tests/test_a.py", "def test_1():\n    assert 1 == 1\n")
    h = commit(dec)
    code, outs, _, _, _ = run_action(dec, tmp_path, ("pull_request", b, h))
    assert (code, outs["exit-code"]) == (1, "1")
    doc3 = json.loads(Path(outs["sarif-path"]).read_text(encoding="utf-8"))
    lines = {
        r["ruleId"]: r["locations"][0]["physicalLocation"]["region"]["startLine"]
        for r in doc3["runs"][0]["results"]
    }
    assert lines == {"TEST_COUNT_DECREASED": 2, "ASSERTION_DECREASED": 2}


def test_action_rejects_bad_sarif_targets_and_shell_metachars(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    root, shas = stale_repo
    event = ("pull_request", shas["main"], shas["pr_good"])
    for bad in (".", "no-such-dir/out.sarif"):
        code, outs, _, _, _ = run_action(root, tmp_path, event, sarif_file=bad)
        assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})

    marker = tmp_path / "pwned"
    code, outs, _, _, _ = run_action(root, tmp_path, event, base=f"$(touch {marker})")
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert not marker.exists()


def test_action_stops_commands_for_untrusted_output_and_isolates_python(
    tmp_path: Path,
) -> None:
    root = tmp_path / "inj"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    # ワークスペースに同名モジュールがあっても python -I で無視する。
    write(root, "json.py", "raise RuntimeError('hijacked')\n")
    write(root, "app.py", "x = 1\n")
    base = commit(root)
    write(root, "app.py", "x = 1  # " + "noqa ##[error]fake\n")
    head = commit(root)

    code, outs, _, out, _ = run_action(root, tmp_path, ("pull_request", base, head))
    assert (code, outs["exit-code"]) == (0, "0")
    match = re.search(r"^::stop-commands::([0-9a-f]{32})$", out, re.MULTILINE)
    assert match is not None
    token = match.group(1)
    assert f"\n::{token}::\n" in out


def test_action_shallow_clone_temp_dir_fallback_and_non_git_stderr(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    root, shas = stale_repo
    # 浅いクローン -> exit 2 + fetch-depth 案内
    clone = tmp_path / "shallow"
    git_run(tmp_path, "clone", "-q", "--depth=1", "--no-single-branch", root.as_uri(), str(clone))
    event = (
        "pull_request",
        git_run(clone, "rev-parse", "origin/main"),
        git_run(clone, "rev-parse", "HEAD"),
    )
    code, outs, _, out, _ = run_action(clone, tmp_path, event)
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert "fetch-depth: 0" in out

    # RUNNER_TEMP なし -> TMPDIR へフォールバック
    good_event = ("pull_request", shas["main"], shas["pr_good"])
    code, outs, _, _, _ = run_action(
        root, tmp_path, good_event, extra_env={"RUNNER_TEMP": None, "TMPDIR": str(tmp_path)}
    )
    assert (code, outs["exit-code"]) == (0, "0")
    assert outs["sarif-path"].startswith(str(tmp_path))

    # 一時ディレクトリが存在しない -> exit 2
    code, outs, _, out, _ = run_action(
        root, tmp_path, good_event, extra_env={"RUNNER_TEMP": str(tmp_path / "missing-tmp")}
    )
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert "temporary directory" in out

    # Stage 1-D Gotcha #5: Git リポジトリ外で base_ref があっても stderr に fatal ノイズを出さない。
    non_git = tmp_path / "not_a_repo"
    non_git.mkdir()
    code, outs, _, _, err = run_action(
        non_git, tmp_path, ("pull_request", "abc", "def"), base_ref="main"
    )
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert "not a git repository" not in err.lower()


# --- Stage 1-D Gotcha #5: exit 10 の区別と INT/TERM による stop-commands 解除 ---


def test_action_distinguishes_python_startup_failure_from_findings(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    """ImportError、SystemExit(1)、Python 自体の終了コード 1 で古い SARIF を公開しない。"""
    root, shas = stale_repo
    event = ("pull_request", shas["main"], shas["pr_good"])
    stale_sarif = tmp_path / "stale.sarif"
    stale_content = '{"version": "2.1.0", "runs": []}'
    stale_sarif.write_text(stale_content, encoding="utf-8")

    # 1. 参照解決の失敗
    code, outs, _, _, _ = run_action(
        root, tmp_path, event, base="nosuch", sarif_file=str(stale_sarif), fail_on_findings="false"
    )
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert stale_sarif.read_text(encoding="utf-8") == stale_content

    # 2. ImportError
    broken = tmp_path / "broken_src"
    pkg = broken / "src/agent_change_verifier"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "cli.py").write_text("raise ImportError('broken')\n", encoding="utf-8")
    code, outs, _, _, _ = run_action(
        root,
        tmp_path,
        event,
        source=broken,
        sarif_file=str(stale_sarif),
        fail_on_findings="false",
    )
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert stale_sarif.read_text(encoding="utf-8") == stale_content

    # 3. 読み込み時の SystemExit(1)
    exits = tmp_path / "exits_src"
    pkg2 = exits / "src/agent_change_verifier"
    pkg2.mkdir(parents=True)
    (pkg2 / "__init__.py").write_text("", encoding="utf-8")
    (pkg2 / "cli.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
    code, outs, _, _, _ = run_action(
        root,
        tmp_path,
        event,
        source=exits,
        sarif_file=str(stale_sarif),
        fail_on_findings="false",
    )
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert stale_sarif.read_text(encoding="utf-8") == stale_content

    # 4. Python 起動自体が終了コード 1 で失敗（-c 本体より前に落ちるケース）
    fake_py = tmp_path / "fake_python"
    fake_py.write_text(
        f'#!/bin/bash\ncase "$*" in *traceback*) exit 1;; esac\nexec {json.dumps(sys.executable)} "$@"\n',
        encoding="utf-8",
        newline="\n",
    )
    fake_py.chmod(0o755)
    code, outs, _, _, _ = run_action(
        root,
        tmp_path,
        event,
        python=str(fake_py),
        sarif_file=str(stale_sarif),
        fail_on_findings="false",
    )
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert stale_sarif.read_text(encoding="utf-8") == stale_content


def test_action_python_launch_failure_maps_to_exit_2_and_writes_output(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    """P2-1: Python が最初から起動しない場合も exit-code=2 と ::error を出して終了コード 2 にする。"""
    root, shas = stale_repo
    event = ("pull_request", shas["main"], shas["pr_good"])
    stale_sarif = tmp_path / "stale_launch.sarif"
    stale_sarif.write_text('{"version": "2.1.0", "runs": []}', encoding="utf-8")

    always_exit_1 = tmp_path / "exit1_python"
    always_exit_1.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8", newline="\n")
    always_exit_1.chmod(0o755)

    empty_python = tmp_path / "empty_python"
    empty_python.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8", newline="\n")
    empty_python.chmod(0o755)

    second_call_fails = tmp_path / "second_fail_python"
    marker = tmp_path / "called_once"
    second_call_fails.write_text(
        f"#!/bin/bash\n"
        f"if [ -f {json.dumps(str(marker))} ]; then exit 1; fi\n"
        f": > {json.dumps(str(marker))}\n"
        f'exec {json.dumps(sys.executable)} "$@"\n',
        encoding="utf-8",
        newline="\n",
    )
    second_call_fails.chmod(0o755)

    for bad_py in ("/nonexistent/acv-python", str(always_exit_1), str(empty_python)):
        for sarif_file in ("", str(stale_sarif)):
            for fail_on_findings in ("true", "false"):
                code, outs, _, out, _ = run_action(
                    root,
                    tmp_path,
                    event,
                    python=bad_py,
                    sarif_file=sarif_file,
                    fail_on_findings=fail_on_findings,
                )
                assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
                assert "Could not start Python" in out
    assert stale_sarif.read_text(encoding="utf-8") == '{"version": "2.1.0", "runs": []}'

    # 1回目の random（token）は成功し、2回目の random（既定 target の接尾辞）で失敗するケース。
    code, outs, _, out, _ = run_action(root, tmp_path, event, python=str(second_call_fails))
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert "Could not start Python" in out

    # fork PR の境界検査中に Python が起動失敗した場合も exit-code=2 を出力する。
    outside = tmp_path / "outside_ok.toml"
    outside.write_text(
        '[[criteria]]\nid = "c"\ndescription = "d"\nkind = "command"\ncommand = ["true"]\n',
        encoding="utf-8",
    )
    code, outs, _, out, _ = run_action(
        root,
        tmp_path,
        event,
        head_repo="evil/repo",
        python=str(always_exit_1),
        criteria=str(outside),
        run_commands="true",
    )
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert "Could not start Python" in out


def test_action_merges_python_stderr_into_stop_commands_block(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    """P2-6: 2>&1 により Python の stderr がすべて stop-commands 内の stdout へ統合される。"""
    root, shas = stale_repo
    good_event = ("pull_request", shas["main"], shas["pr_good"])

    # merge-base=false では base_diverged の案内が stderr に書かれる。
    code, outs, _, out, err = run_action(root, tmp_path, good_event, merge_base="false")
    assert (code, outs["exit-code"]) == (1, "1")
    assert err == ""
    match = re.search(r"^::stop-commands::([0-9a-f]{32})$", out, re.MULTILINE)
    assert match is not None
    token = match.group(1)
    start = match.end()
    end = out.index(f"\n::{token}::\n", start)
    stopped_body = out[start:end]
    assert "The base has commits that are not in the head" in stopped_body

    # 参照解決エラー（stderr 出力）も stop-commands 内に収まり、ステップの stderr は空になる。
    code, outs, _, out, err = run_action(root, tmp_path, good_event, base="nosuch-::error::fake")
    assert (code, outs) == (2, {"exit-code": "2", "sarif-path": ""})
    assert err == ""
    match = re.search(r"^::stop-commands::([0-9a-f]{32})$", out, re.MULTILINE)
    assert match is not None
    token = match.group(1)
    start = match.end()
    end = out.index(f"\n::{token}::\n", start)
    assert "Cannot resolve the ref" in out[start:end]


def test_action_exit_trap_resumes_stop_commands_on_early_abort(
    stale_repo: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    """P2-6: stop-commands 直後に set -e で途中終了しても EXIT trap が ::<token>:: を出力する。"""
    root, shas = stale_repo
    action = load_action()
    step = action["runs"]["steps"][1]
    script: str = step["run"]
    assert script.count("status=0\n") == 1
    aborted_script = script.replace("status=0\n", "false\nstatus=0\n", 1)

    event = ("pull_request", shas["main"], shas["pr_good"])
    env = build_action_env(action, event)
    out_file = tmp_path / "exit_trap_output"
    out_file.write_text("", encoding="utf-8")
    full_env = {
        "PATH": os.environ["PATH"],
        "GITHUB_OUTPUT": str(out_file),
        "RUNNER_TEMP": str(tmp_path),
        **env,
    }
    proc = subprocess.run(
        [BASH, "--noprofile", "--norc", "-eo", "pipefail", "-c", aborted_script],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
        env=full_env,
    )
    assert proc.returncode != 0
    match = re.search(r"^::stop-commands::([0-9a-f]{32})$", proc.stdout, re.MULTILINE)
    assert match is not None, proc.stdout
    token = match.group(1)
    assert proc.stdout.count(f"\n::{token}::\n") == 1, proc.stdout


@pytest.mark.parametrize(
    ("sig", "expected_code"),
    [(signal.SIGINT, 130), (signal.SIGTERM, 143)],
)
def test_action_resumes_stop_commands_on_int_and_term(
    stale_repo: tuple[Path, dict[str, str]],
    tmp_path: Path,
    sig: signal.Signals,
    expected_code: int,
) -> None:
    """SIGINT / SIGTERM でキャンセルされても ::<token>:: を必ず出力して終了する。"""
    root, shas = stale_repo
    ready = tmp_path / f"ready-{sig.name}"
    criteria = tmp_path / f"sleep-{sig.name}.toml"
    script = (
        f"from pathlib import Path; import time; "
        f"Path({str(ready)!r}).write_text('1'); time.sleep(10)"
    )
    criteria.write_text(
        f'[[criteria]]\nid = "wait"\ndescription = "wait"\nkind = "command"\n'
        f'command = [{json.dumps(sys.executable)}, "-c", {json.dumps(script)}]\n',
        encoding="utf-8",
    )
    action = load_action()
    step = action["runs"]["steps"][1]
    event = ("pull_request", shas["main"], shas["pr_good"])
    env = build_action_env(
        action,
        event,
        overrides={"criteria": str(criteria), "run_commands": "true"},
    )
    out_file = tmp_path / f"out-{sig.name}"
    out_file.write_text("", encoding="utf-8")
    full_env = {
        "PATH": os.environ["PATH"],
        "GITHUB_OUTPUT": str(out_file),
        "RUNNER_TEMP": str(tmp_path),
        **env,
    }
    if sys.platform == "win32":
        # Windows には os.killpg がないため、Git Bash 内で自身へ INT/TERM を送って trap を検証する。
        script: str = step["run"]
        assert script.count("status=0\n") == 1
        sig_name = sig.name.removeprefix("SIG")
        signaled_script = script.replace("status=0\n", f"kill -s {sig_name} $$\nstatus=0\n", 1)
        completed = subprocess.run(
            [BASH, "--noprofile", "--norc", "-eo", "pipefail", "-c", signaled_script],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
            env=full_env,
        )
        returncode, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
    else:
        proc = subprocess.Popen(
            [BASH, "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=full_env,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 10
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert ready.exists()
            os.killpg(proc.pid, sig)
            stdout, stderr = proc.communicate(timeout=5)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
        returncode = proc.returncode
    assert returncode == expected_code, stderr
    match = re.search(r"^::stop-commands::([0-9a-f]{32})$", stdout, re.MULTILINE)
    assert match is not None, stdout
    token = match.group(1)
    assert stdout.count(f"\n::{token}::\n") == 1, stdout


@pytest.mark.parametrize(
    ("cygpath_script", "lang", "expected_msg"),
    [
        ("#!/bin/sh\nexit 1\n", "en", "could not resolve the temporary directory path"),
        ("#!/bin/sh\nexit 1\n", "ja", "一時ディレクトリのパスを変換できませんでした"),
        ("#!/bin/sh\nexit 0\n", "en", "could not resolve the temporary directory path"),
        ("#!/bin/sh\nexit 0\n", "ja", "一時ディレクトリのパスを変換できませんでした"),
    ],
)
def test_action_cygpath_failure_or_empty_output_exits_2_with_output(
    stale_repo: tuple[Path, dict[str, str]],
    tmp_path: Path,
    cygpath_script: str,
    lang: str,
    expected_msg: str,
) -> None:
    """P2-1: cygpath -w の失敗・空出力でも set -e で途中終了せず ::error:: と exit-code=2 を出力する。"""
    root, shas = stale_repo
    fake_bin = tmp_path / "fake_cygpath_bin"
    fake_bin.mkdir()
    fake_cygpath = fake_bin / "cygpath"
    fake_cygpath.write_text(cygpath_script, encoding="utf-8", newline="\n")
    fake_cygpath.chmod(0o755)

    good_event = ("pull_request", shas["main"], shas["pr_good"])
    code, outputs, _, out, _ = run_action(
        root,
        tmp_path,
        good_event,
        extra_env={"PATH": os.pathsep.join([str(fake_bin), os.environ["PATH"]])},
        lang=lang,
    )
    assert code == 2, out
    assert outputs == {"exit-code": "2", "sarif-path": ""}
    assert f"::error title=agent-change-verifier::{expected_msg}" in out
