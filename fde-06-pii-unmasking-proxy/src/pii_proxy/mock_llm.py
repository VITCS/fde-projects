"""A fake LLM for tests and demos, speaking both OpenAI and Anthropic formats.

It RECORDS every request body it receives, which is the point: tests assert that no
raw SSN or card number ever reached "the model". It answers by echoing the last user
message, so tokens make the full round trip, and it can stream its answer in tiny
3-character chunks to make sure tokens split across chunks are still restored.
"""

from __future__ import annotations

import json
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse


def _last_user_text(body: dict) -> str:
    for m in reversed(body.get("messages", [])):
        if m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                return c
            return " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return ""


def _answer(body: dict) -> str:
    text = _last_user_text(body)
    if "INVENT" in text:
        return "Here is an example SSN someone might use: 219-09-9999."
    return f"Noted. You wrote: {text}"


def create_mock() -> FastAPI:
    app = FastAPI()
    app.state.received = []

    def chunks(s: str, n: int = 3):
        return [s[i:i + n] for i in range(0, len(s), n)]

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        app.state.received.append(body)
        answer = _answer(body)
        if not body.get("stream"):
            return JSONResponse({"id": "chatcmpl-mock", "object": "chat.completion", "created": int(time.time()), "model": body.get("model"),
                                 "choices": [{"index": 0, "message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}]})

        async def gen():
            for piece in chunks(answer):
                yield f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': piece}, 'finish_reason': None}]})}\n\n"
            yield f"data: {json.dumps({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]})}\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.post("/v1/messages")
    async def messages(request: Request):
        body = await request.json()
        app.state.received.append(body)
        answer = _answer(body)
        if not body.get("stream"):
            return JSONResponse({"id": "msg_mock", "type": "message", "role": "assistant", "model": body.get("model"),
                                 "content": [{"type": "text", "text": answer}], "stop_reason": "end_turn"})

        async def gen():
            yield f"event: message_start\ndata: {json.dumps({'type': 'message_start', 'message': {'id': 'msg_mock', 'role': 'assistant', 'content': []}})}\n\n"
            yield f"event: content_block_start\ndata: {json.dumps({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}})}\n\n"
            for piece in chunks(answer):
                yield f"event: content_block_delta\ndata: {json.dumps({'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': piece}})}\n\n"
            yield f"event: content_block_stop\ndata: {json.dumps({'type': 'content_block_stop', 'index': 0})}\n\n"
            yield f"event: message_stop\ndata: {json.dumps({'type': 'message_stop'})}\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")

    return app
