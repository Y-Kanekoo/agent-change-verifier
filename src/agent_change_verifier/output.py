"""出力の境界で、壊れた文字・制御文字・ログコマンド・文字コードを安全に処理する。"""

import codecs
import io
import json
import os
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from enum import Enum
from typing import Literal, TextIO

SURROGATE = re.compile("[\ud800-\udfff]")
# タブは1行の表示を壊さないため残す。
CONTROL = re.compile("[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")
LEADING = re.compile(r"(\A|[\r\n])(\s*)::")


def _escape(match: re.Match[str]) -> str:
    code = ord(match[0])
    if 0xDC80 <= code <= 0xDCFF:
        # surrogateescape で読んだ、UTF-8 でない元のバイト。
        code -= 0xDC00
    return {10: "\\n", 13: "\\r"}.get(code, f"\\x{code:02x}" if code < 256 else f"\\u{code:04x}")


def valid(text: str) -> str:
    """対にならないサロゲートを安全な文字列表現へ置き換える。"""
    return SURROGATE.sub(_escape, text)


def one_line(text: str) -> str:
    """1行の項目から壊れた文字と制御文字（タブを除く）を無害化する。"""
    return CONTROL.sub(_escape, valid(text))


def in_actions() -> bool:
    """GitHub Actions の実行環境か。"""
    return os.environ.get("GITHUB_ACTIONS") == "true"


def log_text(text: str) -> str:
    """GitHub Actions のログで、コマンドとして解釈される並びを崩す。"""
    safe = valid(text)
    return LEADING.sub(r"\1\2: :", safe.replace("##[", "# #[")) if in_actions() else safe


def clean_value(value: object) -> object:
    """JSON / SARIF へ渡す前に、すべての文字列から対にならないサロゲートを除く。"""
    if isinstance(value, str):
        return valid(value)
    if isinstance(value, dict):
        return {clean_value(key): clean_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean_value(item) for item in value]
    return value


def clean_mapping(mapping: dict[str, object]) -> dict[str, object]:
    """辞書のキーと値から対にならないサロゲートを除く。"""
    return {valid(key): clean_value(item) for key, item in mapping.items()}


def is_utf8_stream(stream: TextIO | None = None) -> bool:
    """UTF-8 または文字列バッファ（encoding=None）なら True。空・未知の文字コードは False。"""
    target = sys.stdout if stream is None else stream
    encoding = getattr(target, "encoding", None)
    if encoding is None:
        return True
    if not encoding:
        return False
    try:
        return codecs.lookup(encoding).name == "utf-8"
    except LookupError:
        return False


def dump(
    value: object,
    *,
    ascii_only: bool = False,
    indent: int | None = 2,
    actions_safe: bool | None = None,
) -> str:
    """サロゲートを除いて JSON 化する。必要なら GitHub Actions 向けの ##[ も無害化する。"""
    text = json.dumps(clean_value(value), ensure_ascii=ascii_only, indent=indent)
    escape_actions = in_actions() if actions_safe is None else actions_safe
    return text.replace("##[", "#\\u0023[") if escape_actions else text


class _Default(Enum):
    STDOUT = 0


@contextmanager
def escape_unencodable_output() -> Iterator[None]:
    r"""端末の文字コードにない文字を \xNN などで表示し、例外による終了コード 1 を防ぐ。

    標準エラーは Python の既定で同じ動作をする。呼び出し元のプロセスに影響を残さないよう、
    終了時に元の設定へ戻す。
    """
    stream = sys.stdout
    if not isinstance(stream, io.TextIOWrapper) or stream.closed:
        yield
        return
    errors = stream.errors
    stream.reconfigure(errors="backslashreplace")
    try:
        yield
    finally:
        with suppress(OSError):
            stream.reconfigure(errors=errors)


def write(
    text: str,
    stream: TextIO | None | Literal[_Default.STDOUT] = _Default.STDOUT,
) -> None:
    """出力先の文字コードで表せない文字を backslashreplace で安全に書き出す。"""
    target = sys.stdout if stream is _Default.STDOUT else stream
    if target is None or getattr(target, "closed", False):
        return
    encoding = getattr(target, "encoding", None)
    if encoding is not None:
        try:
            codec = codecs.lookup(encoding).name if encoding else "ascii"
        except LookupError:
            codec = "ascii"
        if codec != "utf-8":
            text = text.encode(codec, errors="backslashreplace").decode(codec)
    with suppress(BrokenPipeError):
        target.write(text)
