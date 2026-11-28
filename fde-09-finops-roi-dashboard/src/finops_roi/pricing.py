"""Turning usage into cost with a versioned price book.

Prices change (a provider cut output prices on 2026-05-15 in our example). The rate that
applies is the one in force at the moment of the call, not today's rate and not the rate
at the start of the month. Getting this wrong is the most common reason a dashboard
disagrees with the invoice.
"""

from __future__ import annotations

import json
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from .money import pico_from_usd, token_cost_pico


@dataclass(frozen=True)
class Rate:
    model: str
    provider: str
    effective: date
    input: Decimal
    output: Decimal
    cached_input: Decimal
    cache_write: Decimal
    batch_discount: Decimal


class PriceBook:
    def __init__(self, path: Path):
        d = json.loads(path.read_text())
        self.rates: dict[str, list[Rate]] = {}
        for m in d["models"]:
            r = Rate(m["model"], m["provider"], date.fromisoformat(m["effective"]),
                     *(Decimal(m[k]) for k in ("input", "output", "cached_input", "cache_write", "batch_discount")))
            self.rates.setdefault(r.model, []).append(r)
        for v in self.rates.values():
            v.sort(key=lambda r: r.effective)
        self.api = {k: Decimal(v) for k, v in d["api"].items()}
        self.shared = {k: (pico_from_usd(v["usd"]), v["allocate_by"]) for k, v in d["shared_monthly"].items()}
        self.seat_month = pico_from_usd(d.get("seats", {}).get("usd_per_user_month", "0"))
        pm = d.get("platform_monthly", {})
        self.platform_month = pico_from_usd(pm.get("usd", "0"))
        self.platform_from = date.fromisoformat(pm["from"]) if "from" in pm else date.min

    def rate(self, model: str, on: date) -> Rate:
        versions = self.rates.get(model)
        if not versions:
            raise KeyError(f"no price for model {model!r}")
        i = bisect_right([r.effective for r in versions], on) - 1
        if i < 0:
            raise KeyError(f"no price for {model!r} on {on}")
        return versions[i]

    def llm_cost_pico(self, model: str, on: date, input_tokens: int, output_tokens: int,
                      cached_input_tokens: int = 0, cache_write_tokens: int = 0, batch: bool = False) -> int:
        """`input_tokens` excludes cached and cache-write tokens (they're billed separately)."""
        r = self.rate(model, on)
        cost = (token_cost_pico(input_tokens, r.input) + token_cost_pico(output_tokens, r.output)
                + token_cost_pico(cached_input_tokens, r.cached_input) + token_cost_pico(cache_write_tokens, r.cache_write))
        if batch and r.batch_discount:
            cost = int(Decimal(cost) * (1 - r.batch_discount))
        return cost

    def api_cost_pico(self, unit: str, quantity: int) -> int:
        return pico_from_usd(self.api[unit] * quantity)
