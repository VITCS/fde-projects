"""Masking requests and restoring responses.

Token text, as the model sees it:   [[SSN:6f1d9c2e-…]]   [[CARD_VISA:3a77b0c4-…]]
  * the TYPE stays visible, so the model knows "this is an SSN" and can reason about it,
  * the card BRAND stays visible (the IIN is not secret at that granularity), so
    "which payment was the Amex?" is still answerable,
  * the UUID is the identity. Restoration keys on the UUID alone, so if the model
    drops the brackets or the tag, the value is still restored correctly.

Restore policy (per caller role, per kind):
  full   the original value      123-45-6789 · 4111 1111 1111 1111
  last4  partial display         ***-**-6789 · VISA •••• 1111   (what PCI DSS allows on screen)
  token  leave the token         [[SSN:…]]                      (analytics never sees values)
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable

from .detect import find_pii
from .vault import Secret, Vault

UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
# Bracketed form with optional tag (tolerates single brackets and stray spaces), or an
# unbracketed UUID with or without its tag ("SSN:6f1d…": real models drop the brackets).
TOKEN_RE = re.compile(r"\[{1,2}\s*(?:[A-Za-z][A-Za-z_]*\s*:\s*)?(" + UUID + r")\s*\]{1,2}"
                      r"|(?:\b(?:SSN|CARD(?:_[A-Z]+)?)\s*:\s*)?(" + UUID + r")")

# Keys whose string values are protocol structure, never user content: leave them alone.
STRUCTURAL = {"model", "role", "type", "id", "tool_call_id", "tool_use_id", "name", "stop", "stop_reason",
              "finish_reason", "object", "media_type", "cache_control", "service_tier"}
SKIP_SUBTREES = {"tools", "tool_choice", "response_format", "metadata"}


@dataclass
class Context:
    vault: Vault
    tenant: str
    scope: str
    policy: dict[str, str]                       # kind → full | last4 | token
    include_brand: bool = True
    masked: Counter = field(default_factory=Counter)
    restored: Counter = field(default_factory=Counter)
    tokens_masked: set[str] = field(default_factory=set)
    tokens_restored: list[dict] = field(default_factory=list)
    unknown_tokens: set[str] = field(default_factory=set)
    unexpected: Counter = field(default_factory=Counter)   # raw PII the MODEL produced


def tag_for(kind: str, brand: str, include_brand: bool) -> str:
    return f"CARD_{brand}" if kind == "CARD" and brand and include_brand else kind


def mask_text(text: str, ctx: Context) -> str:
    findings = find_pii(text)
    if not findings:
        return text
    out, pos = [], 0
    for f in findings:
        token = ctx.vault.tokenize(ctx.tenant, ctx.scope, f)
        out.append(text[pos:f.start])
        out.append(f"[[{tag_for(f.kind, f.brand, ctx.include_brand)}:{token}]]")
        pos = f.end
        ctx.masked[f.kind] += 1
        ctx.tokens_masked.add(token)
    out.append(text[pos:])
    return "".join(out)


def display(secret: Secret, mode: str, token_text: str) -> str:
    d = secret.digits
    if mode == "full":
        if secret.kind == "SSN":
            return f"{d[:3]}-{d[3:5]}-{d[5:]}"
        if secret.brand == "AMEX":
            return f"{d[:4]} {d[4:10]} {d[10:]}"
        return " ".join(d[i:i + 4] for i in range(0, len(d), 4))
    if mode == "last4":
        return f"***-**-{d[-4:]}" if secret.kind == "SSN" else f"{secret.brand or 'CARD'} •••• {d[-4:]}"
    return token_text


def restore_text(text: str, ctx: Context) -> str:
    def swap(m: re.Match) -> str:
        token = (m.group(1) or m.group(2)).lower()
        secret = ctx.vault.lookup(ctx.tenant, ctx.scope, token)
        if secret is None:
            # Not minted in this tenant+scope: maybe hallucinated, maybe a token pasted from
            # elsewhere to try to unmask it. Never resolve across scopes.
            ctx.unknown_tokens.add(token)
            return m.group(0)
        mode = ctx.policy.get(secret.kind, "token")
        canonical_token = f"[[{tag_for(secret.kind, secret.brand, ctx.include_brand)}:{token}]]"
        ctx.restored[f"{secret.kind}:{mode}"] += 1
        ctx.tokens_restored.append({"token": token, "kind": secret.kind, "mode": mode})
        return display(secret, mode, canonical_token)
    # Text between tokens is scanned too: if the model itself wrote a raw SSN or card
    # number (invented, or recalled from training data), callers without "full" access
    # must not see it either.
    out, pos = [], 0
    for m in TOKEN_RE.finditer(text):
        out.append(guard_output(text[pos:m.start()], ctx))
        out.append(swap(m))
        pos = m.end()
    out.append(guard_output(text[pos:], ctx))
    return "".join(out)


def guard_output(text: str, ctx: Context) -> str:
    findings = find_pii(text)
    if not findings:
        return text
    out, pos = [], 0
    for f in findings:
        ctx.unexpected[f.kind] += 1
        out.append(text[pos:f.start])
        out.append(f.value if ctx.policy.get(f.kind) == "full" else f"[{f.kind} REMOVED]")
        pos = f.end
    out.append(text[pos:])
    return "".join(out)


# ── walking request/response JSON (OpenAI chat completions and Anthropic messages) ──

def walk(obj: Any, fn: Callable[[str], str], key: str | None = None) -> Any:
    if isinstance(obj, str):
        return obj if key in STRUCTURAL else fn(obj)
    if isinstance(obj, list):
        return [walk(v, fn, key) for v in obj]
    if isinstance(obj, dict):
        return {k: (v if k in SKIP_SUBTREES else walk(v, fn, k)) for k, v in obj.items()}
    return obj


def mask_payload(body: dict, ctx: Context) -> dict:
    """Mask every content string: system prompts, messages, tool results, tool-call arguments."""
    return walk(body, lambda s: mask_text(s, ctx))


def restore_payload(body: dict, ctx: Context) -> dict:
    return walk(body, lambda s: restore_text(s, ctx))


class StreamRestorer:
    """Restores tokens in a STREAM of text deltas, where a token can arrive in pieces:
         "[[CARD_VI"  "SA:3a77b0c4-1d2e-8f00"  "-9a1b-2c3d4e5f6a7b]] was charged"
    It holds back any tail that could still be the start of a token, and releases it
    once a token is complete or clearly isn't one. Max hold-back: one token (~50 chars)."""

    HOLD_MAX = 80

    def __init__(self, ctx: Context):
        self.ctx = ctx
        self.buf = ""

    def _cut(self) -> int:
        b = self.buf
        i = b.rfind("[")
        while i > 0 and b[i - 1] == "[":
            i -= 1                       # hold the whole "[[" run, not just its last bracket
        if i != -1 and "]]" not in b[i:] and len(b) - i <= self.HOLD_MAX:
            # "[" … could be "[[SSN:…" in progress. A closing "]" alone is fine (markdown links).
            if re.fullmatch(r"\[{1,2}\s*(?:[A-Za-z_]*\s*:?\s*)?[0-9a-fA-F-]*\s*\]?", b[i:]):
                return i
        cut = len(b)
        run = re.search(r"[0-9a-fA-F-]+$", b)
        if run and len(run.group(0)) <= 36:
            cut = run.start()            # a bare UUID might be in progress
        tag = re.search(r"\b[A-Z][A-Z_]{0,15}\s*:?\s*[0-9a-fA-F-]{0,36}$", b)
        if tag:
            cut = min(cut, tag.start())  # "SSN:" + a UUID in progress: keep the tag with its UUID
        # Same boundary as the detector: digits glued to letters (the end of a UUID) are not a raw number.
        num = re.search(r"(?<![0-9A-Za-z-])\d[\d -]{0,22}$", b)
        if num:
            cut = min(cut, num.start())  # a raw card/SSN might be in progress: the guard must see it whole
        return cut

    def feed(self, delta: str) -> str:
        self.buf += delta
        cut = self._cut()
        out, self.buf = self.buf[:cut], self.buf[cut:]
        return restore_text(out, self.ctx) if out else ""

    def flush(self) -> str:
        out, self.buf = self.buf, ""
        return restore_text(out, self.ctx) if out else ""
