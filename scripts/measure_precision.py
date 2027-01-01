"""固定した PR の一覧を検査し、検出と所要時間を JSON に記録する（G1 の計測用）。

使い方: python scripts/measure_precision.py 一覧.json 取得先 結果.json [--python PATH]

一覧は `repo`・`pr`・`base`・`head`（SHA）を持つオブジェクトの配列。取得先には、各リポジトリを
`所有者__名前` のディレクトリで用意しておく。対象のコードは実行しない。
`--python` に別の版を入れた環境の Python を渡すと、同じ一覧で修正前後を比べられる。

終了コード: 0＝全件を検査した、1＝検査できなかった件がある（結果の `error` に理由）、2＝引数の誤り。
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
# acv が検査を終えたときの終了コード（2 は acv 自身が報告したエラー）。
EXPECTED_EXITS = (0, 1, 2)


def repository_path(root: Path, repo: str) -> Path:
    """取得先の中のディレクトリを返す。外を指す名前とリンクは ValueError にする。"""
    if not REPO.fullmatch(repo) or {".", ".."} & set(repo.split("/")):
        raise ValueError(f"repo は「所有者/名前」で指定してください: {repo!r}")
    path = root / repo.replace("/", "__")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"repo が取得先の外を指しています: {repo!r}")
    return path


def is_case(value: object) -> bool:
    return isinstance(value, dict) and all(
        isinstance(value.get(key), str) for key in ("repo", "base", "head")
    )


def load_corpus(path: Path, root: Path) -> list[dict[str, Any]]:
    """一覧を読み、1件も検査しないうちに全件の形式を確かめる。"""
    corpus = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(corpus, list) or not all(is_case(case) for case in corpus):
        raise ValueError("repo・base・head を文字列で持つオブジェクトの配列で指定してください")
    for case in corpus:
        repository_path(root, case["repo"])
    return corpus


def parse_report(stdout: bytes) -> dict[str, Any] | None:
    """acv の JSON 出力を読む。想定した形でなければ None を返す。"""
    try:
        report = json.loads(stdout)
    except ValueError:
        return None
    if (
        isinstance(report, dict)
        and isinstance(report.get("comparison") or {}, dict)
        and isinstance(report.get("changed_files", []), list)
        and isinstance(report.get("findings", []), list)
    ):
        return report
    return None


def measure(python: str, root: Path, case: dict[str, Any]) -> dict[str, Any]:
    command = [python, "-I", "-X", "utf8", "-m", "agent_change_verifier", "check", "--merge-base"]
    command += [f"--base={case['base']}", f"--head={case['head']}", "--format", "json"]
    started = time.perf_counter()
    exit_code: int | None = None
    report: dict[str, Any] | None = None
    try:
        result = subprocess.run(
            command, cwd=repository_path(root, case["repo"]), capture_output=True, check=False
        )
    except (OSError, ValueError) as error:
        # リポジトリや Python がなくても、残りの計測を続ける。
        message = f"起動できません: {error}"
    else:
        exit_code = result.returncode
        report = parse_report(result.stdout)
        message = result.stderr.decode(errors="replace") or "出力が acv の JSON ではありません"
    seconds = round(time.perf_counter() - started, 2)
    if report is None:
        report = {"error": message}
    return {
        **case,
        "exit": exit_code,
        "seconds": seconds,
        "merge_base": (report.get("comparison") or {}).get("base"),
        "changed": len(report.get("changed_files", [])),
        "findings": report.get("findings", []),
        "error": report.get("error"),
    }


def summarize(rows: list[dict[str, Any]]) -> str:
    """想定外の終了コードと、起動できなかった件（None）も省かずに数える。"""
    counts = Counter(row["exit"] for row in rows)
    exits = {code: counts.pop(code, 0) for code in EXPECTED_EXITS} | dict(counts)
    findings = sum(len(row["findings"]) for row in rows)
    slowest = max((row["seconds"] for row in rows), default=0)
    return f"{len(rows)} 件 / 終了コード {exits} / 検出 {findings} 件 / 最長 {slowest} 秒"


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("1 以上で指定してください")
    return number


def is_writable(output: Path) -> bool:
    target = output if output.exists() else output.parent
    return output.parent.is_dir() and not output.is_dir() and os.access(target, os.W_OK)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="固定した PR の一覧で検出を計測する")
    parser.add_argument("corpus", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--jobs", type=positive_int, default=max(1, (os.cpu_count() or 2) - 4))
    args = parser.parse_args(argv)
    # 長い計測の後で失敗しないよう、書き込み先は先に確かめる。
    if not is_writable(args.output):
        parser.error(f"結果を書き込めません: {args.output}")
    try:
        corpus = load_corpus(args.corpus, args.root)
    except (OSError, ValueError) as error:
        parser.error(f"一覧を読めません: {error}")
    with ThreadPoolExecutor(args.jobs) as executor:
        rows = list(executor.map(lambda case: measure(args.python, args.root, case), corpus))
    args.output.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(summarize(rows))
    failed = [row for row in rows if row["exit"] not in EXPECTED_EXITS or row["error"]]
    for row in failed:
        print(f"検査できません: {row['repo']} {row['head']}: {row['error']}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
