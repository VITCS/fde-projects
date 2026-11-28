"""Exact money. Floats can't add up a million token costs and land on the invoice total.

Costs are integers in pico-dollars (1e-12 USD): `tokens × price per million tokens` is then
an exact integer for any price with up to 6 decimals. Nothing is rounded until the very
end, and then cents are allocated with the largest-remainder method so the department
totals add up to the grand total EXACTLY. A finance team checks that first.
"""

from __future__ import annotations

from decimal import Decimal

PICO = 10**12            # pico-USD per USD
PICO_PER_CENT = 10**10


def pico_from_usd(usd: str | Decimal) -> int:
    v = Decimal(str(usd)) * PICO
    if v != v.to_integral_value():
        raise ValueError(f"{usd} has more precision than a pico-dollar")
    return int(v)


def token_cost_pico(tokens: int, usd_per_mtok: str | Decimal) -> int:
    """tokens × (USD per 1M tokens) = pico-USD, exactly."""
    v = Decimal(tokens) * Decimal(str(usd_per_mtok)) * (PICO // 10**6)
    if v != v.to_integral_value():
        raise ValueError("price has more than 6 decimals")
    return int(v)


def to_cents_exact(parts: dict[str, int]) -> dict[str, int]:
    """Round each pico amount to cents so the rounded parts sum to the rounded total.

    Largest remainder (Hamilton): floor everyone, then hand the leftover cents to the
    parts with the biggest remainders. Ties broken by name, so it's deterministic.
    """
    total_cents = round(sum(parts.values()) / PICO_PER_CENT)
    floors = {k: v // PICO_PER_CENT for k, v in parts.items()}
    left = total_cents - sum(floors.values())
    order = sorted(parts, key=lambda k: (-(parts[k] % PICO_PER_CENT), k))
    for k in order[: max(0, left)]:
        floors[k] += 1
    return floors


def allocate(total_pico: int, weights: dict[str, int]) -> dict[str, int]:
    """Split a shared cost (a GPU node, a vector DB) in proportion to usage, exactly."""
    if not weights or sum(weights.values()) == 0:
        return {}
    w = sum(weights.values())
    shares = {k: total_pico * v // w for k, v in weights.items()}
    left = total_pico - sum(shares.values())
    order = sorted(weights, key=lambda k: (-((total_pico * weights[k]) % w), k))
    for k in order[:left]:
        shares[k] += 1
    return shares


def usd(pico: int) -> str:
    return f"${pico / PICO:,.2f}"
