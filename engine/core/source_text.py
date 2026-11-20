"""Decode legacy source files: Japanese enterprise code is often Shift_JIS (cp932) or EUC-JP, not UTF-8."""

from pathlib import Path

# Strict decoders in order. EUC-JP goes before cp932: Shift_JIS bytes almost never form valid EUC-JP,
# but EUC-JP bytes often "succeed" as cp932 half-width katakana and turn into mojibake.
# shortcut: fixed try-order, switch to charset-normalizer if mixed/rare encodings (ISO-2022-JP, Big5) show up.
_ENCODINGS = ("utf-8-sig", "euc_jp", "cp932")


def decode_source(data: bytes) -> str:
    for enc in _ENCODINGS:
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def read_source(path: Path) -> str:
    return decode_source(path.read_bytes())
