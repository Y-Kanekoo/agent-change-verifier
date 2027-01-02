"""TOML の受け入れ条件を検証・評価する。"""

import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PureWindowsPath

from .catalog import DEFAULT_LANG, ERRORS, UI, Lang, render, validate_lang
from .models import CriterionResult, Severity, Status
from .repository import Comparison, VerificationError, printable, safe_path
from .rules import is_test

RESERVED_NAME = "Windows の予約名を含むため、command 用のファイルを書き出せません"
# Windows は、どのフォルダーでもこれらの名前を装置として開く。上付き数字の COM¹ なども同じ。
DEVICE_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
    + [f"{port}{number}" for port in ("COM", "LPT") for number in "123456789¹²³"]
)


@dataclass(frozen=True)
class Criterion:
    id: str
    description: str
    kind: str
    severity: Severity
    path: str = ""
    pattern: str = ""
    command: tuple[str, ...] = ()
    timeout: float = 30


def required_string(data: dict[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise VerificationError(ERRORS["criterion_required_string"], key=key)
    return value


def load(path: Path) -> list[Criterion]:
    try:
        with path.open("rb") as stream:
            data: dict[str, object] = tomllib.load(stream)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise VerificationError(ERRORS["criterion_toml_unreadable"]) from error
    rows = data.get("criteria")
    if not isinstance(rows, list) or not rows:
        raise VerificationError(ERRORS["criterion_missing_entries"])
    conditions: list[Criterion] = []
    ids: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise VerificationError(ERRORS["criterion_not_table"])
        identifier = required_string(row, "id")
        description = required_string(row, "description")
        kind = required_string(row, "kind")
        if identifier in ids:
            raise VerificationError(ERRORS["criterion_duplicate_id"], id=identifier)
        ids.add(identifier)
        severity = row.get("severity", "error")
        if severity not in ("error", "warning"):
            raise VerificationError(ERRORS["criterion_bad_severity"])
        level: Severity = "warning" if severity == "warning" else "error"
        target, pattern = "", ""
        command: tuple[str, ...] = ()
        timeout = 30.0
        if kind in {"file_exists", "file_contains", "test_added_for"}:
            target = required_string(row, "path")
            if not safe_path(target):
                raise VerificationError(ERRORS["criterion_unsafe_path"])
        if kind in {"diff_touches", "diff_not_touches", "file_contains"}:
            pattern = required_string(row, "pattern")
            if kind == "file_contains":
                try:
                    re.compile(pattern)
                except re.error as error:
                    raise VerificationError(ERRORS["criterion_bad_regex"]) from error
        if kind == "command":
            argv = row.get("command")
            if (
                not isinstance(argv, list)
                or not argv
                or not all(isinstance(v, str) and v for v in argv)
            ):
                raise VerificationError(ERRORS["criterion_bad_command"])
            command = tuple(str(value) for value in argv)
            seconds = row.get("timeout", 30)
            if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
                raise VerificationError(ERRORS["criterion_bad_timeout"])
            timeout = float(seconds)
            if not math.isfinite(timeout) or timeout <= 0:
                raise VerificationError(ERRORS["criterion_bad_timeout"])
        elif kind not in {
            "file_exists",
            "file_contains",
            "diff_touches",
            "diff_not_touches",
            "test_added_for",
        }:
            raise VerificationError(ERRORS["criterion_unknown_kind"], kind=kind)
        conditions.append(
            Criterion(identifier, description, kind, level, target, pattern, command, timeout)
        )
    return conditions


def is_device_name(name: str) -> bool:
    """Windows で装置を指す名前を含むか。拡張子、ストリーム名、末尾の空白は無視される。"""
    stems = (part.split(".", 1)[0].split(":", 1)[0].rstrip(" ") for part in name.split("/"))
    return any(stem.upper() in DEVICE_NAMES for stem in stems)


DEFAULT_SYSTEM_ROOT = PureWindowsPath(r"C:\Windows")


def _is_valid_system_root(raw_root: str) -> bool:
    """UNC パスや前後空白・相対パスを拒否し、ドライブ文字付きの絶対パスだけを許可する。"""
    if not raw_root or raw_root != raw_root.strip() or raw_root.startswith(("\\\\", "//")):
        return False
    root = PureWindowsPath(raw_root)
    return (
        root.is_absolute()
        and len(root.drive) == 2
        and root.drive[0].isascii()
        and root.drive[0].isalpha()
        and root.drive[1] == ":"
        and ".." not in root.parts
    )


def _resolve_taskkill_executable() -> str:
    """Windows の taskkill.exe の絶対パスを返す（作業ディレクトリからの偽バイナリ起動を防ぐ）。"""
    raw_root = os.environ.get("SystemRoot") or os.environ.get("SYSTEMROOT") or ""
    root = PureWindowsPath(raw_root) if _is_valid_system_root(raw_root) else DEFAULT_SYSTEM_ROOT
    return str(root / "System32" / "taskkill.exe")


def stop_tree(process: subprocess.Popen[bytes]) -> None:
    """起動したプロセスを、その子プロセスごと止める。すでに終了していれば何もしない。"""
    if sys.platform == "win32":
        try:
            # 標準出力は検査結果だけにするため、taskkill の出力は捨てる。
            subprocess.run(
                [_resolve_taskkill_executable(), "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except OSError:
            pass
        try:
            # taskkill が使えない場合の代わり。
            process.kill()
        except OSError:
            pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            # 時間切れの直後に終了した。macOS では、回収前だと PermissionError になる。
            pass


def run_command(
    condition: Criterion, comparison: Comparison, *, lang: Lang = DEFAULT_LANG
) -> tuple[bool, str]:
    resolved = validate_lang(lang)
    if sys.platform == "win32":
        # 書き込むと装置への出力や停止になるため、1件も書き出さないうちに止める。
        for name in comparison.files:
            if is_device_name(name):
                raise VerificationError(ERRORS["reserved_name"], path=printable(name))
    # コピー先もリポジトリ内に限定し、終了時に削除する。
    with tempfile.TemporaryDirectory(prefix=".acv-command-", dir=comparison.root) as directory:
        root = Path(directory)
        for name, content in comparison.files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        try:
            process = subprocess.Popen(
                condition.command,
                cwd=root,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError:
            return False, UI["command_start_failed"].get(resolved)
        with process:
            try:
                output, _ = process.communicate(timeout=condition.timeout)
            except subprocess.TimeoutExpired:
                stop_tree(process)
                process.communicate()
                return False, render(UI["command_timeout"], resolved, seconds=condition.timeout)
            detail = output.decode("utf-8", errors="replace")[-4000:].strip()
            summary = render(UI["command_exit_code"], resolved, code=process.returncode)
            return process.returncode == 0, summary + (f"\n{detail}" if detail else "")


def evaluate(
    conditions: list[Criterion],
    comparison: Comparison,
    run: bool,
    *,
    lang: Lang = DEFAULT_LANG,
) -> list[CriterionResult]:
    resolved = validate_lang(lang)
    results: list[CriterionResult] = []
    paths = [change.path for change in comparison.changes]
    tests_changed = any(
        is_test(change.path) and not change.deleted for change in comparison.changes
    )
    for condition in conditions:
        status: Status = "passed"
        passed = True
        evidence = ""
        matched_paths: tuple[str, ...] = ()
        if condition.kind == "command":
            if not run:
                status, evidence = "not_run", UI["criterion_not_run"].get(resolved)
            else:
                passed, evidence = run_command(condition, comparison, lang=resolved)
        elif condition.kind in {"file_exists", "file_contains"}:
            content = comparison.files.get(condition.path)
            passed = content is not None
            if condition.kind == "file_contains":
                passed = (
                    content is not None
                    and re.search(
                        condition.pattern, content.decode("utf-8", errors="replace"), re.MULTILINE
                    )
                    is not None
                )
            matched_paths = (condition.path,)
            evidence = (
                render(
                    UI["evidence_file_pattern"],
                    resolved,
                    path=condition.path,
                    pattern=condition.pattern,
                )
                if condition.pattern
                else render(UI["evidence_file_target"], resolved, path=condition.path)
            )
        elif condition.kind in {"diff_touches", "diff_not_touches"}:
            matches = [path for path in paths if fnmatchcase(path, condition.pattern)]
            passed = bool(matches) if condition.kind == "diff_touches" else not matches
            matched_paths = tuple(matches)
            joined = ", ".join(matches) or UI["none"].get(resolved)
            evidence = render(
                UI["evidence_diff_glob"], resolved, pattern=condition.pattern, matches=joined
            )
        elif condition.kind == "test_added_for":
            matches = [path for path in paths if fnmatchcase(path, condition.path)]
            triggered = bool(matches)
            passed = not triggered or tests_changed
            matched_paths = tuple(matches)
            evidence = render(
                UI["evidence_test_added_for"],
                resolved,
                triggered=UI["yes"] if triggered else UI["no"],
                tests_changed=UI["yes"] if tests_changed else UI["no"],
            )
        if not passed:
            status = "failed"
        results.append(
            CriterionResult(
                condition.id,
                condition.description,
                condition.kind,
                status,
                evidence,
                condition.severity,
                matched_paths,
            )
        )
    return results
