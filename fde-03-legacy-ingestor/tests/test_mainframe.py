"""Mainframe formats: EBCDIC, zoned/packed/binary numbers, record framing, copybooks."""

import io
from decimal import Decimal
from pathlib import Path

import pytest

from legacy_ingestor.sources.copybook import Copybook, parse_copybook
from legacy_ingestor.sources.ebcdic import (
    BadData, decode_alnum, decode_binary, decode_packed, decode_zoned,
    encode_alnum, encode_binary, encode_packed, encode_zoned, read_fixed, read_variable,
)

COPYBOOKS = Path(__file__).resolve().parents[1] / "samples" / "copybooks"


def test_known_byte_patterns():
    assert decode_alnum(b"\xc8\xc5\xd3\xd3\xd6\x40\x40") == "HELLO"  # EBCDIC, trailing spaces trimmed
    assert decode_alnum(b"\x00\x00\x00") == ""  # LOW-VALUES
    assert decode_packed(b"\x04\x2d") == Decimal(-42)  # 0 4 2 D
    assert decode_packed(b"\x12\x34\x5c", scale=2) == Decimal("123.45")
    assert decode_zoned(b"\xf4\xd2", signed=True) == Decimal(-42)  # overpunch: D = negative
    assert decode_binary(b"\xff\xd6") == -42


@pytest.mark.parametrize("value", [Decimal("0"), Decimal("12345.67"), Decimal("-0.01"), Decimal("-9999999.99")])
def test_round_trips(value):
    assert decode_packed(encode_packed(value, 5, scale=2), scale=2) == value
    assert decode_zoned(encode_zoned(value, 9, scale=2, signed=True), scale=2, signed=True) == value
    assert decode_binary(encode_binary(int(value * 100), 4), scale=2) == value


def test_bad_bytes_are_reported_not_guessed():
    with pytest.raises(BadData):
        decode_packed(b"\x12\x3a")  # 'a' is not a digit nibble
    with pytest.raises(BadData):
        decode_zoned(b"\xc1\xc2")  # letters 'AB', not digits


def test_record_framing():
    assert list(read_fixed(io.BytesIO(b"AAAABBBB"), 4)) == [b"AAAA", b"BBBB"]
    with pytest.raises(BadData):
        list(read_fixed(io.BytesIO(b"AAAABB"), 4))  # not a multiple of LRECL
    vb = b"\x00\x07\x00\x00abc" + b"\x00\x05\x00\x00z"
    assert list(read_variable(io.BytesIO(vb))) == [b"abc", b"z"]
    with pytest.raises(BadData):
        list(read_variable(io.BytesIO(b"abc\nxyz\n")))  # transferred in text mode: no RDW


def test_customer_copybook_layout():
    root = parse_copybook((COPYBOOKS / "CUSTMAST.cpy").read_text())
    assert root.size == 173  # LRECL
    fields = {f.name: f for f in _walk(root)}
    assert fields["BALANCE"].offset == 105 and fields["BALANCE"].size == 6 and fields["BALANCE"].kind == "packed"
    assert fields["CUST-ADDRESS-FOREIGN"].offset == fields["CUST-ADDRESS"].offset  # REDEFINES shares bytes
    assert fields["PHONE-NUMBERS"].occurs == 3
    assert fields["STATUS-CODE"].conditions["STATUS-DELINQUENT"] == ["D"]  # 88-level


def test_redefines_rule_and_bad_field():
    cb = Copybook.from_file(COPYBOOKS / "CUSTMAST.cpy", redefines_rules={"CUST-ADDRESS-FOREIGN": lambda r: r["CUST-ADDR-TYPE"] == "F"})
    rec = (encode_zoned(1, 8) + encode_alnum("P", 1) + encode_alnum("ANNA", 30) + encode_alnum("F", 1)
           + encode_alnum("1 HIGH ST", 30) + encode_alnum("IRELAND", 20) + encode_alnum("D02 X285", 7)
           + encode_zoned(20200101, 8) + b"\xff" * 6 + encode_packed(Decimal(500), 5, 2)
           + encode_binary(700, 2) + encode_zoned(Decimal("-1.50"), 7, 2, True) + encode_zoned(0, 1)
           + encode_alnum("", 36) + encode_alnum("A", 1) + b"\x00" * 10)
    out, problems = cb.decode(rec)
    assert out["FADDR-COUNTRY"] == "IRELAND" and "ADDR-CITY" not in out
    assert out["BALANCE"] is None and problems and problems[0].startswith("BALANCE")  # quarantined, not crashed
    assert out["LAST-TXN-AMT"] == Decimal("-1.50") and out["STATUS-CODE"] == "A"


def test_occurs_depending_on():
    cb = Copybook.from_file(COPYBOOKS / "TXNHIST.cpy")
    memo = "OD FEE CHG"
    rec = encode_zoned(42, 8) + encode_zoned(1230515, 7) + encode_alnum("FEE", 3) + encode_packed(Decimal("-35"), 5, 2) + encode_binary(len(memo), 2) + encode_alnum(memo, len(memo))
    out, problems = cb.decode(rec)
    assert not problems and out["TXN-MEMO"] == "OD FEE CHG"  # inner spaces kept
    assert out["TXN-AMOUNT"] == Decimal("-35.00")


def test_free_format_and_sign_separate():
    root = parse_copybook("01 R.\n  05 AMT PIC S9(3)V9 SIGN LEADING SEPARATE.\n  05 NAME PIC X(3).")
    cb = Copybook(root)
    out, problems = cb.decode("-1234ABC".encode("cp037"))
    assert out == {"AMT": Decimal("-123.4"), "NAME": "ABC"} and not problems


def _walk(f):
    yield f
    for c in f.children:
        yield from _walk(c)
