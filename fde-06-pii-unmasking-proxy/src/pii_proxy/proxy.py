"""The proxy: mask before inference, restore after generation.

    client ──► POST /v1/chat/completions  (OpenAI-compatible: OpenAI, Ollama, vLLM, llama.cpp)
           ──► POST /v1/messages          (Anthropic Messages API)

    1. authenticate the caller (proxy key → tenant, role, actor)
    2. MASK every content string; audit what was masked (token ids, never values)
    3. forward with the PROXY's upstream credentials (the client's key never leaves)
    4. RESTORE the response per the caller's role, streaming or not; audit what was revealed

FAIL CLOSED: if anything goes wrong before forwarding, nothing is forwarded.
"""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .audit import AuditLog
from .config import Settings
from .masking import Context, StreamRestorer, mask_payload, restore_payload
from .vault import Vault


def create_app(settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    settings = settings or Settings()
    vault = Vault(settings.vault_path, settings.master_key)
    audit = AuditLog(settings.audit_path, settings.audit_key, settings.anchor_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.http = httpx.AsyncClient(timeout=settings.timeout_s, transport=transport)
        yield
        await app.state.http.aclose()
        audit.anchor()

    app = FastAPI(title="PII unmasking proxy", lifespan=lifespan)
    app.state.vault, app.state.audit, app.state.settings = vault, audit, settings

    def caller(authorization: str | None) -> dict:
        key = (authorization or "").removeprefix("Bearer ").strip()
        who = settings.keys.get(key)
        if not who:
            raise HTTPException(401, "invalid proxy key")
        if who["role"] not in settings.policies:
            raise HTTPException(403, "no unmask policy for this role")
        return who

    def log(who: dict, action: str, rid: str, detail: dict) -> None:
        audit.append(who["tenant"], who["actor"], action, rid, detail)
        if audit.head()[0] % settings.anchor_every == 0:
            audit.anchor()

    async def handle(request: Request, path: str, upstream_base: str, flavour: str,
                     authorization: str | None, scope: str | None) -> object:
        who = caller(authorization)
        rid = str(uuid.uuid4())
        ctx = Context(vault, who["tenant"], scope or "default", settings.policies[who["role"]], settings.include_brand)
        try:
            body = await request.json()
            masked = mask_payload(body, ctx)
        except Exception as e:  # FAIL CLOSED: never forward a request we could not mask
            log(who, "mask_failed", rid, {"error": type(e).__name__})
            raise HTTPException(400, "request could not be masked; nothing was sent upstream") from None
        log(who, "mask", rid, {"scope": ctx.scope, "counts": dict(ctx.masked), "tokens": sorted(ctx.tokens_masked), "path": path})

        headers = {"content-type": "application/json"}
        if flavour == "openai" and settings.upstream_api_key:
            headers["authorization"] = f"Bearer {settings.upstream_api_key}"
        if flavour == "anthropic":
            headers["x-api-key"] = settings.upstream_api_key
            headers["anthropic-version"] = request.headers.get("anthropic-version", "2023-06-01")
        url = upstream_base.rstrip("/") + path

        if masked.get("stream"):
            return StreamingResponse(stream(url, masked, headers, flavour, ctx, who, rid), media_type="text/event-stream",
                                     headers={"x-request-id": rid, "x-pii-masked": str(sum(ctx.masked.values()))})

        r = await request.app.state.http.post(url, json=masked, headers=headers)
        try:
            data = r.json()
        except ValueError:
            data = {"error": {"message": r.text[:500]}}
        restored = restore_payload(data, ctx)
        log(who, "unmask", rid, {"status": r.status_code, "revealed": ctx.tokens_restored,
                                 "unknown_tokens": sorted(ctx.unknown_tokens), "unexpected_pii": dict(ctx.unexpected)})
        return JSONResponse(restored, status_code=r.status_code, headers={
            "x-request-id": rid, "x-pii-masked": str(sum(ctx.masked.values())), "x-pii-restored": str(len(ctx.tokens_restored))})

    async def stream(url: str, body: dict, headers: dict, flavour: str, ctx: Context, who: dict, rid: str) -> AsyncIterator[bytes]:
        restorers: dict[str, StreamRestorer] = {}

        def channel(key: str) -> StreamRestorer:
            return restorers.setdefault(key, StreamRestorer(ctx))

        def sse(obj: dict, event: str | None = None) -> bytes:
            return ((f"event: {event}\n" if event else "") + f"data: {json.dumps(obj, ensure_ascii=False)}\n\n").encode()

        try:
            async with app.state.http.stream("POST", url, json=body, headers=headers) as r:
                event = None
                async for line in r.aiter_lines():
                    if line.startswith("event:"):
                        event = line[6:].strip()
                        continue
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        yield b"data: [DONE]\n\n"
                        continue
                    msg = json.loads(payload)
                    if flavour == "openai":
                        for ch in msg.get("choices", []):
                            d, i = ch.get("delta") or {}, ch.get("index", 0)
                            if isinstance(d.get("content"), str):
                                d["content"] = channel(f"{i}:content").feed(d["content"])
                            for tc in d.get("tool_calls") or []:
                                fn = tc.get("function") or {}
                                if isinstance(fn.get("arguments"), str):
                                    fn["arguments"] = channel(f"{i}:tool:{tc.get('index', 0)}").feed(fn["arguments"])
                            if ch.get("finish_reason"):
                                # The choice is done: release anything still held back, in this same chunk.
                                d["content"] = (d.get("content") or "") + channel(f"{i}:content").flush()
                        yield sse(msg)
                    else:
                        if msg.get("type") == "content_block_delta":
                            delta, idx = msg["delta"], msg.get("index", 0)
                            field_name = "text" if delta.get("type") == "text_delta" else "partial_json"
                            if field_name in delta:
                                delta[field_name] = channel(str(idx)).feed(delta[field_name])
                        elif msg.get("type") == "content_block_stop":
                            rest = channel(str(msg.get("index", 0))).flush()
                            if rest:
                                yield sse({"type": "content_block_delta", "index": msg.get("index", 0),
                                           "delta": {"type": "text_delta", "text": rest}}, "content_block_delta")
                        yield sse(msg, event)
                for key, rs in restorers.items():   # upstream ended without a final marker
                    rest = rs.flush()
                    if rest and flavour == "openai":
                        yield sse({"choices": [{"index": int(key.split(":")[0]), "delta": {"content": rest}}]})
        finally:
            log(who, "unmask", rid, {"stream": True, "revealed": ctx.tokens_restored,
                                     "unknown_tokens": sorted(ctx.unknown_tokens), "unexpected_pii": dict(ctx.unexpected)})

    @app.post("/v1/chat/completions")
    async def openai_chat(request: Request, authorization: str | None = Header(None), x_pii_scope: str | None = Header(None)):
        return await handle(request, "/chat/completions", settings.upstream_openai, "openai", authorization, x_pii_scope)

    @app.post("/v1/messages")
    async def anthropic_messages(request: Request, authorization: str | None = Header(None), x_api_key: str | None = Header(None),
                                 x_pii_scope: str | None = Header(None)):
        return await handle(request, "/v1/messages", settings.upstream_anthropic, "anthropic", authorization or x_api_key, x_pii_scope)

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/audit/verify")
    async def verify(authorization: str | None = Header(None)):
        who = caller(authorization)
        if who["role"] != "backoffice":
            raise HTTPException(403, "only back-office may verify the audit log")
        r = audit.verify()
        anchors_ok, anchors_msg = audit.check_anchors()
        return {"ok": r.ok and anchors_ok, "entries": r.entries, "first_bad_seq": r.first_bad_seq, "reason": r.reason or anchors_msg, "head": r.head}

    return app
