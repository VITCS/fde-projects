"""Reading LLM calls from OpenTelemetry traces (OTLP/HTTP JSON).

The app that calls the model emits one span per call with the GenAI semantic conventions:

    gen_ai.operation.name        chat | embeddings | ...
    gen_ai.provider.name         who bills us
    gen_ai.request.model         which price applies
    gen_ai.usage.input_tokens    prompt tokens (ALL of them, including cache reads/writes: see note)
    gen_ai.usage.output_tokens
    gen_ai.usage.cache_read.input_tokens       billed at the cached rate
    gen_ai.usage.cache_creation.input_tokens   billed at the cache-write rate

plus OUR attribution attributes, without which no cost can be assigned to anyone:

    user.id           the employee (looked up in the customer's directory)
    app.workflow      e.g. "support.draft_reply"
    app.task.id       the customer's ticket/claim id: joins cost to value
    app.batch         true if sent through the provider's batch API (cheaper)

Note: providers disagree on whether "input tokens" includes cached tokens. We normalise
on ingest; check your provider's definition against one invoice line before trusting it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass
class LLMCall:
    span_id: str
    trace_id: str
    ts: datetime
    user_id: str | None
    model: str
    provider: str | None
    operation: str | None
    input_tokens: int          # UNCACHED prompt tokens, after normalisation
    output_tokens: int
    cached_tokens: int
    cache_write_tokens: int
    batch: bool
    workflow: str | None
    task_id: str | None


class SpanError(ValueError):
    pass


def _value(v: dict):
    for k in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if k in v:
            return int(v[k]) if k == "intValue" else v[k]   # OTLP JSON encodes int64 as a string
    return None


def _attrs(items: list[dict] | None) -> dict:
    return {a["key"]: _value(a.get("value", {})) for a in items or []}


def parse(body: dict) -> tuple[list[LLMCall], list[str]]:
    """Returns the LLM calls and a list of rejected spans with reasons."""
    calls, rejected = [], []
    for rs in body.get("resourceSpans", []):
        res = _attrs(rs.get("resource", {}).get("attributes"))
        for ss in rs.get("scopeSpans", []):
            for sp in ss.get("spans", []):
                a = {**res, **_attrs(sp.get("attributes"))}
                if "gen_ai.usage.input_tokens" not in a:
                    continue                                   # not an LLM span (an HTTP span, a DB span)
                try:
                    total_in = int(a["gen_ai.usage.input_tokens"])
                    cached = int(a.get("gen_ai.usage.cache_read.input_tokens", 0))
                    created = int(a.get("gen_ai.usage.cache_creation.input_tokens", 0))
                    out = int(a.get("gen_ai.usage.output_tokens", 0))
                    if min(total_in, cached, created, out) < 0 or cached + created > total_in:
                        raise SpanError("token counts don't add up")
                    model = a.get("gen_ai.request.model") or a.get("gen_ai.response.model")
                    if not model:
                        raise SpanError("no model")
                    ts = datetime.fromtimestamp(int(sp["startTimeUnixNano"]) / 1e9, tz=timezone.utc)
                    calls.append(LLMCall(
                        span_id=sp["spanId"], trace_id=sp.get("traceId", ""), ts=ts,
                        user_id=a.get("user.id"), model=str(model), provider=a.get("gen_ai.provider.name"),
                        operation=a.get("gen_ai.operation.name"), input_tokens=total_in - cached - created,
                        output_tokens=out, cached_tokens=cached, cache_write_tokens=created,
                        batch=bool(a.get("app.batch", False)), workflow=a.get("app.workflow"), task_id=a.get("app.task.id")))
                except (KeyError, ValueError, TypeError) as e:
                    rejected.append(f"{sp.get('spanId', '?')}: {e}")
    return calls, rejected


def span(call: dict, start_ns: int) -> dict:
    """Build one OTLP JSON span (used by the simulator and the tests)."""
    def kv(k, v):
        if isinstance(v, bool):
            return {"key": k, "value": {"boolValue": v}}
        if isinstance(v, int):
            return {"key": k, "value": {"intValue": str(v)}}
        return {"key": k, "value": {"stringValue": str(v)}}
    attrs = {k: v for k, v in call.items() if k not in ("span_id", "trace_id") and v is not None}
    return {"traceId": call["trace_id"], "spanId": call["span_id"], "name": f"chat {call.get('gen_ai.request.model', '')}",
            "kind": 3, "startTimeUnixNano": str(start_ns), "endTimeUnixNano": str(start_ns + 1_200_000_000),
            "attributes": [kv(k, v) for k, v in attrs.items()]}
