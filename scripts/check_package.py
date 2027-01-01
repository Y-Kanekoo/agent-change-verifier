"""wheel と sdist に、必要なファイルだけが入っていることを確かめる。標準ライブラリのみ。

公開したファイルは差し替えられない。テストや内部向けの文書の混入と、実行時の依存の追加を防ぐ。
使い方: `uv build --out-dir <dir>` の後に `python scripts/check_package.py <dir>`。
"""

from __future__ import annotations

import sys
import tarfile
import zipfile
from email.parser import BytesParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "agent_change_verifier"
# 作業ツリーから消えると、下の突き合わせだけでは不足に気付けないもの。
REQUIRED = (
    "__init__.py",
    "__main__.py",
    "catalog.py",
    "cli.py",
    "criteria.py",
    "models.py",
    "output.py",
    "py.typed",
    "repository.py",
    "rules.py",
    "sarif.py",
)
DIST_INFO = ("METADATA", "RECORD", "WHEEL", "entry_points.txt", "licenses/LICENSE")
# PKG-INFO、pyproject.toml、.gitignore は Hatchling が自動で加える。
SDIST_FILES = (
    ".gitignore",
    "CHANGELOG.md",
    "LICENSE",
    "PKG-INFO",
    "README.md",
    "pyproject.toml",
)


def only(directory: Path, pattern: str) -> Path:
    paths = list(directory.glob(pattern))
    if len(paths) != 1:
        raise SystemExit(f"{pattern} が1つに決まりません: {len(paths)}件")
    return paths[0]


def differences(label: str, actual: set[str], expected: set[str]) -> list[str]:
    problems = [f"{label}: 余分なファイル {name}" for name in sorted(actual - expected)]
    return problems + [
        f"{label}: 不足しているファイル {name}" for name in sorted(expected - actual)
    ]


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("使い方: check_package.py <dir>", file=sys.stderr)
        return 2
    directory = Path(argv[0])
    sources = {path.name for path in (ROOT / "src" / PACKAGE).iterdir() if path.is_file()}

    problems = [f"src: 不足しているファイル {name}" for name in REQUIRED if name not in sources]

    with zipfile.ZipFile(only(directory, "*.whl")) as wheel:
        names = set(wheel.namelist())
        info = next(name.split("/")[0] for name in names if ".dist-info/" in name)
        metadata = BytesParser().parsebytes(wheel.read(f"{info}/METADATA"))
    expected = {f"{PACKAGE}/{name}" for name in sources} | {f"{info}/{name}" for name in DIST_INFO}
    problems += differences("wheel", names, expected)
    problems += [f"wheel: 実行時の依存 {item}" for item in metadata.get_all("Requires-Dist", [])]
    if metadata.get("License-Expression") != "MIT":
        problems.append(
            f"wheel: License-Expression が MIT ではありません: {metadata.get('License-Expression')!r}"
        )
    if metadata.get_all("License-File", []) != ["LICENSE"]:
        problems.append(
            f"wheel: License-File が ['LICENSE'] ではありません: {metadata.get_all('License-File', [])!r}"
        )

    with tarfile.open(only(directory, "*.tar.gz")) as sdist:
        names = {item.name.split("/", 1)[-1] for item in sdist.getmembers() if not item.isdir()}
    expected = {f"src/{PACKAGE}/{name}" for name in sources} | set(SDIST_FILES)
    problems += differences("sdist", names, expected)

    for problem in problems:
        print(problem, file=sys.stderr)
    print(f"パッケージの中身: 問題 {len(problems)} 件")
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
