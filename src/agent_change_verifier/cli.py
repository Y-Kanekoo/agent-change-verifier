"""日英テキスト・JSON・SARIF 2.1.0 を出力する CLI。"""

import argparse
import logging
import os
import secrets
import stat
import sys
from dataclasses import asdict
from pathlib import Path
from typing import NoReturn

from . import __version__
from .catalog import DEFAULT_LANG, ERRORS, LANGS, UI, Lang, render, validate_lang
from .criteria import evaluate, load
from .output import (
    dump,
    escape_unencodable_output,
    is_utf8_stream,
    log_text,
    one_line,
    valid,
    write,
)
from .repository import VerificationError, compare
from .rules import inspect
from .sarif import id_lines, to_sarif


def requested_lang(argv: list[str] | None) -> Lang:
    """ヘルプや引数エラーにも言語を反映するため、本体の解析より先に --lang だけを読む。"""
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--lang", nargs="?")
    value = parser.parse_known_args(argv)[0].lang
    return next((lang for lang in LANGS if lang == value), DEFAULT_LANG)


def make_parser_class(lang: Lang) -> type[argparse.ArgumentParser]:
    """指定言語で引数エラーを報告する ArgumentParser サブクラスを返す。"""
    resolved = validate_lang(lang)

    class LocalizedParser(argparse.ArgumentParser):
        def error(self, message: str) -> NoReturn:
            if resolved == "ja":
                text = UI["arg_error_ja"].ja + "\n"
            else:
                text = (
                    log_text(render(UI["input_error"], resolved, reason=one_line(message))) + "\n"
                )
            write(text, sys.stderr)
            self.exit(2)

    return LocalizedParser


def _check_sarif_target(path: Path) -> None:
    """既存の出力先がある場合は通常ファイル（または通常ファイルへのリンク）だけを許可する。"""
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        raise VerificationError(ERRORS["bad_sarif_path"])


def check_sarif_output(raw: str) -> Path:
    """コマンド条件を実行する前に、書けない出力先を拒否する。"""
    if not raw or raw.endswith(("/", "\\")):
        raise VerificationError(ERRORS["bad_sarif_path"])
    path = Path(raw)
    if not path.name or not path.parent.is_dir():
        raise VerificationError(ERRORS["bad_sarif_path"])
    _check_sarif_target(path)
    probe = path.with_name(f".acv-{secrets.token_hex(8)}.tmp")
    stream = probe.open("x", encoding="utf-8")
    try:
        stream.close()
    finally:
        probe.unlink(missing_ok=True)
    return path


def write_atomic(path: Path, text: str) -> None:
    """同じディレクトリに一時ファイルを作り、os.replace で置き換える。"""
    temporary = path.with_name(f".acv-{secrets.token_hex(8)}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        _check_sarif_target(path)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    with escape_unencodable_output():
        try:
            return run(argv)
        except Exception:
            # Python の既定の終了コード 1 では「検出あり」と区別できない。
            lang = requested_lang(argv)
            logging.getLogger(__name__).exception(UI["unexpected_error"].get(lang))
            return 2


def run(argv: list[str] | None) -> int:
    help_lang = requested_lang(argv)
    parser_cls = make_parser_class(help_lang)
    parser = parser_cls(
        prog="acv",
        description=UI["help_description"].get(help_lang),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"acv {__version__}",
        help=UI["help_version"].get(help_lang),
    )
    parser.add_argument(
        "--lang",
        choices=LANGS,
        default=DEFAULT_LANG,
        help=UI["help_lang"].get(help_lang),
    )
    subparsers = parser.add_subparsers(dest="action", required=True)
    check = subparsers.add_parser(
        "check",
        help=UI["help_check"].get(help_lang),
        description=UI["help_check"].get(help_lang),
    )
    check.add_argument(
        "--lang",
        choices=LANGS,
        default=argparse.SUPPRESS,
        help=UI["help_check_lang"].get(help_lang),
    )
    check.add_argument("--base", required=True, help=UI["help_base"].get(help_lang))
    check.add_argument("--head", help=UI["help_head"].get(help_lang))
    check.add_argument(
        "--merge-base", action="store_true", help=UI["help_merge_base"].get(help_lang)
    )
    check.add_argument("--criteria", type=Path, help=UI["help_criteria"].get(help_lang))
    check.add_argument(
        "--run-commands", action="store_true", help=UI["help_run_commands"].get(help_lang)
    )
    check.add_argument(
        "--format",
        choices=("text", "json", "sarif"),
        default="text",
        help=UI["help_format"].get(help_lang),
    )
    check.add_argument(
        "--fail-on",
        choices=("error", "warning"),
        default="error",
        help=UI["help_fail_on"].get(help_lang),
    )
    check.add_argument("--sarif-file", help=UI["help_sarif_file"].get(help_lang))
    args = parser.parse_args(argv)
    lang = validate_lang(args.lang)
    ascii_json = not is_utf8_stream(sys.stdout)
    try:
        target = check_sarif_output(args.sarif_file) if args.sarif_file is not None else None
        conditions = load(args.criteria) if args.criteria else []
        comparison = compare(Path.cwd(), args.base, args.head, use_merge_base=args.merge_base)
        findings = inspect(comparison.changes, lang=lang)
        results = evaluate(conditions, comparison, args.run_commands, lang=lang)
        sarif_doc: dict[str, object] | None = None
        if args.format == "sarif" or target is not None:
            inside: str | None = None
            criteria_lines: dict[str, int] = {}
            if args.criteria:
                source = args.criteria.resolve()
                root = comparison.root.resolve()
                if source.is_relative_to(root):
                    inside = source.relative_to(root).as_posix()
                    criteria_lines = id_lines(
                        source.read_text(encoding="utf-8"),
                        [condition.id for condition in conditions],
                    )
            sarif_doc = to_sarif(comparison, findings, results, inside, criteria_lines, lang=lang)
        levels = {"error", "warning"} if args.fail_on == "warning" else {"error"}
        failed = any(finding.severity in levels for finding in findings) or any(
            result.status == "failed" and result.severity in levels for result in results
        )
        commands_not_run = sum(result.status == "not_run" for result in results)
        hint = ""
        if args.format == "sarif":
            assert sarif_doc is not None
            body = dump(sarif_doc, ascii_only=True) + "\n"
        elif args.format == "json":
            payload = {
                "passed": not failed,
                "fail_on": args.fail_on,
                "comparison": {
                    "base": comparison.base,
                    "head": comparison.head,
                    "merge_base": comparison.merge_base,
                    "base_diverged": comparison.base_diverged,
                },
                "changed_files": [change.path for change in comparison.changes],
                "renamed_files": [{"from": old, "to": new} for old, new in comparison.renames],
                "findings": [asdict(finding) for finding in findings],
                "criteria": [
                    {key: value for key, value in asdict(result).items() if key != "paths"}
                    for result in results
                ],
                "commands_not_run": commands_not_run,
            }
            body = dump(payload, ascii_only=ascii_json) + "\n"
        else:
            if comparison.base_diverged:
                hint = log_text(UI["note_base_diverged"].get(lang)) + "\n"
            verdict = UI["verdict_failed"] if failed else UI["verdict_passed"]
            rows = [
                render(UI["summary_line"], lang, verdict=verdict, count=len(comparison.changes))
            ]
            for old, new in comparison.renames:
                rows.append(render(UI["moved_line"], lang, old=one_line(old), new=one_line(new)))
            for finding in findings:
                rows.append(
                    f"[{finding.severity}] {finding.rule_id} "
                    f"{one_line(finding.file)}:{finding.line} {finding.message}"
                )
                rows.append(render(UI["evidence_line"], lang, evidence=one_line(finding.evidence)))
            for result in results:
                status_text = UI[f"status_{result.status}"]
                rows.append(
                    render(
                        UI["criterion_line"],
                        lang,
                        status=status_text,
                        id=one_line(result.id),
                        description=one_line(result.description),
                    )
                )
                evidence = (
                    valid(result.evidence)
                    if result.kind == "command"
                    else one_line(result.evidence)
                )
                rows.append(render(UI["evidence_line"], lang, evidence=evidence))
            if commands_not_run:
                rows.append(UI["note_commands_not_run"].get(lang))
            body = log_text("\n".join(rows)) + "\n"
        if target is not None:
            assert sarif_doc is not None
            write_atomic(target, dump(sarif_doc, ascii_only=True, actions_safe=False) + "\n")
    except (VerificationError, OSError) as error:
        message = (
            error.localized(lang)
            if isinstance(error, VerificationError)
            else UI["os_error"].get(lang)
        )
        if args.format == "json":
            write(
                dump({"passed": False, "error": message}, ascii_only=ascii_json, indent=None) + "\n"
            )
        else:
            write(
                log_text(render(UI["input_error"], lang, reason=one_line(message))) + "\n",
                sys.stderr,
            )
        return 2
    if hint:
        write(hint, sys.stderr)
    write(body)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
