"""GitHub Code Scanning などへ渡す SARIF 2.1.0 への変換。"""

import difflib
import hashlib
import re
import tomllib
from collections.abc import Sequence
from urllib.parse import quote

from . import REPOSITORY_URI, TOOL_NAME, __version__
from .catalog import CATALOG, DEFAULT_LANG, NOTIFICATIONS, UI, Lang, render, validate_lang
from .models import CriterionResult, Finding
from .output import clean_mapping, valid
from .repository import Change, Comparison

SCHEMA_URI = "https://json.schemastore.org/sarif-2.1.0.json"
BEFORE_RULES = frozenset({"TEST_FILE_DELETED", "TEST_COUNT_DECREASED", "ASSERTION_DECREASED"})
RULE_IDS = tuple(CATALOG)
NOTIFICATION_IDS = tuple(NOTIFICATIONS)
ID_LINE = re.compile(r"""\s*(?:id|"id"|'id')\s*=""")


def id_lines(text: str, ids: Sequence[str]) -> dict[str, int]:
    """条件の id がある行。候補の行までを TOML として解析し、複数行文字列や別テーブルを除く。"""
    found: dict[str, int] = {}
    lines = text.split("\n")
    for number, line in enumerate(lines, 1):
        if not ID_LINE.match(line):
            continue
        try:
            rows = tomllib.loads("\n".join(lines[:number]) + "\n").get("criteria")
        except tomllib.TOMLDecodeError:
            continue
        if (
            not isinstance(rows, list)
            or not rows
            or len(rows) > len(ids)
            or not isinstance(rows[-1], dict)
            or rows[-1].get("id") != ids[len(rows) - 1]
        ):
            continue
        # 直前の行までですでに同じ条件に id が入っていれば、後続の [extra] テーブル等の id である。
        try:
            prev_rows = tomllib.loads("\n".join(lines[: number - 1]) + "\n").get("criteria")
        except tomllib.TOMLDecodeError:
            prev_rows = None
        if (
            isinstance(prev_rows, list)
            and len(prev_rows) == len(rows)
            and isinstance(prev_rows[-1], dict)
            and "id" in prev_rows[-1]
        ):
            continue
        found.setdefault(ids[len(rows) - 1], number)
    return found


def uri(name: str) -> str:
    """リポジトリルート基準の POSIX 相対パスをパーセント符号化する。"""
    try:
        raw = name.encode("utf-8", errors="surrogateescape")
    except UnicodeEncodeError:
        raw = valid(name).encode("utf-8")
    return quote(raw, safe="/")


def first_change(change: Change) -> int:
    """比較先で最初に変更が現れる行番号（1始まり）。空ファイルなら 1。"""
    before, after = change.before.splitlines(), change.after.splitlines()
    matcher = difflib.SequenceMatcher(a=before, b=after, autojunk=False)
    for tag, _, _, start, _ in matcher.get_opcodes():
        if tag != "equal":
            return min(start + 1, max(len(after), 1))
    return 1


def region(comparison: Comparison, file: str, line: int) -> dict[str, int]:
    """行全体を UTF-16 コード単位の範囲として返す。"""
    raw_lines = comparison.files.get(file, b"").decode("utf-8", errors="replace").splitlines()
    target = line if 1 <= line <= len(raw_lines) else 1
    text = valid(raw_lines[target - 1]) if raw_lines else ""
    return {
        "startLine": target,
        "startColumn": 1,
        "endLine": target,
        "endColumn": len(text.encode("utf-16-le")) // 2 + 1,
    }


def fingerprint(*parts: str) -> dict[str, str]:
    """存在しないファイルや同一行の複数条件向けに決定論的な fingerprint を作る。"""
    joined = "\0".join(parts)
    try:
        raw = joined.encode("utf-8", errors="surrogateescape")
    except UnicodeEncodeError:
        raw = valid(joined).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()[:16]
    return {"primaryLocationLineHash": f"{digest}:1"}


def _rule_descriptor(rule_id: str, lang: Lang) -> dict[str, object]:
    rule = CATALOG[rule_id]
    help_uri = f"{REPOSITORY_URI}#readme"
    short = rule.message.get(lang)
    detail = rule.detail.get(lang)
    footer = render(UI["sarif_help_footer"], lang, uri=help_uri)
    return {
        "id": rule_id,
        "name": rule.name,
        "shortDescription": {"text": short},
        "fullDescription": {"text": detail},
        "help": {"text": f"{short}\n{detail}\n{footer}"},
        "helpUri": help_uri,
        "defaultConfiguration": {"level": rule.severity},
    }


def _notification_descriptor(notice_id: str, lang: Lang) -> dict[str, object]:
    notice = NOTIFICATIONS[notice_id]
    help_uri = f"{REPOSITORY_URI}#readme"
    short = notice.summary.get(lang)
    detail = notice.detail.get(lang)
    footer = render(UI["sarif_help_footer"], lang, uri=help_uri)
    return {
        "id": notice_id,
        "name": notice.name,
        "shortDescription": {"text": short},
        "fullDescription": {"text": detail},
        "help": {"text": f"{short}\n{detail}\n{footer}"},
        "helpUri": help_uri,
        "defaultConfiguration": {"level": notice.level},
    }


def to_sarif(
    comparison: Comparison,
    findings: list[Finding],
    results: list[CriterionResult],
    criteria: str | None = None,
    lines: dict[str, int] | None = None,
    *,
    lang: Lang = DEFAULT_LANG,
) -> dict[str, object]:
    """検証結果を SARIF 2.1.0 ドキュメントへ変換する。"""
    resolved = validate_lang(lang)
    changes = {change.path: change for change in comparison.changes}
    sarif_results: list[dict[str, object]] = []
    notifications: list[dict[str, object]] = []

    def add_result(
        rule_id: str,
        level: str,
        file: str,
        line: int,
        message: str,
        key: tuple[str, ...] | None = None,
        properties: dict[str, object] | None = None,
    ) -> None:
        row: dict[str, object] = {
            "ruleId": rule_id,
            "ruleIndex": RULE_IDS.index(rule_id),
            "level": level,
            "message": {"text": message},
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {
                            "uri": uri(file),
                            "uriBaseId": "%SRCROOT%",
                        },
                        "region": region(comparison, file, line),
                    }
                }
            ],
        }
        if key is not None:
            row["partialFingerprints"] = fingerprint(rule_id, *key)
        if properties is not None:
            row["properties"] = properties
        sarif_results.append(row)

    for finding in findings:
        gone = finding.file not in comparison.files
        is_before = finding.rule_id in BEFORE_RULES
        properties: dict[str, object] | None = {"baseLine": finding.line} if is_before else None
        if gone:
            line = 1
        elif is_before:
            change = changes.get(finding.file)
            line = first_change(change) if change is not None else 1
        else:
            line = finding.line
        add_result(
            finding.rule_id,
            finding.severity,
            finding.file,
            line,
            f"{finding.message}\n{finding.evidence}",
            (finding.file, finding.evidence) if gone else None,
            properties,
        )

    for result in results:
        text = f"{result.id}: {result.description}\n{result.evidence}"
        if result.status == "failed" and criteria is not None:
            found_line = (lines or {}).get(result.id)
            add_result(
                "CRITERION_FAILED",
                result.severity,
                criteria,
                found_line or 1,
                text,
                None if found_line and criteria in comparison.files else (result.id,),
            )
        elif result.status == "failed" and result.paths:
            add_result(
                "CRITERION_FAILED",
                result.severity,
                result.paths[0],
                1,
                text,
                (result.id,),
            )
        elif result.status != "passed":
            kind = "CRITERION_FAILED" if result.status == "failed" else "CRITERION_NOT_RUN"
            notifications.append(
                {
                    "descriptor": {"id": kind, "index": NOTIFICATION_IDS.index(kind)},
                    "level": result.severity if result.status == "failed" else "note",
                    "message": {"text": text},
                }
            )

    return clean_mapping(
        {
            "$schema": SCHEMA_URI,
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {
                        "driver": {
                            "name": TOOL_NAME,
                            "version": __version__,
                            "informationUri": REPOSITORY_URI,
                            "language": resolved,
                            "rules": [_rule_descriptor(rule_id, resolved) for rule_id in RULE_IDS],
                            "notifications": [
                                _notification_descriptor(notice_id, resolved)
                                for notice_id in NOTIFICATION_IDS
                            ],
                        }
                    },
                    "originalUriBaseIds": {
                        "%SRCROOT%": {
                            "description": {"text": UI["srcroot_description"].get(resolved)}
                        }
                    },
                    "automationDetails": {"id": f"{TOOL_NAME}/"},
                    "language": resolved,
                    "columnKind": "utf16CodeUnits",
                    "invocations": [
                        {
                            "executionSuccessful": True,
                            "toolExecutionNotifications": notifications,
                        }
                    ],
                    "results": sarif_results,
                }
            ],
        }
    )
