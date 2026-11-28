"""A stand-in for the cloud model. It records every request, so tests can prove exactly
what left the node."""

from __future__ import annotations

from fastapi import FastAPI, Request


def create_cloud() -> FastAPI:
    app = FastAPI()
    app.state.received = []

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        app.state.received.append(body)
        text = body["messages"][-1]["content"]
        names = [w for w in text.split() if w.startswith("[NAME_")]
        hello = f"Hi {names[0].rstrip('.,')}," if names else "Hello,"
        return {"choices": [{"message": {"role": "assistant", "content": f"{hello} thanks for reaching out. We're on it."}}],
                "usage": {"prompt_tokens": len(text) // 4, "completion_tokens": 12}}

    return app
