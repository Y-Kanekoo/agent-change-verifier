"""Git の比較対象を読み取り、作業ツリーを変更せずに差分を作る。"""

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


class VerificationError(Exception):
    """入力やリポジトリの検証に失敗した。"""


BAD_GIT = "Git コマンドに失敗しました。参照とリポジトリを確認してください。"
SHALLOW_HINT = "浅いクローンです。fetch-depth: 0 で履歴を取得してください。"
NO_BASE = "比較元と比較先に共通の祖先がありません。"
NO_BASE_SHALLOW = f"共通の祖先が見つかりません。{SHALLOW_HINT}"
UNCERTAIN_BASE = f"共通の祖先を確定できません。{SHALLOW_HINT}"
MANY_BASES = (
    "共通の祖先が複数あります。最新の base を取り込むか、--base に SHA を指定してください。"
)


def run_git(
    root: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[bytes]:
    """Git を実行し、失敗しても例外にせず結果を返す。"""
    command = ["git", "-C", str(root), *args]
    try:
        return subprocess.run(command, capture_output=True, check=False, env=env)
    except ValueError:
        # NUL や、元のバイトに戻せないサロゲートは引数にできない。Git の失敗と同じく扱う。
        return subprocess.CompletedProcess(command, 128, b"", b"")


def git(root: Path, *args: str, env: dict[str, str] | None = None) -> bytes:
    result = run_git(root, *args, env=env)
    if result.returncode:
        raise VerificationError(BAD_GIT)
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
        hint = SHALLOW_HINT if is_shallow(root) else ""
        raise VerificationError(f"参照 {printable(ref)} を解決できません。{hint}")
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
        raise VerificationError(BAD_GIT)
    found = result.stdout.decode().split()
    if not found:
        raise VerificationError(NO_BASE_SHALLOW if is_shallow(root) else NO_BASE)
    if len(found) > 1:
        # 1つを選ぶと、選び方によってテストの削除を見逃しうる。
        raise VerificationError(MANY_BASES)
    if has_hidden_history(root, base, head, found[0]):
        # 古い祖先と比べると、その後に base へ入ったテストの削除を見逃しうる。
        raise VerificationError(UNCERTAIN_BASE)
    return found[0]


def has_diverged(root: Path, base: str, head: str) -> bool:
    """base が head の祖先でないと確定した場合だけ True。HEAD がない場合などは False。"""
    result = run_git(root, "merge-base", "--is-ancestor", "--end-of-options", base, head)
    return result.returncode == 1


def safe_path(name: str) -> bool:
    path = Path(name)
    return not path.is_absolute() and ".." not in path.parts and ".git" not in path.parts


def snapshot(root: Path, ref: str | None) -> dict[str, bytes]:
    if ref is not None:
        names = git(root, "ls-tree", "-rz", "--name-only", "--end-of-options", ref).split(b"\0")
    else:
        names = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split(
            b"\0"
        )
    files: dict[str, bytes] = {}
    for raw in names:
        if not raw:
            continue
        name = raw.decode("utf-8", errors="surrogateescape")
        if not safe_path(name):
            raise VerificationError("安全に扱えないファイルパスがあります。")
        if ref is not None:
            # サブモジュールはファイルとして扱わない。
            kind = git(root, "cat-file", "-t", "--end-of-options", f"{ref}:{name}").strip()
            if kind == b"blob":
                files[name] = git(root, "show", "--end-of-options", f"{ref}:{name}", "--")
        else:
            path = root / name
            if path.is_file() and not path.is_symlink():
                files[name] = path.read_bytes()
    return files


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
    if head is not None:
        return parse_renames(git(root, *RENAME_DIFF, "--end-of-options", base, head, "--"))
    # 作業ツリーは未追跡ファイルも比較対象なので、一時インデックスへ登録して比較する。
    # 本来のインデックスと作業ツリーは変更しない。
    git_dir = Path(git(root, "rev-parse", "--absolute-git-dir").decode().strip())
    handle, name = tempfile.mkstemp(prefix="acv-index-", dir=git_dir)
    os.close(handle)
    temporary = Path(name)
    try:
        index = Path(
            git(root, "rev-parse", "--path-format=absolute", "--git-path", "index").decode().strip()
        )
        if index.is_file():
            shutil.copyfile(index, temporary)
        else:
            temporary.unlink()
        env = {**os.environ, "GIT_INDEX_FILE": str(temporary)}
        git(root, "add", "-A", "--", ".", env=env)
        return parse_renames(
            git(root, *RENAME_DIFF, "--cached", "--end-of-options", base, "--", env=env)
        )
    finally:
        temporary.unlink(missing_ok=True)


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
    root = Path(git(cwd, "rev-parse", "--show-toplevel").decode().strip())
    base_commit = resolve(root, base)
    head_commit = resolve(root, head) if head is not None else None
    base_diverged = False
    if use_merge_base:
        base_commit = merge_base(root, base_commit, head_commit or resolve(root, "HEAD"))
    else:
        base_diverged = has_diverged(root, base_commit, head_commit or "HEAD")
    before = snapshot(root, base_commit)
    after = snapshot(root, head_commit)
    moved = {
        old: new
        for old, new in renames(root, base_commit, head_commit).items()
        if old in before and old not in after and new in after and new not in before
    }
    origin = {new: old for old, new in moved.items()}

    def decode(data: bytes | None) -> str:
        return (data or b"").decode("utf-8", errors="replace")

    changes: list[Change] = []
    for name in sorted(before.keys() | after.keys()):
        if name in origin:
            source = origin[name]
            changes.append(
                Change(
                    name, decode(before[source]), decode(after[name]), False, renamed_from=source
                )
            )
        elif before.get(name) != after.get(name):
            changes.append(
                Change(
                    name,
                    decode(before.get(name)),
                    decode(after.get(name)),
                    name not in after,
                    renamed_to=moved.get(name),
                )
            )
    return Comparison(
        root,
        after,
        changes,
        base=base_commit,
        head=head_commit,
        merge_base=use_merge_base,
        base_diverged=base_diverged,
    )
