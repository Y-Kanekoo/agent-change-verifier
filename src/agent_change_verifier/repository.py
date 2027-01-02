"""Git の比較対象を読み取り、作業ツリーを変更せずに差分を作る。"""

import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from .catalog import DEFAULT_LANG, ERRORS, Lang, Text, render, validate_lang


class VerificationError(Exception):
    """入力やリポジトリの検証に失敗した。"""

    def __init__(self, message: str | Text, **values: object) -> None:
        self.template = message
        self.values = values
        super().__init__(self.localized(DEFAULT_LANG))

    def localized(self, lang: Lang) -> str:
        resolved = validate_lang(lang)
        if isinstance(self.template, Text):
            return render(self.template, resolved, **self.values)
        return self.template


BAD_GIT = ERRORS["bad_git"].ja
GIT_NOT_FOUND = ERRORS["git_not_found"].ja
_NO_SAFE_GIT_STDERR = ERRORS["git_not_found"].en.encode("ascii")
SHALLOW_HINT = ERRORS["shallow_hint"].ja
NO_BASE = ERRORS["no_base"].ja
NO_BASE_SHALLOW = ERRORS["no_base_shallow"].ja
UNCERTAIN_BASE = ERRORS["uncertain_base"].ja
MANY_BASES = ERRORS["many_bases"].ja
UNSAFE_PATH = "安全に扱えないファイルパスがあります"
BAD_OBJECT = "Git のオブジェクトを読み込めません"
BAD_WORKTREE = "作業ツリーを読み取れません（git add）"
# シンボリックリンクを表す、tree のモード。
SYMLINK = "120000"


def _safe_resolve(path: Path) -> Path | None:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        # Python 3.11/3.12 はシンボリックリンクのループで RuntimeError を送出する。
        return None


def _is_executable(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        # Python 3.13 以前は、読めないディレクトリ配下の is_file() が PermissionError を送出する。
        return False


def _is_same_path(left: Path, right: Path) -> bool:
    if left == right:
        return True
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def _is_within_dir(target: Path, root: Path) -> bool:
    if target.is_relative_to(root):
        return True
    return any(_is_same_path(ancestor, root) for ancestor in (target, *target.parents))


def _env_value(env: Mapping[str, str] | None, name: str) -> str:
    if env is None:
        return os.environ.get(name, "")
    if sys.platform == "win32":
        target = name.upper()
        for key, value in env.items():
            if key.upper() == target:
                return value
        return ""
    return env.get(name, "")


def _ceiling_directories(env: Mapping[str, str] | None) -> tuple[Path, ...]:
    raw = _env_value(env, "GIT_CEILING_DIRECTORIES")
    if not raw:
        return ()
    ceilings: list[Path] = []
    for entry in raw.split(os.pathsep):
        if not entry:
            continue
        candidate = Path(entry)
        if not candidate.is_absolute():
            continue
        resolved = _safe_resolve(candidate)
        if resolved is not None:
            ceilings.append(resolved)
    return tuple(ceilings)


def _enclosing_worktree(path: Path, ceilings: tuple[Path, ...]) -> Path | None:
    if os.path.lexists(path / ".git"):
        return path
    for parent in path.parents:
        if any(_is_same_path(parent, ceiling) for ceiling in ceilings):
            break
        if os.path.lexists(parent / ".git"):
            return parent
    return None


def _git_candidates() -> tuple[str, ...]:
    # Windows は CreateProcess と同じ直接実行可能な git.exe のみを探し、cmd.exe 経由の .cmd/.bat を避ける。
    return ("git.exe",) if sys.platform == "win32" else ("git",)


def _resolve_git_executable(repo: Path, env: Mapping[str, str] | None = None) -> str | None:
    """PATH の絶対ディレクトリから、cwd と検査対象リポジトリを除いて git を解決する。"""
    path_value = _env_value(env, "PATH")
    if not path_value:
        return None
    cwd_resolved = _safe_resolve(Path.cwd())
    repo_resolved = _safe_resolve(repo)
    ceilings = _ceiling_directories(env)

    excluded_exact: list[Path] = []
    for exact in (cwd_resolved, repo_resolved):
        if exact is not None and exact not in excluded_exact:
            excluded_exact.append(exact)

    excluded_trees: list[Path] = []
    for exact in excluded_exact:
        root = _enclosing_worktree(exact, ceilings)
        if root is not None and root not in excluded_trees:
            excluded_trees.append(root)
    for var in ("GIT_DIR", "GIT_WORK_TREE"):
        raw_git_path = _env_value(env, var)
        if not raw_git_path:
            continue
        git_path = Path(raw_git_path)
        if not git_path.is_absolute():
            git_path = (repo_resolved or repo) / git_path
        resolved_git_path = _safe_resolve(git_path)
        if resolved_git_path is not None and resolved_git_path not in excluded_trees:
            excluded_trees.append(resolved_git_path)

    def is_excluded(target: Path) -> bool:
        if any(_is_same_path(target, exact) for exact in excluded_exact):
            return True
        return any(_is_within_dir(target, tree) for tree in excluded_trees)

    is_win = sys.platform == "win32"
    names = _git_candidates()
    seen: set[str] = set()
    for raw_entry in path_value.split(os.pathsep):
        entry = raw_entry.strip('"') if is_win else raw_entry
        if not entry:
            continue
        directory = Path(entry)
        if not directory.is_absolute():
            continue
        logical_dir = Path(os.path.abspath(directory))
        resolved_dir = _safe_resolve(directory)
        if resolved_dir is None or is_excluded(resolved_dir):
            continue
        if logical_dir != resolved_dir and is_excluded(logical_dir):
            continue
        norm = os.path.normcase(str(resolved_dir))
        if norm in seen:
            continue
        seen.add(norm)
        # Python 3.11 の shutil.which はディレクトリ指定時に PATHEXT を見ず、無指定時に os.curdir を挿入するため直接探す。
        for name in names:
            candidate = directory / name
            if not _is_executable(candidate):
                continue
            resolved_candidate = _safe_resolve(candidate)
            if resolved_candidate is None or is_excluded(resolved_candidate.parent):
                continue
            return str(candidate.absolute())
    return None


def _is_missing_git(result: subprocess.CompletedProcess[bytes]) -> bool:
    return (
        result.returncode == 128
        and isinstance(result.args, list)
        and result.args[:1] == ["git"]
        and result.stderr == _NO_SAFE_GIT_STDERR
    )


def run_git(
    root: Path, *args: str, env: dict[str, str] | None = None, data: bytes | None = None
) -> subprocess.CompletedProcess[bytes]:
    """Git を実行し、失敗しても例外にせず結果を返す。"""
    executable = _resolve_git_executable(root, env)
    if executable is None:
        return subprocess.CompletedProcess(
            ["git", "-C", str(root), *args], 128, b"", _NO_SAFE_GIT_STDERR
        )
    command = [executable, "-C", str(root), *args]
    try:
        return subprocess.run(command, capture_output=True, check=False, env=env, input=data)
    except (OSError, ValueError):
        # NUL や、元のバイトに戻せないサロゲートは引数にできない。Git の失敗と同じく扱う。
        return subprocess.CompletedProcess(command, 128, b"", b"")


def git(
    root: Path, *args: str, env: dict[str, str] | None = None, data: bytes | None = None
) -> bytes:
    result = run_git(root, *args, env=env, data=data)
    if result.returncode:
        if _is_missing_git(result):
            raise VerificationError(ERRORS["git_not_found"])
        raise VerificationError(ERRORS["bad_git"])
    return result.stdout


def is_shallow(root: Path) -> bool:
    """履歴が浅いか。判定できない場合は False とし、元の失敗を隠さない。"""
    result = run_git(root, "rev-parse", "--is-shallow-repository")
    return result.returncode == 0 and result.stdout.strip() == b"true"


def printable(ref: str) -> str:
    """制御文字と UTF-8 にできない文字をエスケープし、エラーの出力自体が失敗しないようにする。"""

    def escape(char: str) -> str:
        if "\udc80" <= char <= "\udcff":
            # surrogateescape で読み込んだバイトは、元の値で示す。
            return f"\\x{ord(char) - 0xDC00:02x}"
        return char if char.isprintable() else char.encode("unicode_escape").decode("ascii")

    return "".join(map(escape, ref))


def resolve(root: Path, ref: str) -> str:
    result = run_git(root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    commit = result.stdout.decode().strip()
    # 「^HEAD」のような否定の指定は成功し、「^SHA」が返る。
    if result.returncode or commit.startswith("^"):
        key = "resolve_ref_shallow" if is_shallow(root) else "resolve_ref"
        raise VerificationError(ERRORS[key], ref=printable(ref))
    return commit


def has_hidden_history(root: Path, base: str, head: str, found: str) -> bool:
    """base か head から found までの間で、浅いクローンの履歴が切れているか。

    切れた先に、より新しい共通の祖先が隠れている可能性がある。
    ただし found が base か head 自身なら、それより新しい共通の祖先はありえない。
    """
    if not is_shallow(root):
        return False
    sides = [
        git(root, "rev-list", "--end-of-options", tip, f"^{found}", "--").split()
        for tip in (base, head)
    ]
    if not all(sides):
        return False
    path = git(root, "rev-parse", "--path-format=absolute", "--git-path", "shallow")
    cut = set(Path(os.fsdecode(path).strip()).read_bytes().split())
    return any(not cut.isdisjoint(side) for side in sides)


def merge_base(root: Path, base: str, head: str) -> str:
    """base と head の共通の祖先。1つに決まらない場合はエラーにする。"""
    result = run_git(root, "merge-base", "--all", "--end-of-options", base, head)
    if result.returncode not in (0, 1):
        raise VerificationError(ERRORS["bad_git"])
    found = result.stdout.decode().split()
    if not found:
        raise VerificationError(
            ERRORS["no_base_shallow"] if is_shallow(root) else ERRORS["no_base"]
        )
    if len(found) > 1:
        # 1つを選ぶと、選び方によってテストの削除を見逃しうる。
        raise VerificationError(ERRORS["many_bases"])
    if has_hidden_history(root, base, head, found[0]):
        # 古い祖先と比べると、その後に base へ入ったテストの削除を見逃しうる。
        raise VerificationError(ERRORS["uncertain_base"])
    return found[0]


def has_diverged(root: Path, base: str, head: str) -> bool:
    """base が head の祖先でないと確定した場合だけ True。HEAD がない場合などは False。"""
    result = run_git(root, "merge-base", "--is-ancestor", "--end-of-options", base, head)
    return result.returncode == 1


def is_git_dir(part: str) -> bool:
    """.git として開かれる名前か。NTFS は末尾の点・空白とストリーム名を無視する。"""
    return part.split(":", 1)[0].rstrip(". ").lower() in {".git", "git~1"}


def safe_path(name: str) -> bool:
    """実行中の OS によらず、リポジトリの外や .git を指しうる名前を拒否する。"""
    if "\x00" in name or "\\" in name or PureWindowsPath(name).drive:
        return False
    # pathlib は空の要素と「.」を取り除くため、自分で分ける。先頭と末尾の / は空の要素になる。
    return not any(part in {"", ".", ".."} or is_git_dir(part) for part in name.split("/"))


def snapshot(root: Path, ref: str) -> dict[str, str]:
    """コミットか tree にある通常のファイルの {パス: オブジェクト ID}。

    サブモジュールとシンボリックリンクはファイルとして扱わない。
    """
    entries: dict[str, str] = {}
    for record in git(root, "ls-tree", "-rz", "--full-tree", "--end-of-options", ref).split(b"\0"):
        if not record:
            continue
        # 名前にもタブを使えるため、最初のタブだけで分ける。
        header, raw = record.split(b"\t", 1)
        mode, kind, oid = header.decode("ascii").split()
        name = raw.decode("utf-8", errors="surrogateescape")
        if not safe_path(name):
            raise VerificationError(ERRORS["unsafe_path"], path=printable(name))
        if kind == "blob" and mode != SYMLINK:
            entries[name] = oid
    return entries


def read_blobs(root: Path, oids: set[str]) -> dict[str, bytes]:
    """{オブジェクト ID: 内容}。ファイル数によらず、1回の cat-file --batch で読む。

    ID の一覧は一時ファイルで渡す。パイプで渡すと、書き込みと読み取りが互いを待って止まりうる。
    """
    if not oids:
        return {}
    executable = _resolve_git_executable(root)
    if executable is None:
        raise VerificationError(ERRORS["git_not_found"])
    contents: dict[str, bytes] = {}
    with tempfile.TemporaryFile() as request:
        request.write("".join(f"{oid}\n" for oid in sorted(oids)).encode("ascii"))
        request.seek(0)
        with subprocess.Popen(
            [executable, "-C", str(root), "cat-file", "--batch"],
            stdin=request,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as process:
            assert process.stdout is not None
            try:
                for oid in sorted(oids):
                    # 正常なら「ID blob サイズ」。読めない場合は「ID missing」など。
                    header = process.stdout.readline().split()
                    if (
                        len(header) != 3
                        or header[:2] != [oid.encode("ascii"), b"blob"]
                        or not header[2].isdigit()
                    ):
                        raise VerificationError(ERRORS["bad_object"], oid=oid)
                    size = int(header[2])
                    data = process.stdout.read(size)
                    if len(data) != size or process.stdout.read(1) != b"\n":
                        raise VerificationError(ERRORS["bad_object"], oid=oid)
                    contents[oid] = data
                if process.stdout.read(1):
                    raise VerificationError(ERRORS["bad_git"])
            except BaseException:
                process.kill()
                raise
        if process.returncode:
            raise VerificationError(ERRORS["bad_git"])
    return contents


def read_disk(root: Path, names: Iterable[str]) -> dict[str, bytes]:
    """作業ツリーにある通常のファイルの {パス: 内容}。改行などの変換はしない。"""
    files: dict[str, bytes] = {}
    for name in names:
        path = root / name
        if path.is_file() and not path.is_symlink():
            files[name] = path.read_bytes()
    return files


def expected_on_disk(root: Path, names: list[bytes]) -> set[bytes]:
    """names のうち、ディスクにあるはずのもの。sparse-checkout の範囲外のファイルだけを除く。"""
    sparse = run_git(root, "config", "--bool", "core.sparseCheckout")
    if sparse.returncode or sparse.stdout.strip() != b"true":
        return set(names)
    data = b"".join(name + b"\0" for name in names)
    matched = run_git(root, "sparse-checkout", "check-rules", "-z", data=data)
    if matched.returncode == 129:
        # Git 2.41 未満には check-rules がない。範囲が分からないため、削除と扱わない。
        return set()
    if matched.returncode:
        # 範囲の定義がない場合など。除外と確かめられないファイルは、見逃さないよう削除と扱う。
        return set(names)
    return set(names).intersection(matched.stdout.split(b"\0"))


def unhide_changes(root: Path, env: dict[str, str]) -> None:
    """git add が変更を読み飛ばす目印を、一時インデックスから外す。

    assume-unchanged と skip-worktree の付いたファイルは、変更しても git add の対象にならない。
    ただし、sparse-checkout の範囲外でディスクにないファイルは、削除と扱わないために残す。
    """
    assumed: list[bytes] = []
    skipped: list[bytes] = []
    absent: list[bytes] = []
    for record in git(root, "ls-files", "-v", "-z", env=env).split(b"\0"):
        tag, name = record[:1], record[2:]
        if tag.islower():
            assumed.append(name)
        if tag.upper() == b"S":
            exists = os.path.lexists(root / os.fsdecode(name))
            (skipped if exists else absent).append(name)
    if absent:
        skipped += sorted(expected_on_disk(root, absent))
    for option, names in (("--no-assume-unchanged", assumed), ("--no-skip-worktree", skipped)):
        if names:
            git(
                root,
                *("update-index", option, "-z", "--stdin"),
                env=env,
                data=b"".join(name + b"\0" for name in names),
            )


def write_worktree(root: Path) -> str:
    """未追跡を含む作業ツリーを tree にし、その ID を返す。

    一時インデックスへ登録するため、本来のインデックスと作業ツリーは変更しない。
    """
    git_dir = Path(os.fsdecode(git(root, "rev-parse", "--absolute-git-dir")).strip())
    handle, name = tempfile.mkstemp(prefix="acv-index-", dir=git_dir)
    os.close(handle)
    temporary = Path(name)
    try:
        path = git(root, "rev-parse", "--path-format=absolute", "--git-path", "index")
        index = Path(os.fsdecode(path).strip())
        if index.is_file():
            # Git は、インデックスの更新時刻以後に変わったファイルだけ内容を比べ直す。
            # コピーの時刻が新しいと、登録と同じ秒に同じ長さで書き換えた変更を見逃す。
            st = index.stat()
            shutil.copyfile(index, temporary)
            os.utime(temporary, ns=(st.st_atime_ns, st.st_mtime_ns))
        else:
            temporary.unlink()
        env = {**os.environ, "GIT_INDEX_FILE": str(temporary)}
        unhide_changes(root, env)
        added = run_git(root, "add", "-A", "--sparse", env=env)
        if added.returncode:
            reason = added.stderr.decode("utf-8", errors="surrogateescape").splitlines()
            raise VerificationError(
                ERRORS["bad_worktree"], reason=" / ".join(map(printable, reason))[:500]
            )
        return git(root, "write-tree", env=env).decode().strip()
    finally:
        temporary.unlink(missing_ok=True)


RENAME_DIFF = ("diff", "-z", "--name-status", "-M", "--diff-filter=R", "--no-ext-diff")


def parse_renames(output: bytes) -> dict[str, str]:
    """`git diff -z --name-status` の出力から、移動元と移動先の対応を返す。"""
    fields = output.split(b"\0")
    pairs: dict[str, str] = {}
    index = 0
    while index + 2 < len(fields):
        status = fields[index]
        if status.startswith(b"R"):
            old = fields[index + 1].decode("utf-8", errors="surrogateescape")
            new = fields[index + 2].decode("utf-8", errors="surrogateescape")
            pairs[old] = new
            index += 3
        else:
            index += 2
    return pairs


def renames(root: Path, base: str, head: str | None) -> dict[str, str]:
    """Git の rename 検出（既定の類似度 50%）で、移動・改名されたファイルを返す。"""
    target = head if head is not None else write_worktree(root)
    return parse_renames(git(root, *RENAME_DIFF, "--end-of-options", base, target, "--"))


@dataclass(frozen=True)
class Change:
    path: str
    before: str
    after: str
    deleted: bool
    # 移動・改名の場合だけ設定する。移動先の Change の before は移動元の内容。
    renamed_from: str | None = None
    renamed_to: str | None = None


@dataclass(frozen=True)
class Comparison:
    root: Path
    files: dict[str, bytes]
    changes: list[Change]
    # 実際に比較したコミットの SHA。head が None の場合は作業ツリー。
    base: str = ""
    head: str | None = None
    merge_base: bool = False
    # 直接比較で、head に取り込まれていないコミットが base にある。
    base_diverged: bool = False

    @property
    def renames(self) -> list[tuple[str, str]]:
        return [(c.renamed_from, c.path) for c in self.changes if c.renamed_from is not None]


def compare(cwd: Path, base: str, head: str | None, *, use_merge_base: bool = False) -> Comparison:
    root = Path(os.fsdecode(git(cwd, "rev-parse", "--show-toplevel")).strip())
    base_commit = resolve(root, base)
    head_commit = resolve(root, head) if head is not None else None
    base_diverged = False
    if use_merge_base:
        base_commit = merge_base(root, base_commit, head_commit or resolve(root, "HEAD"))
    else:
        base_diverged = has_diverged(root, base_commit, head_commit or "HEAD")
    # 作業ツリーも tree にそろえ、2つのコミットの比較と同じ処理にする。
    target = head_commit if head_commit is not None else write_worktree(root)
    before, after = snapshot(root, base_commit), snapshot(root, target)
    moved = {
        old: new
        for old, new in renames(root, base_commit, target).items()
        if old in before and old not in after and new in after and new not in before
    }
    origin = {new: old for old, new in moved.items()}
    # ID が同じなら内容も同じなので、比較元は変更のあったファイルだけを読む。
    changed = [
        name for name in sorted(before.keys() | after.keys()) if before.get(name) != after.get(name)
    ]
    needed = {side[name] for side in (before, after) for name in changed if name in side}
    if head_commit is not None:
        needed |= set(after.values())
    contents = read_blobs(root, needed)

    def decode(oid: str | None) -> str:
        return contents[oid].decode("utf-8", errors="replace") if oid is not None else ""

    changes = [
        Change(
            name,
            decode(before.get(origin.get(name, name))),
            decode(after.get(name)),
            name not in after,
            renamed_from=origin.get(name),
            renamed_to=moved.get(name),
        )
        for name in changed
    ]
    # 作業ツリーの場合、条件のコマンドには変換前のディスクの内容を渡す。
    files = (
        {name: contents[oid] for name, oid in after.items()}
        if head_commit is not None
        else read_disk(root, after)
    )
    return Comparison(
        root,
        files,
        changes,
        base=base_commit,
        head=head_commit,
        merge_base=use_merge_base,
        base_diverged=base_diverged,
    )
