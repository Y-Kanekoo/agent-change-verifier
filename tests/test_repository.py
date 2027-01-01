"""Git の読み取り、パスの検査、時間切れの処理の境界を検証する。

ディスクに置けない名前や、リンク・サブモジュールは Git のオブジェクトだけで作る。
そのため NTFS や APFS で作れない名前も、すべての OS で同じように検証できる。

文言の言語は後で変わりうるため、日本語の文は直接比べず、
終了コード・repository の定数・言語によらない語（パスや ID）で確かめる。
"""

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import write

from agent_change_verifier import criteria, repository
from agent_change_verifier.cli import main
from agent_change_verifier.criteria import (
    RESERVED_NAME,
    Criterion,
    evaluate,
    is_device_name,
    load,
    stop_tree,
)
from agent_change_verifier.repository import (
    BAD_GIT,
    BAD_OBJECT,
    BAD_WORKTREE,
    UNSAFE_PATH,
    Change,
    Comparison,
    VerificationError,
    compare,
    read_blobs,
    read_disk,
    safe_path,
)
from agent_change_verifier.rules import inspect

TEST = b"def test_a():\n    assert 1 == 1\n"
WEAK = b"def test_a():\n    pass  #######\n"
assert len(TEST) == len(WEAK)

Row = tuple[str, str, str, bytes]


def plumb(root: Path, *args: str, data: bytes = b"") -> str:
    identity = ("-c", "user.name=テスト", "-c", "user.email=test@example.com")
    command = ["git", "-C", str(root), *identity, "-c", "commit.gpgsign=false", *args]
    result = subprocess.run(command, input=data, check=True, capture_output=True)
    return result.stdout.decode().strip()


def blob(root: Path, data: bytes, name: bytes, mode: str = "100644") -> Row:
    return (mode, "blob", plumb(root, "hash-object", "-w", "--stdin", data=data), name)


def commit_rows(root: Path, *rows: Row) -> str:
    """tree の項目から直接コミットを作る。作業ツリーとインデックスは使わない。"""
    records = b"".join(f"{m} {k} {o}\t".encode() + n + b"\0" for m, k, o, n in rows)
    tree = plumb(root, "mktree", "-z", "--missing", data=records)
    return plumb(root, "commit-tree", "-m", "テスト用状態", tree)


def commit_files(root: Path, files: dict[bytes, bytes]) -> str:
    return commit_rows(root, *(blob(root, data, name) for name, data in files.items()))


def commit_worktree(root: Path) -> str:
    """作業ツリーを登録してコミットにし、本来のインデックスも更新する。"""
    plumb(root, "add", "-A")
    return plumb(root, "commit-tree", "-m", "テスト用状態", plumb(root, "write-tree"))


def rules(changes: list[Change]) -> set[str]:
    return {finding.rule_id for finding in inspect(changes)}


# --- パスの検査 ---


@pytest.mark.parametrize(
    "name",
    [
        "",
        "/absolute",
        "\\absolute",
        "D:relative.txt",
        "C:/win",
        "C:\\win",
        "a\\b",
        "a\\..\\b",
        "a/../b",
        "..",
        ".git/config",
        ".GIT/config",
        "sub/.Git/hooks",
        ".git./x",
        ".git /x",
        "GIT~1/x",
        ".git::$INDEX_ALLOCATION/x",
        "a\x00b",
        "\\\\host\\share\\x",
        "//host/share/x",
        ".",
        "./",
        "./a.py",
        "a/.",
        "a/./b",
        "a/",
        "a//b",
    ],
)
def test_unsafe_paths(name: str) -> None:
    assert not safe_path(name)


@pytest.mark.parametrize(
    "name",
    ["a.py", "src/a b.py", ".github/x.yml", ".gitignore", "a..b", "ab:c", "改行\nあり", "x\udcff"],
)
def test_safe_paths(name: str) -> None:
    assert safe_path(name)


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        (b"D:x.py", "D:x.py"),
        (b".GIT", ".GIT"),
        (b"a\\b.py", "a\\b.py"),
        (b"D:\xff\n", "D:\\xff\\n"),
        (b".", "."),
    ],
)
def test_unsafe_name_in_commit_stops_the_check(repo: Path, capsys, name: bytes, shown: str) -> None:
    """base と head のどちらにあっても、名前を安全な形で示して終了コード 2 にする。"""
    plain, unsafe = (commit_files(repo, {n: b"x\n"}) for n in (b"a.py", name))
    for base, head in ((plain, unsafe), (unsafe, plain)):
        with pytest.raises(VerificationError) as error:
            compare(repo, base, head)
        assert str(error.value) == f"{UNSAFE_PATH}: {shown}"
        assert main(["check", "--base", base, "--head", head]) == 2
        assert f"{UNSAFE_PATH}: {shown}" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["a\\\\b", "D:x", "C:/x", ".GIT/config", "./a.py", "a/"])
def test_unsafe_path_in_criteria_is_an_error(tmp_path: Path, name: str) -> None:
    path = tmp_path / "criteria.toml"
    path.write_text(
        f'[[criteria]]\nid = "a"\ndescription = "b"\nkind = "file_exists"\npath = "{name}"\n'
    )
    with pytest.raises(VerificationError, match="path"):
        load(path)


@pytest.mark.parametrize(
    "name", [b"test_a\nb.py", b"test_\xff.py", b"test_a\tb.py", b'test_"q" .py']
)
def test_unusual_names_are_kept(repo: Path, name: bytes) -> None:
    keep = {b"keep.py": b"k\n"}
    base = commit_files(repo, {name: TEST, **keep})
    text = name.decode("utf-8", errors="surrogateescape")
    deleted = compare(repo, base, commit_files(repo, keep))
    assert deleted.changes == [Change(text, TEST.decode(), "", True)]
    moved = compare(repo, base, commit_files(repo, {b"test_moved.py": TEST, **keep}))
    assert moved.renames == [(text, "test_moved.py")]


# --- cat-file --batch ---


@pytest.mark.parametrize(
    "data",
    [b"", b"no newline", b"a\r\nb\r\n", b"\x00\xff\n\x00", b"x" * 300_000, b"0 blob 3\nabc\n"],
)
def test_blob_contents_are_exact(repo: Path, data: bytes) -> None:
    expected = {blob(repo, d, b"")[2]: d for d in (data, b"other\n")}
    assert read_blobs(repo, set(expected)) == expected


def test_many_blobs_do_not_deadlock(repo: Path) -> None:
    """要求と応答の両方がパイプの容量（64 KiB 程度）を大きく超えても止まらない。"""
    contents = [(f"{number}\n" * 20).encode() for number in range(4000)]
    stream = b"".join(b"blob\ndata %d\n%s\n" % (len(data), data) for data in contents)
    plumb(repo, "fast-import", "--quiet", data=stream)
    listed = plumb(repo, "cat-file", "--batch-check", "--batch-all-objects").splitlines()
    blobs = read_blobs(repo, {line.split()[0] for line in listed})
    assert sorted(blobs.values()) == sorted(contents)


@pytest.mark.parametrize("oid", ["0" * 39 + "1", "dead"])
def test_missing_object_is_an_error(repo: Path, oid: str) -> None:
    with pytest.raises(VerificationError) as error:
        read_blobs(repo, {oid})
    assert str(error.value) == f"{BAD_OBJECT}: {oid}"


def test_non_blob_object_is_an_error(repo: Path) -> None:
    with pytest.raises(VerificationError, match=BAD_OBJECT):
        read_blobs(repo, {commit_files(repo, {b"a.py": b"x\n"})})


@pytest.mark.parametrize(
    ("output", "code", "message"),
    [
        ("{oid} blob 9\nabc\n", 0, BAD_OBJECT),
        ("{oid} blob 3\nabcd", 0, BAD_OBJECT),
        ("{oid} blob 3\nabc\nextra", 0, BAD_GIT),
        ("{oid} blob 3\nabc\n", 1, BAD_GIT),
        ("{oid} blob x\nabc\n", 0, BAD_OBJECT),
        ("{oid} blob -1\nabc\n", 0, BAD_OBJECT),
    ],
)
def test_broken_batch_output_is_an_error(
    repo: Path, monkeypatch: pytest.MonkeyPatch, output: str, code: int, message: str
) -> None:
    """途中で切れた出力、余分な出力、失敗の終了コードを、内容として受け取らない。"""
    oid = "a" * 40
    script = "import sys; sys.stdout.buffer.write(sys.argv[1].encode()); sys.exit(int(sys.argv[2]))"
    fake = [sys.executable, "-c", script, output.format(oid=oid), str(code)]
    popen = subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda _, **options: popen(fake, **options))
    with pytest.raises(VerificationError) as error:
        read_blobs(repo, {oid})
    assert str(error.value).startswith(message)


def test_missing_object_in_commit_exits_2(repo: Path, capsys) -> None:
    base = commit_files(repo, {b"a.py": b"x\n"})
    head = commit_rows(repo, ("100644", "blob", "1" * 40, b"a.py"))
    assert main(["check", "--base", base, "--head", head]) == 2
    assert "1" * 40 in capsys.readouterr().err


def test_only_changed_base_blobs_are_read(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    same = {f"s{number}.txt".encode(): b"%d" % number for number in range(20)}
    base = commit_files(repo, {**same, b"a.py": b"old\n", b"gone.py": b"gone\n"})
    for name, data in {**same, b"a.py": b"new\n"}.items():
        (repo / name.decode()).write_bytes(data)
    requested: list[set[str]] = []

    def spy(root: Path, oids: set[str]) -> dict[str, bytes]:
        requested.append(oids)
        return read_blobs(root, oids)

    monkeypatch.setattr(repository, "read_blobs", spy)
    result = compare(repo, base, None)
    assert [change.path for change in result.changes] == ["a.py", "gone.py"]
    assert requested == [{blob(repo, data, b"")[2] for data in (b"old\n", b"gone\n", b"new\n")}]


@pytest.mark.parametrize("worktree", [False, True])
def test_git_calls_do_not_grow_with_files(
    repo: Path, monkeypatch: pytest.MonkeyPatch, worktree: bool
) -> None:
    """時間は環境で変わるため、起動回数で確かめる。"""
    popen = subprocess.Popen
    calls: list[object] = []

    class Counting(popen):
        def __init__(self, *args: object, **options: object) -> None:
            calls.append(args)
            super().__init__(*args, **options)

    base = commit_files(repo, {b"f0": b"a", b"f1": b"a"})
    counts = []
    for size in (2, 300):
        for number in range(size):
            (repo / f"f{number}").write_bytes(b"b%d" % (number % 7))
        head = None if worktree else commit_worktree(repo)
        calls.clear()
        with monkeypatch.context() as patch:
            patch.setattr(subprocess, "Popen", Counting)
            assert len(compare(repo, base, head).changes) == size
        counts.append(len(calls))
    assert counts[0] == counts[1]


# --- リンクとサブモジュール ---


def test_submodule_is_ignored(repo: Path) -> None:
    """サブモジュールのコミットが手元になくても比較できる。"""
    file = blob(repo, b"x\n", b"a.py")
    base, head = (
        commit_rows(repo, file, ("160000", "commit", digit * 40, b"sub")) for digit in "12"
    )
    result = compare(repo, base, head)
    assert result.changes == []
    assert result.files == {"a.py": b"x\n"}


def test_symlink_in_commits_is_ignored(repo: Path) -> None:
    real = blob(repo, TEST, b"test_real.py")
    linked = commit_rows(repo, blob(repo, b"test_real.py", b"test_alias.py", "120000"), real)
    plain = commit_rows(repo, real)
    for base, head in ((linked, plain), (plain, linked), (linked, linked)):
        result = compare(repo, base, head)
        assert result.changes == []
        assert set(result.files) == {"test_real.py"}


def test_symlink_is_handled_alike_in_both_modes(repo: Path) -> None:
    plumb(repo, "config", "core.symlinks", "true")
    other = b"def test_b():\n    assert 2 == 2\n"
    (repo / "test_real.py").write_bytes(TEST)
    (repo / "test_other.py").write_bytes(other)
    (repo / "test_alias.py").symlink_to("test_real.py")
    base = commit_worktree(repo)
    assert compare(repo, base, None).changes == []
    # リンクを消し、本物のテストをリンクへ置き換える。
    (repo / "test_alias.py").unlink()
    (repo / "test_other.py").unlink()
    (repo / "test_other.py").symlink_to("test_real.py")
    worktree, committed = compare(repo, base, None), compare(repo, base, commit_worktree(repo))
    assert worktree.changes == committed.changes
    assert worktree.files == committed.files == {"test_real.py": TEST}
    assert [change.path for change in worktree.changes] == ["test_other.py"]
    assert "TEST_FILE_DELETED" in rules(worktree.changes)


def test_read_disk_never_follows_links(tmp_path: Path) -> None:
    """登録した後にリンクへ置き換えられても、リンク先（リポジトリの外など）を読まない。"""
    write(tmp_path, "outside.txt", "外\n")
    (tmp_path / "root").mkdir(parents=True, exist_ok=True)
    (tmp_path / "root/a.py").write_bytes(b"x\n")
    (tmp_path / "root/link.py").symlink_to("../outside.txt")
    names = ["a.py", "link.py", "missing.py"]
    assert read_disk(tmp_path / "root", names) == {"a.py": b"x\n"}


# --- 作業ツリー ---


@pytest.mark.parametrize("rewritten", [False, True])
def test_same_second_equal_size_edit_is_detected(repo: Path, rewritten: bool) -> None:
    """登録と同じ秒に同じ長さで書き換えたテストを見逃さない。

    Git は、インデックスの更新時刻より前のファイルを、大きさと時刻だけで無変更と判断する。
    一時インデックスがコピーした時刻になると、この書き換えは「前」になってしまう。
    時計に頼らず必ず再現するよう、登録・書き換え・インデックスの時刻を過去の同じ時刻にそろえる。
    """
    plumb(repo, "config", "core.trustctime", "false")
    moment = time.time_ns() - 60 * 10**9
    path = repo / "test_a.py"
    path.write_bytes(TEST)
    os.utime(path, ns=(moment, moment))
    write(repo, "other.txt", "x\n")
    base = commit_worktree(repo)
    if rewritten:
        # 目印を外すために一時インデックスが書き直される場合も、判定を保つ。
        plumb(repo, "update-index", "--assume-unchanged", "other.txt")
    path.write_bytes(WEAK)
    for target in (path, repo / ".git/index"):
        os.utime(target, ns=(moment, moment))
    result = compare(repo, base, None)
    assert result.changes == [Change("test_a.py", TEST.decode(), WEAK.decode(), False)]
    assert "ASSERTION_DECREASED" in rules(result.changes)


def test_index_is_untouched(repo: Path) -> None:
    write(repo, "a.py", "x\n")
    write(repo, "b.py", "x\n")
    base = commit_worktree(repo)
    plumb(repo, "update-index", "--assume-unchanged", "b.py")
    write(repo, "c.py", "y\n")
    index = repo / ".git/index"
    before = (index.read_bytes(), index.stat().st_mtime_ns)
    assert [change.path for change in compare(repo, base, None).changes] == ["c.py"]
    assert (index.read_bytes(), index.stat().st_mtime_ns) == before
    assert not list((repo / ".git").glob("acv-index-*"))


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_index_flags_do_not_hide_edits(repo: Path, flag: str) -> None:
    """git add が読み飛ばす目印を付けても、ディスク上の変更は検出する。"""
    write(repo, "tests/test_a.py", TEST.decode())
    base = commit_worktree(repo)
    plumb(repo, "update-index", flag, "tests/test_a.py")
    (repo / "tests/test_a.py").write_bytes(WEAK)
    result = compare(repo, base, None)
    assert result.changes == [Change("tests/test_a.py", TEST.decode(), WEAK.decode(), False)]


def test_assume_unchanged_does_not_hide_deletion(repo: Path) -> None:
    write(repo, "tests/test_a.py", TEST.decode())
    base = commit_worktree(repo)
    plumb(repo, "update-index", "--assume-unchanged", "tests/test_a.py")
    (repo / "tests/test_a.py").unlink()
    assert "TEST_FILE_DELETED" in rules(compare(repo, base, None).changes)


def test_skip_worktree_does_not_hide_deletion(repo: Path, capsys) -> None:
    """sparse-checkout を使わないリポジトリでは、目印を付けて消したテストも必ず検出する。"""
    write(repo, "tests/test_a.py", TEST.decode())
    base = commit_worktree(repo)
    plumb(repo, "update-index", "--skip-worktree", "tests/test_a.py")
    (repo / "tests/test_a.py").unlink()
    for value in (None, "false"):
        if value:
            plumb(repo, "config", "core.sparseCheckout", value)
        result = compare(repo, base, None)
        assert result.changes == [Change("tests/test_a.py", TEST.decode(), "", True)]
        assert main(["check", "--base", base]) == 1
        assert "TEST_FILE_DELETED" in capsys.readouterr().out


# Windows の NTFS はディスク上のファイル名に改行を使えないため、空白＋日本語で代替する。
SPARSE_SPECIAL = "in/改 行.py" if sys.platform == "win32" else "in/改 行\n.py"


def sparse_repo(root: Path, *options: str) -> str:
    """in だけをディスクに置く sparse-checkout にし、全ファイルを含むコミットを返す。"""
    for name in ("in/test_a.py", SPARSE_SPECIAL, "out/test_b.py", "out/test_c.py"):
        write(root, name, TEST.decode())
    base = commit_worktree(root)
    plumb(root, "update-ref", "HEAD", base)
    plumb(root, "sparse-checkout", "set", *options, "in")
    assert not (root / "out").exists()
    return base


SPARSE_MODES = pytest.mark.parametrize(
    "options", [("--cone",), ("--no-cone",), ("--cone", "--sparse-index")], ids=" ".join
)

GIT_VERSION = subprocess.check_output(["git", "version"], text=True).split()[2].split(".")
# これより古い Git は範囲を判定できず、ディスクにない skip-worktree をすべて範囲外と扱う。
HAS_CHECK_RULES = (int(GIT_VERSION[0]), int(GIT_VERSION[1])) >= (2, 41)


@SPARSE_MODES
def test_edits_outside_sparse_checkout_are_detected(repo: Path, options: tuple[str, ...]) -> None:
    base = sparse_repo(repo, *options)
    assert compare(repo, base, None).changes == []
    write(repo, "out/test_b.py", WEAK.decode())
    write(repo, "out/new.py", "x\n")
    for expected in ("false", "true"):
        # false なら、Git がディスクにあるファイルの skip-worktree を自動で外す。true なら残る。
        plumb(repo, "config", "sparse.expectFilesOutsideOfPatterns", expected)
        changes = compare(repo, base, None).changes
        assert [change.path for change in changes] == ["out/new.py", "out/test_b.py"]


@SPARSE_MODES
def test_deletion_inside_sparse_checkout_is_detected(repo: Path, options: tuple[str, ...]) -> None:
    """範囲内のテストは目印を付けて消しても検出し、範囲外のファイルは削除と扱わない。"""
    base = sparse_repo(repo, *options)
    config = (repo / ".git/config").read_bytes()
    names = ["in/test_a.py", SPARSE_SPECIAL]
    for name in names:
        plumb(repo, "update-index", "--skip-worktree", name)
        (repo / name).unlink()
    result = compare(repo, base, None)
    found = names if HAS_CHECK_RULES else []
    assert result.changes == [Change(name, TEST.decode(), "", True) for name in found]
    assert ("TEST_FILE_DELETED" in rules(result.changes)) == HAS_CHECK_RULES
    assert result.files == {}
    assert (repo / ".git/config").read_bytes() == config


def test_sparse_checkout_without_rules_does_not_hide_deletion(repo: Path) -> None:
    """設定だけを有効にしても、範囲の定義がなければ除外と認めない。"""
    write(repo, "tests/test_a.py", TEST.decode())
    base = commit_worktree(repo)
    plumb(repo, "config", "core.sparseCheckout", "true")
    plumb(repo, "update-index", "--skip-worktree", "tests/test_a.py")
    (repo / "tests/test_a.py").unlink()
    found = rules(compare(repo, base, None).changes)
    assert ("TEST_FILE_DELETED" in found) == HAS_CHECK_RULES


def test_old_git_without_check_rules_still_compares(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """範囲を判定できない Git では、ディスクにあるファイルの変更だけを検出する。"""
    base = sparse_repo(repo)
    write(repo, "out/test_b.py", WEAK.decode())
    run_git = repository.run_git
    calls: list[tuple[str, ...]] = []

    def old_git(
        root: Path, *args: str, **options: dict[str, str] | bytes | None
    ) -> subprocess.CompletedProcess[bytes]:
        if args[0] == "sparse-checkout":
            calls.append(args)
            # 未対応の副コマンドと同じ失敗を、本物の Git に起こさせる。
            args = ("sparse-checkout", "no-such-command")
        return run_git(root, *args, **options)

    monkeypatch.setattr(repository, "run_git", old_git)
    assert [change.path for change in compare(repo, base, None).changes] == ["out/test_b.py"]
    assert calls == [("sparse-checkout", "check-rules", "-z")]


def test_repository_path_that_is_not_utf8(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """APFS には UTF-8 でない名前を置けないため、Git が返すパスだけを置き換える。"""
    # Windows の os.fsdecode は厳格な UTF-8 を使うため、非 ASCII の UTF-8 パスで同じ経路を検証する。
    top = "C:/acv-日本語".encode() if sys.platform == "win32" else b"/acv-none-\xff"
    run_git, mkstemp = repository.run_git, repository.tempfile.mkstemp
    used: list[Path] = []

    def fake_git(
        root: Path, *args: str, **options: dict[str, str] | bytes | None
    ) -> subprocess.CompletedProcess[bytes]:
        if args[0] == "rev-parse":
            path = top + (b"\n" if "--show-toplevel" in args else b"/.git\n")
            return subprocess.CompletedProcess(args, 0, path, b"")
        return run_git(repo, *args, **options)

    def fake_mkstemp(prefix: str, dir: Path) -> tuple[int, str]:
        used.append(dir)
        return mkstemp(prefix=prefix, dir=repo / ".git")

    write(repo, "a.py", "x\n")
    commit = commit_worktree(repo)
    monkeypatch.setattr(repository, "run_git", fake_git)
    monkeypatch.setattr(repository, "resolve", lambda root, ref: commit)
    monkeypatch.setattr(repository.tempfile, "mkstemp", fake_mkstemp)
    result = compare(repo, "HEAD", None)
    assert result.changes == []
    assert result.root == Path(os.fsdecode(top))
    assert used == [result.root / ".git"]


@pytest.mark.parametrize("kind", ["autocrlf", "filter"])
def test_converted_file_is_compared_after_conversion(repo: Path, kind: str) -> None:
    """判定には変換後の内容を使い、コマンドへ渡す内容はディスクのまま残す。"""
    if kind == "autocrlf":
        plumb(repo, "config", "core.autocrlf", "true")
        disk, clean = b"a\r\nb\r\n", "a\nb\n"
    else:
        script = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read().{}())"
        for name, method in (("clean", "lower"), ("smudge", "upper")):
            command = f'"{Path(sys.executable).as_posix()}" -c "{script.format(method)}"'
            plumb(repo, "config", f"filter.case.{name}", command)
        write(repo, ".gitattributes", "LICENSE filter=case\n")
        disk, clean = b"ABC\n", "abc\n"
    (repo / "LICENSE").write_bytes(disk)
    base = commit_worktree(repo)
    result = compare(repo, base, None)
    assert result.changes == []
    assert result.files["LICENSE"] == disk
    (repo / "LICENSE").write_bytes(disk * 2)
    result = compare(repo, base, None)
    assert result.changes == [Change("LICENSE", clean, clean * 2, False)]
    assert result.files["LICENSE"] == disk * 2


def test_nested_repository_without_commits_is_explained(repo: Path, capsys) -> None:
    base = commit_files(repo, {b"a.py": b"x\n"})
    plumb(repo, "init", "-q", "nested")
    with pytest.raises(VerificationError, match="nested") as error:
        compare(repo, base, None)
    assert str(error.value).startswith(BAD_WORKTREE)
    assert "\n" not in str(error.value)
    assert main(["check", "--base", base]) == 2
    assert "nested" in capsys.readouterr().err
    assert not list((repo / ".git").glob("acv-index-*"))


# --- 終了コード・差分計算・時間切れ ---


def test_unexpected_error_is_not_a_finding(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys, caplog
) -> None:
    def broken(*args: object, **options: object) -> None:
        raise RuntimeError("壊れた")

    monkeypatch.setattr("agent_change_verifier.cli.compare", broken)
    assert main(["check", "--base", "HEAD"]) == 2
    assert capsys.readouterr().out == ""
    assert "RuntimeError" in caplog.text


def test_unsupported_files_are_not_diffed(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(change: Change) -> None:
        raise AssertionError(change.path)

    monkeypatch.setattr("agent_change_verifier.rules.added_lines", fail)
    assert inspect([Change("package-lock.json", "a\n", "b\n", False)]) == []


def test_posix_timeout_kills_process_group(monkeypatch: pytest.MonkeyPatch) -> None:
    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(criteria.sys, "platform", "linux")
    monkeypatch.setattr(criteria.signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(criteria.os, "killpg", lambda *args: killed.append(args), raising=False)
    stop_tree(SimpleNamespace(pid=123))
    assert killed == [(123, 9)]


@pytest.mark.parametrize(
    ("platform", "error"),
    [("linux", ProcessLookupError), ("darwin", PermissionError), ("win32", PermissionError)],
)
def test_exit_right_after_timeout_is_still_a_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, error: type[OSError]
) -> None:
    """時間切れから停止までの間に終了したコマンドを、起動の失敗と報告しない。"""
    attempts: list[object] = []

    def gone(*args: object) -> None:
        attempts.append(args)
        raise error()

    monkeypatch.setattr(criteria.sys, "platform", platform)
    monkeypatch.setattr(criteria.signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(criteria.os, "killpg", gone, raising=False)
    monkeypatch.setattr(criteria.subprocess, "run", lambda *args, **options: None)
    monkeypatch.setattr(criteria.subprocess.Popen, "kill", gone)
    command = (sys.executable, "-c", "import time; time.sleep(0.5)")
    condition = Criterion("c", "d", "command", "error", command=command, timeout=0.05)
    result = evaluate([condition], Comparison(tmp_path, {}, []), True)[0]
    assert result.status == "failed"
    assert "0.05" in result.evidence
    assert len(attempts) == 1


@pytest.mark.parametrize("reaped", [False, True])
def test_stopping_a_finished_process_is_harmless(reaped: bool) -> None:
    """終了済みのグループへの killpg は、OS と回収の前後で結果が変わる。"""
    with subprocess.Popen(
        [sys.executable, "-c", ""], stdout=subprocess.PIPE, start_new_session=True
    ) as process:
        assert process.stdout is not None
        process.stdout.read()
        if reaped:
            process.wait()
        else:
            # 終了していて、まだ回収していない状態にする。
            time.sleep(0.2)
        stop_tree(process)


# --- Windows の予約名 ---


@pytest.mark.parametrize(
    "name",
    ["NUL", "con", "CON.txt", "aux.py", "a/PRN/b.py", "a/nul.tar.gz", "COM1", "lpt9.log"]
    + ["NUL ", "NUL.", "NUL .txt", "NUL:x", "COM¹", "CONIN$"],
)
def test_device_name_is_not_written_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """装置へ書き込む前に止め、先に並ぶ安全なファイルも書き出さない。"""
    monkeypatch.setattr(criteria.sys, "platform", "win32")
    condition = Criterion("c", "d", "command", "error", command=(sys.executable, "-c", ""))
    comparison = Comparison(tmp_path, {"a.py": b"", name: b""}, [])
    monkeypatch.setattr(Path, "write_bytes", lambda *args: pytest.fail("書き出した"))
    with pytest.raises(VerificationError) as error:
        evaluate([condition], comparison, True)
    assert str(error.value) == f"{RESERVED_NAME}: {name}"


@pytest.mark.parametrize(
    "name", ["console.py", "auxiliary/a.py", "COM0", "COM10", "LPT", "null.txt", "a.nul", ".con"]
)
def test_similar_names_are_not_devices(name: str) -> None:
    assert not is_device_name(name)


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_device_names_are_ordinary_files_on_posix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    """Windows で動かしても装置を開かないよう、書き込みは記録だけにする。"""
    written: list[str] = []
    monkeypatch.setattr(criteria.sys, "platform", platform)
    monkeypatch.setattr(Path, "write_bytes", lambda path, data: written.append(path.name))
    condition = Criterion("c", "d", "command", "error", command=(sys.executable, "-c", ""))
    result = evaluate([condition], Comparison(tmp_path, {"aux.py": b"", "NUL": b""}, []), True)[0]
    assert result.status == "passed"
    assert written == ["aux.py", "NUL"]


@pytest.mark.parametrize("failure", [None, FileNotFoundError()])
def test_windows_timeout_kills_process_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd, failure: OSError | None
) -> None:
    """taskkill が使えなくても時間切れとして扱い、標準出力へ何も書かない。"""
    calls: list[tuple[list[str], dict[str, object]]] = []
    killed: list[int] = []
    kill = subprocess.Popen.kill

    def fake_run(args: list[str], **options: object) -> None:
        calls.append((args, options))
        if failure:
            raise failure

    def spy_kill(process: subprocess.Popen[bytes]) -> None:
        killed.append(process.pid)
        kill(process)

    monkeypatch.setattr(criteria.sys, "platform", "win32")
    monkeypatch.setattr(criteria.subprocess, "run", fake_run)
    monkeypatch.setattr(criteria.subprocess.Popen, "kill", spy_kill)
    command = (sys.executable, "-c", "import time; time.sleep(10)")
    condition = Criterion("c", "d", "command", "error", command=command, timeout=0.05)
    result = evaluate([condition], Comparison(tmp_path, {}, []), True)[0]
    assert result.status == "failed"
    assert "0.05" in result.evidence
    assert len(killed) == 1
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "check": False}
    taskkill = criteria._resolve_taskkill_executable()
    assert calls == [([taskkill, "/F", "/T", "/PID", str(killed[0])], quiet)]
    assert capfd.readouterr() == ("", "")
