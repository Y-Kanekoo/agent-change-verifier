"""固定した PR の一覧を検査し、検出と所要時間を JSON に記録する（G1 の計測用）。

使い方: python scripts/measure_precision.py 一覧.json 取得先 結果.json [--python PATH]

一覧は `repo`・`pr`・`base`・`head`（SHA）を持つオブジェクトの配列。取得先には、各リポジトリを
`所有者__名前` のディレクトリで用意しておく。対象のコードは実行しない。
`--python` に別の版を入れた環境の Python を渡すと、同じ一覧で修正前後を比べられる。
"""

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any


def measure(python: str, root: Path, case: dict[str, Any]) -> dict[str, Any]:
    command = [python, "-I", "-m", "agent_change_verifier", "check", "--merge-base"]
    command += ["--base", case["base"], "--head", case["head"], "--format", "json"]
    started = time.perf_counter()
    result = subprocess.run(
        command,
        cwd=root / case["repo"].replace("/", "__"),
        capture_output=True,
        check=False,
    )
    seconds = round(time.perf_counter() - started, 2)
    try:
        report = json.loads(result.stdout)
    except ValueError:
        report = {"error": result.stderr.decode(errors="replace")}
    return {
        **case,
        "exit": result.returncode,
        "seconds": seconds,
        "merge_base": (report.get("comparison") or {}).get("base"),
        "changed": len(report.get("changed_files", [])),
        "findings": report.get("findings", []),
        "error": report.get("error"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="固定した PR の一覧で検出を計測する")
    parser.add_argument("corpus", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 4))
    args = parser.parse_args()
    corpus = json.loads(args.corpus.read_text(encoding="utf-8"))
    with ThreadPoolExecutor(args.jobs) as executor:
        rows = list(executor.map(lambda case: measure(args.python, args.root, case), corpus))
    args.output.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    exits = {code: sum(row["exit"] == code for row in rows) for code in (0, 1, 2)}
    findings = sum(len(row["findings"]) for row in rows)
    slowest = max((row["seconds"] for row in rows), default=0)
    print(f"{len(rows)} 件 / 終了コード {exits} / 検出 {findings} 件 / 最長 {slowest} 秒")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
