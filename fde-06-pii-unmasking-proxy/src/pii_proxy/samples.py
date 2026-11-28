"""A labeled corpus for measuring detection: true SSNs and cards in many formats, and
the HARD NEGATIVES that break naive regexes (phone numbers, ZIP+4, IBANs, ISBNs,
invalid SSN ranges, Luhn-failing and brand-less numbers, bare 9-digit account numbers).

Some negatives are honestly ambiguous: a 16-digit invoice number that starts with 4 and
happens to pass Luhn looks exactly like a Visa card. We label it "not PII" and accept
that the detector masks it: over-masking costs a little answer quality, a miss costs a
compliance incident.
"""

from __future__ import annotations

import random

from .detect import luhn_ok


def _card(rng: random.Random, prefix: str, length: int) -> str:
    while True:
        body = prefix + "".join(rng.choice("0123456789") for _ in range(length - len(prefix) - 1))
        for c in "0123456789":
            if luhn_ok(body + c):
                return body + c


def _grouped(d: str, sep: str) -> str:
    if len(d) == 15:
        return f"{d[:4]}{sep}{d[4:10]}{sep}{d[10:]}"
    if len(d) == 14:
        return f"{d[:4]}{sep}{d[4:10]}{sep}{d[10:]}" if sep else d
    return sep.join(d[i:i + 4] for i in range(0, len(d), 4))


def corpus(n: int = 400, seed: int = 11) -> list[tuple[str, list[tuple[str, str]], str]]:
    """Returns (text, [(kind, digits), ...], category)."""
    rng = random.Random(seed)
    brands = [("4", 16), ("4", 13), ("51", 16), ("55", 16), ("2221", 16), ("2720", 16), ("34", 15), ("37", 15),
              ("6011", 16), ("65", 16), ("3530", 16), ("36", 14), ("4", 19)]
    out: list[tuple[str, list[tuple[str, str]], str]] = []

    def ssn_parts() -> tuple[str, str, str]:
        return f"{rng.randint(1, 665):03d}".replace("000", "001"), f"{rng.randint(1, 99):02d}", f"{rng.randint(1, 9999):04d}"

    for _ in range(n):
        r = rng.random()
        if r < 0.22:
            prefix, length = rng.choice(brands)
            d = _card(rng, prefix, length)
            sep = rng.choice(["", " ", "-"]) if length in (15, 16) else ""
            out.append((rng.choice([
                f"Please charge my card {_grouped(d, sep)} for the renewal.",
                f"card on file: {_grouped(d, sep)}, exp 08/29",
                f"Customer read out {_grouped(d, sep)} over the phone.",
            ]), [("CARD", d)], f"card:{prefix}/{length}"))
        elif r < 0.40:
            a, g, s = ssn_parts()
            if a == "666":
                a = "665"
            form = rng.choice(["dash", "space", "bare"])
            text = {"dash": f"SSN {a}-{g}-{s} verified by agent.",
                    "space": f"Her social security number is {a} {g} {s}.",
                    "bare": f"Applicant ssn: {a}{g}{s}, income attached."}[form]
            out.append((text, [("SSN", a + g + s)], f"ssn:{form}"))
        elif r < 0.48:
            d = _card(rng, "4", 16)
            a, g, s = ssn_parts()
            if a == "666":
                a = "665"
            out.append((f"Verified SSN {a}-{g}-{s}; refund to {_grouped(d, ' ')}.", [("SSN", a + g + s), ("CARD", d)], "mixed"))
        else:
            kind = rng.choice(["phone", "phone_paren", "zip4", "date", "order_nobrand", "luhn_fail", "invalid_ssn",
                               "itin", "bare9", "iban", "isbn", "tracking", "invoice_visa_like", "amount"])
            text = {
                "phone": f"Call me at {rng.randint(200, 989)}-{rng.randint(200, 999)}-{rng.randint(1000, 9999)}.",
                "phone_paren": f"Office: ({rng.randint(200, 989)}) {rng.randint(200, 999)}-{rng.randint(1000, 9999)}",
                "zip4": f"Ship to Boston, MA {rng.randint(10000, 99999)}-{rng.randint(1000, 9999)}.",
                "date": f"Due on 2026-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d} at 17:00.",
                "order_nobrand": f"Order {_grouped(_card(rng, rng.choice(['1', '7', '8', '9']), 16), ' ')} has shipped.",
                "luhn_fail": f"Reference 4{''.join(rng.choice('0123456789') for _ in range(14))}{rng.choice('0123456789')} is pending.",
                "invalid_ssn": f"Test value {rng.choice(['000', '666'])}-{rng.randint(10, 99)}-{rng.randint(1000, 9999)} in the form.",
                "itin": f"ITIN 9{rng.randint(10, 99)}-{rng.randint(70, 88)}-{rng.randint(1000, 9999)} on file.",
                "bare9": f"Account number {rng.randint(100000000, 665999999)} is overdue.",
                "iban": f"IBAN DE{rng.randint(10, 99)} {' '.join(str(rng.randint(1000, 9999)) for _ in range(4))} {rng.randint(10, 99)}",
                "isbn": f"See ISBN 978-{rng.randint(0, 9)}-{rng.randint(10, 99)}-{rng.randint(100000, 999999)}-{rng.randint(0, 9)}.",
                "tracking": f"Tracking 1Z{rng.randint(100, 999)}AA{rng.randint(10**9, 10**10 - 1)}.",
                "invoice_visa_like": f"Invoice {_grouped(_card(rng, '4', 16), '')} is attached.",
                "amount": f"Total due: {rng.randint(1000, 999999):,}.{rng.randint(10, 99)} USD",
            }[kind]
            out.append((text, [], f"neg:{kind}"))
    # Fix: "luhn_fail" must really fail Luhn.
    fixed = []
    for text, labels, cat in out:
        if cat == "neg:luhn_fail":
            num = text.split()[1]
            if luhn_ok(num):
                num = num[:-1] + str((int(num[-1]) + 1) % 10)
                text = f"Reference {num} is pending."
        fixed.append((text, labels, cat))
    return fixed
