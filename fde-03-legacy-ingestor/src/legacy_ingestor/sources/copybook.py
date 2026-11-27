"""COBOL copybook parser + record decoder.

A copybook is the "schema" of a mainframe file: it says which bytes mean what.
Without it an EBCDIC file is just noise. We:
  1. parse the copybook into a tree of fields   (parse_copybook)
  2. compute every field's byte offset and size  (layout)
  3. decode records with that layout              (Copybook.decode)

Supported: PIC X/A/9/S9/V, numeric-edited, USAGE DISPLAY/COMP/COMP-3/COMP-4/COMP-5/BINARY,
OCCURS n, OCCURS n TO m DEPENDING ON, REDEFINES (+ business rules to pick one),
FILLER, 88-level condition names, SIGN LEADING/TRAILING SEPARATE, fixed columns 1-6/7/72.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from .ebcdic import DEFAULT_CODEPAGE, BadData, decode_alnum, decode_binary, decode_packed, decode_zoned

BINARY_USAGES = {"COMP", "COMP-4", "COMP-5", "BINARY", "COMPUTATIONAL", "COMPUTATIONAL-4", "COMPUTATIONAL-5"}
PACKED_USAGES = {"COMP-3", "PACKED-DECIMAL", "COMPUTATIONAL-3"}
EDIT_CHARS = set("Z,.$+-*B/0CRDB")


@dataclass
class Field:
    level: int
    name: str
    pic: str | None = None
    usage: str = "DISPLAY"
    occurs: int = 1  # maximum number of occurrences
    occurs_min: int | None = None
    depending_on: str | None = None
    redefines: str | None = None
    sign_separate: bool = False
    sign_leading: bool = False
    conditions: dict[str, list[str]] = field(default_factory=dict)  # 88-levels
    children: list["Field"] = field(default_factory=list)
    # filled in by layout()
    offset: int = 0
    size: int = 0  # bytes for ONE occurrence
    kind: str = "group"  # group | alnum | edited | zoned | packed | binary
    digits: int = 0
    scale: int = 0
    signed: bool = False

    @property
    def is_filler(self) -> bool:
        return self.name.upper() == "FILLER"


# ------------------------------------------------------------------ parsing --
def _source_lines(text: str) -> list[str]:
    """Strip the fixed-format areas: cols 1-6 = sequence numbers, col 7 = indicator
    ('*' or '/' = comment), cols 8-72 = code, 73-80 = ignored. Free-format lines pass through."""
    out = []
    for line in text.splitlines():
        if not line.strip():
            continue
        if len(line) > 6 and (line[:6].strip() == "" or line[:6].isdigit()):
            if line[6] in "*/":
                continue
            out.append(line[7:72])
        elif line.lstrip().startswith("*"):
            continue
        else:
            out.append(line)
    return out


def _statements(text: str) -> list[str]:
    """Join physical lines into statements; a statement ends with a period + whitespace."""
    stmts, current = [], ""
    for line in _source_lines(text):
        current += " " + line.strip()
        if re.search(r"\.\s*$", current):
            stmts.append(current.strip()[:-1].strip())
            current = ""
    if current.strip():
        stmts.append(current.strip())
    return stmts


def _expand_pic(pic: str) -> str:
    """X(5) -> XXXXX, S9(3)V9(2) -> S999V99."""
    return re.sub(r"(.)\((\d+)\)", lambda m: m.group(1) * int(m.group(2)), pic.upper())


def _parse_statement(stmt: str) -> Field | tuple[str, list[str]] | None:
    tokens = re.findall(r"'[^']*'|\"[^\"]*\"|\S+", stmt)
    if not tokens or not tokens[0].isdigit():
        return None
    level = int(tokens[0])
    if level == 66:  # RENAMES: an alias, adds no bytes
        return None
    has_name = len(tokens) > 1 and tokens[1].upper() not in {"PIC", "PICTURE", "REDEFINES", "OCCURS", "USAGE", "VALUE"}
    name = tokens[1] if has_name else "FILLER"
    rest = [t for t in tokens[2 if has_name else 1:] if t.upper() not in {"IS", "TIMES", "ON"}]

    if level == 88:  # condition name: 88 CUST-ACTIVE VALUE 'A'.
        values = [t.strip("'\"") for t in rest if t.upper() not in {"VALUE", "VALUES", "THRU", "THROUGH"}]
        return (name, values)

    f = Field(level=level, name=name)
    i = 0
    while i < len(rest):
        tok = rest[i].upper()
        if tok in ("PIC", "PICTURE"):
            f.pic = rest[i + 1]
            i += 2
        elif tok == "USAGE":
            f.usage = rest[i + 1].upper()
            i += 2
        elif tok in BINARY_USAGES | PACKED_USAGES | {"DISPLAY"}:
            f.usage = tok
            i += 1
        elif tok == "REDEFINES":
            f.redefines = rest[i + 1]
            i += 2
        elif tok == "OCCURS":
            n = int(rest[i + 1])
            i += 2
            if i < len(rest) and rest[i].upper() == "TO":  # OCCURS 1 TO 200 DEPENDING ON X
                f.occurs_min, n = n, int(rest[i + 1])
                i += 2
            f.occurs = n
            if i < len(rest) and rest[i].upper() == "DEPENDING":
                f.depending_on = rest[i + 1]
                i += 2
        elif tok == "SIGN":
            f.sign_leading = rest[i + 1].upper() == "LEADING"
            f.sign_separate = i + 2 < len(rest) and rest[i + 2].upper() == "SEPARATE"
            i += 3 if f.sign_separate else 2
        elif tok in ("VALUE", "VALUES"):  # initial values don't change the layout
            i += 2
        else:  # SYNC, JUSTIFIED, INDEXED BY ..., KEY ... : no effect on decoding
            i += 1
    return f


def parse_copybook(text: str) -> Field:
    """Build the field tree. Several 01-levels become children of a synthetic root."""
    root = Field(level=0, name="ROOT")
    stack: list[Field] = [root]
    last: Field | None = None
    for stmt in _statements(text):
        parsed = _parse_statement(stmt)
        if parsed is None:
            continue
        if isinstance(parsed, tuple):  # 88-level belongs to the field just above it
            if last is not None:
                last.conditions[parsed[0]] = parsed[1]
            continue
        lvl = 1 if parsed.level == 77 else parsed.level
        while stack[-1].level >= lvl:
            stack.pop()
        stack[-1].children.append(parsed)
        stack.append(parsed)
        last = parsed
    _classify(root)
    _layout(root, 0)
    return root.children[0] if len(root.children) == 1 else root


# ------------------------------------------------------------------- layout --
def _classify(f: Field) -> None:
    for c in f.children:
        _classify(c)
    if f.children or not f.pic:
        f.kind = "group"
        return
    pic = _expand_pic(f.pic)
    f.signed = pic.startswith("S")
    body = pic.lstrip("S")
    if "P" in body:
        raise NotImplementedError(f"{f.name}: PIC with P (scaling) is not supported")
    if any(c in body for c in "XA"):
        f.kind, f.size = "alnum", len(body)
        return
    if f.usage == "DISPLAY" and any(c in EDIT_CHARS - {"0"} for c in body.replace("V", "")):
        f.kind, f.size = "edited", len(body)  # report formats like ZZ,ZZ9.99- : decode as text
        return
    int_part, _, frac = body.partition("V")
    f.digits = (int_part + frac).count("9")
    f.scale = frac.count("9")
    if f.usage in PACKED_USAGES:
        f.kind, f.size = "packed", f.digits // 2 + 1
    elif f.usage in BINARY_USAGES:
        f.kind = "binary"
        f.size = 2 if f.digits <= 4 else 4 if f.digits <= 9 else 8
    else:
        f.kind = "zoned"
        f.size = f.digits + (1 if f.sign_separate else 0)


def _layout(f: Field, offset: int) -> int:
    """Assign offsets. Returns the size of one occurrence. REDEFINES reuse the
    redefined field's offset; OCCURS multiply; ODO uses the maximum."""
    f.offset = offset
    if f.kind != "group":
        return f.size
    pos, end, by_name = offset, offset, {}
    for c in f.children:
        start = by_name[c.redefines].offset if c.redefines else pos
        c_size = _layout(c, start)
        by_name[c.name] = c
        c_end = start + c_size * c.occurs
        end = max(end, c_end)
        if not c.redefines:
            pos = c_end
    f.size = end - offset
    return f.size


def walk(f: Field, depth: int = 0):
    yield f, depth
    for c in f.children:
        yield from walk(c, depth + 1)


def layout_table(f: Field) -> str:
    """Human-readable layout (1-based offsets, like mainframe documentation)."""
    rows = ["LVL  NAME                          START  LEN  TYPE            OCCURS"]
    for node, depth in walk(f):
        if node.level == 0:
            continue
        typ = node.kind if node.kind == "group" else f"{node.kind}{'(S)' if node.signed else ''}" + (f" .{node.scale}" if node.scale else "")
        occ = f"{node.occurs_min}..{node.occurs} DEP {node.depending_on}" if node.depending_on else (str(node.occurs) if node.occurs > 1 else "")
        red = f"  REDEFINES {node.redefines}" if node.redefines else ""
        rows.append(f"{node.level:02d}   {'  ' * (depth - 1)}{node.name:<{30 - 2 * (depth - 1)}}{node.offset + 1:>5}{node.size:>5}  {typ:<15} {occ}{red}")
    return "\n".join(rows)


# ----------------------------------------------------------------- decoding --
RedefinesRule = Callable[[dict[str, Any]], bool]


class Copybook:
    """A parsed copybook that can decode records.

    redefines_rules: which REDEFINES alternative applies to a record. That is
    BUSINESS logic, not something the bytes can tell you, e.g.
        {"CUST-ADDRESS-FOREIGN": lambda rec: rec["CUST-ADDR-TYPE"] == "F"}
    Without a rule, the original (redefined) layout is used.
    """

    def __init__(self, root: Field, codepage: str = DEFAULT_CODEPAGE, redefines_rules: dict[str, RedefinesRule] | None = None):
        self.root = root
        self.codepage = codepage
        self.rules = redefines_rules or {}
        self.lrecl = root.size

    @classmethod
    def from_file(cls, path: Path, **kw) -> "Copybook":
        return cls(parse_copybook(Path(path).read_text()), **kw)

    def decode(self, raw: bytes) -> tuple[dict[str, Any], list[str]]:
        """Returns (record, problems). A bad field becomes None plus a problem
        message: we never silently drop a whole record because of one field."""
        out: dict[str, Any] = {}
        problems: list[str] = []
        self._decode_group(self.root, raw, 0, out, problems)
        return out, problems

    def _decode_group(self, g: Field, raw: bytes, pos: int, out: dict, problems: list) -> int:
        starts: dict[str, int] = {}
        for c in g.children:
            if c.redefines:
                continue  # handled together with the field it redefines
            alternatives = [a for a in g.children if a.redefines == c.name]
            chosen = next((a for a in alternatives if a.name in self.rules and self._safe_rule(a.name, out)), c)
            starts[c.name] = pos
            pos = self._decode_field(chosen, raw, pos, out, problems)
            # The redefined area always occupies the ORIGINAL item's size.
            if chosen is not c:
                pos = starts[c.name] + c.size * c.occurs
        return pos

    def _safe_rule(self, name: str, rec: dict) -> bool:
        try:
            return bool(self.rules[name](rec))
        except Exception:
            return False

    def _decode_field(self, f: Field, raw: bytes, pos: int, out: dict, problems: list) -> int:
        count = f.occurs
        if f.depending_on:  # ODO: the real count was decoded earlier in this record
            dep = out.get(f.depending_on)
            count = max(f.occurs_min or 0, min(int(dep or 0), f.occurs))
        if f.kind == "alnum" and f.size == 1 and (f.occurs > 1 or f.depending_on):
            # PIC X OCCURS n is really a string: decode the whole run at once (keeps inner spaces).
            if not f.is_filler:
                out[f.name] = decode_alnum(raw[pos:pos + count], self.codepage)
            return pos + count
        values = []
        for _ in range(count):
            if f.kind == "group":
                item: dict[str, Any] = {}
                pos = self._decode_group(f, raw, pos, item, problems)
                values.append(item)
            else:
                values.append(self._decode_elementary(f, raw[pos:pos + f.size], problems))
                pos += f.size
        if f.is_filler:
            return pos
        if f.occurs == 1 and not f.depending_on:
            if f.kind == "group":
                out.update(values[0])  # flatten groups: COBOL names are unique anyway
            else:
                out[f.name] = values[0]
        elif f.kind == "alnum" and f.size == 1:
            out[f.name] = "".join(v or "" for v in values).rstrip()  # PIC X OCCURS n = a string
        elif f.kind == "group" and len(f.children) == 1 and f.children[0].kind != "group":
            out[f.name] = [v.get(f.children[0].name) for v in values]
        else:
            out[f.name] = values
        return pos

    def _decode_elementary(self, f: Field, b: bytes, problems: list) -> Any:
        if len(b) < f.size:
            problems.append(f"{f.name}: record too short")
            return None
        try:
            if f.kind in ("alnum", "edited"):
                return decode_alnum(b, self.codepage)
            if f.kind == "packed":
                return decode_packed(b, f.scale)
            if f.kind == "binary":
                return decode_binary(b, f.scale, signed=f.signed)
            if f.sign_separate:  # e.g. '+0042' or '0042-'
                sign_b, digits_b = (b[:1], b[1:]) if f.sign_leading else (b[-1:], b[:-1])
                value = decode_zoned(digits_b, f.scale)
                return -value if sign_b.decode(self.codepage) == "-" else value
            return decode_zoned(b, f.scale, f.signed)
        except BadData as e:
            problems.append(f"{f.name}: {e}")
            return None


def to_jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: to_jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [to_jsonable(v) for v in value]
    return value
