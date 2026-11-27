"""Decoding (and, for tests and sample data, encoding) mainframe field formats.

Mainframe files are NOT text files. One record mixes several byte formats:

  PIC X(n)              EBCDIC characters        b'\\xC1\\xC2'      -> "AB"
  PIC 9(n)              zoned decimal digits     b'\\xF4\\xF2'      -> 42
  PIC S9(n)             zoned, sign in last byte b'\\xF4\\xD2'      -> -42   ("overpunch")
  PIC S9(n) COMP-3      packed decimal           b'\\x04\\x2D'      -> -42   (2 digits per byte)
  PIC S9(n) COMP        big-endian binary        b'\\xFF\\xD6'      -> -42

Money is always returned as decimal.Decimal, never float: 0.1 + 0.2 != 0.3 in floats.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import BinaryIO, Iterator

# cp037 = EBCDIC "US/Canada". Other shops use cp500 (international) or cp1140
# (cp037 + euro sign). Ask the mainframe team which CCSID their data uses.
DEFAULT_CODEPAGE = "cp037"


class BadData(ValueError):
    """A field's bytes don't match its declared format (we report, never guess)."""


# ---------------------------------------------------------------- decoders --
def decode_alnum(raw: bytes, codepage: str = DEFAULT_CODEPAGE) -> str:
    # LOW-VALUES (all 0x00) and HIGH-VALUES (all 0xFF) are COBOL's "nothing here".
    if not raw.strip(b"\x00") or not raw.strip(b"\xff"):
        return ""
    return raw.decode(codepage).rstrip()


def decode_zoned(raw: bytes, scale: int = 0, signed: bool = False) -> Decimal:
    """Each byte = zone nibble (F) + digit nibble. The LAST byte's zone carries the sign:
    C or F = positive, D = negative. So -42 is F4 D2, which looks like "4K" in EBCDIC."""
    digits = 0
    for i, byte in enumerate(raw):
        zone, digit = byte >> 4, byte & 0x0F
        if digit > 9 or (i < len(raw) - 1 and zone != 0xF):
            raise BadData(f"not a zoned decimal: {raw.hex()}")
        digits = digits * 10 + digit
    sign_zone = raw[-1] >> 4
    if sign_zone not in (0xF, 0xC, 0xD):
        raise BadData(f"bad zoned sign {sign_zone:X} in {raw.hex()}")
    negative = signed and sign_zone == 0xD
    return Decimal(-digits if negative else digits).scaleb(-scale)


def decode_packed(raw: bytes, scale: int = 0) -> Decimal:
    """COMP-3: two digits per byte, sign in the final nibble (C=+, D=-, F=unsigned).
    S9(7)V99 COMP-3 is 9 digits + sign = 10 nibbles = 5 bytes."""
    hex_str = raw.hex()
    digits, sign = hex_str[:-1], hex_str[-1]
    if not digits.isdigit() or sign not in "cdf":
        raise BadData(f"not packed decimal: {hex_str}")
    value = int(digits)
    return Decimal(-value if sign == "d" else value).scaleb(-scale)


def decode_binary(raw: bytes, scale: int = 0, signed: bool = True) -> Decimal | int:
    """COMP / COMP-4 / BINARY: plain big-endian two's-complement integers."""
    value = int.from_bytes(raw, "big", signed=signed)
    return Decimal(value).scaleb(-scale) if scale else value


# ---------------------------------------------------------------- encoders --
# Only used to build sample data and to round-trip test the decoders.
def encode_alnum(text: str, length: int, codepage: str = DEFAULT_CODEPAGE) -> bytes:
    return text[:length].ljust(length).encode(codepage)


def encode_zoned(value: Decimal | int, length: int, scale: int = 0, signed: bool = False) -> bytes:
    n = int(Decimal(value).scaleb(scale))
    digits = str(abs(n)).rjust(length, "0")
    if len(digits) > length:
        raise ValueError(f"{value} does not fit in {length} digits")
    out = bytearray(0xF0 | int(d) for d in digits)
    if signed:
        out[-1] = (0xD0 if n < 0 else 0xC0) | (out[-1] & 0x0F)
    return bytes(out)


def encode_packed(value: Decimal | int, length: int, scale: int = 0) -> bytes:
    n = int(Decimal(value).scaleb(scale))
    digits = str(abs(n)).rjust(length * 2 - 1, "0")
    if len(digits) > length * 2 - 1:
        raise ValueError(f"{value} does not fit in {length} packed bytes")
    return bytes.fromhex(digits + ("d" if n < 0 else "c"))


def encode_binary(value: int, length: int, signed: bool = True) -> bytes:
    return int(value).to_bytes(length, "big", signed=signed)


# ---------------------------------------------------------- record framing --
def read_fixed(stream: BinaryIO, lrecl: int) -> Iterator[bytes]:
    """RECFM=FB: every record is exactly LRECL bytes, no separators, no newlines."""
    while chunk := stream.read(lrecl):
        if len(chunk) != lrecl:
            raise BadData(f"trailing {len(chunk)} bytes: file is not a multiple of LRECL={lrecl}")
        yield chunk


def read_variable(stream: BinaryIO) -> Iterator[bytes]:
    """RECFM=VB as transferred with the RDW kept: each record starts with a 4-byte
    Record Descriptor Word = 2-byte big-endian length (INCLUDING the 4 bytes) + 2 zero bytes."""
    while rdw := stream.read(4):
        if len(rdw) != 4 or rdw[2:] != b"\x00\x00":
            raise BadData(f"bad RDW {rdw.hex()}: was the file transferred in TEXT mode or without RDW?")
        length = int.from_bytes(rdw[:2], "big") - 4
        body = stream.read(length)
        if len(body) != length:
            raise BadData("truncated variable-length record")
        yield body


def iter_records(path: Path, recfm: str, lrecl: int | None = None) -> Iterator[bytes]:
    """Stream records from disk with a big buffer: constant memory, even for 50 GB files."""
    with open(path, "rb", buffering=1024 * 1024) as f:
        if recfm.upper() in ("F", "FB"):
            if not lrecl:
                raise ValueError("RECFM=FB needs LRECL (the copybook's record length)")
            yield from read_fixed(f, lrecl)
        elif recfm.upper() in ("V", "VB"):
            yield from read_variable(f)
        else:
            raise ValueError(f"unsupported RECFM {recfm}")
