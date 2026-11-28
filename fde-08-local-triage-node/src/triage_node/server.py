"""The node's HTTP API, for the helpdesk system inside the customer's network.

  POST /v1/triage          one ticket → triage + route (+ optional cloud draft reply)
  GET  /v1/local-queue     tickets that must be handled inside (for the on-prem team)
  GET  /healthz            model reachable? weights loaded?
  GET  /metrics            latency percentiles, routes, model failures

Raw text is kept only in the local queue (on the customer's disk). The audit log records
decisions, never content.
"""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from collections import Counter

import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from .cloud import CloudClient, restore
from .config import Settings
from .egress import AllowlistTransport
from .llm import Backend, OllamaBackend, VLLMBackend
from .models import Route, Ticket, TriageResult
from .triage import TriageNode


class TriageRequest(Ticket):
    draft_reply: bool = False   # also ask the cloud model for a reply, if the route allows it


class TriageResponse(BaseModel):
    result: TriageResult
    reply: str | None = None
    queued_locally: bool = False


def make_backend(s: Settings, transport: httpx.AsyncBaseTransport | None) -> Backend:
    if s.backend == "vllm":
        return VLLMBackend(model=s.model, url=s.model_url, timeout_s=s.model_timeout_s, transport=transport)
    return OllamaBackend(model=s.model, url=s.model_url, timeout_s=s.model_timeout_s, transport=transport)


def create_app(s: Settings, backend: Backend | None = None, cloud_transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    app = FastAPI(title="local-triage-node")
    egress = AllowlistTransport(s.allowed_hosts())
    node = TriageNode(backend or make_backend(s, egress))
    cloud = CloudClient(s.cloud_url, s.cloud_model, s.cloud_api_key, transport=cloud_transport or egress)
    slots = asyncio.Semaphore(s.gpu_slots)       # back-pressure: never more in flight than the GPU can batch
    s.data_dir.mkdir(parents=True, exist_ok=True)
    stats = {"latency": [], "routes": Counter(), "degraded": 0, "queued": 0}
    app.state.egress, app.state.stats = egress, stats

    def auth(token: str | None) -> None:
        if (token or "").removeprefix("Bearer ").strip() != s.node_token:
            raise HTTPException(401, "bad token")

    def audit(r: TriageResult, reply_sent: bool) -> None:
        entry = {"at": time.time(), "ticket": r.ticket_id, "route": r.route.value, "sensitivity": r.sensitivity.value,
                 "category": r.category.value, "urgency": r.urgency.value, "pii_kinds": dict(Counter(sp.kind for sp in r.spans)),
                 "reasons": r.reasons, "model": r.model, "latency_ms": round(r.latency_ms, 1), "degraded": r.degraded,
                 "sent_to_cloud": reply_sent}
        with open(s.data_dir / "audit.jsonl", "a") as f:
            f.write(json.dumps(entry) + "\n")

    @app.post("/v1/triage", response_model=TriageResponse)
    async def triage(req: TriageRequest, authorization: str | None = Header(None)):
        auth(authorization)
        async with slots:
            r = await node.triage(Ticket(id=req.id, text=req.text, channel=req.channel))
        stats["latency"].append(r.latency_ms)
        stats["routes"][r.route.value] += 1
        stats["degraded"] += r.degraded
        reply, queued = None, False
        if r.route == Route.local_only:
            with open(s.data_dir / "local_queue.jsonl", "a") as f:   # stays on the customer's disk
                f.write(json.dumps({"ticket": r.ticket_id, "text": req.text, "category": r.category.value,
                                    "urgency": r.urgency.value, "reasons": r.reasons}) + "\n")
            queued = True
            stats["queued"] += 1
        elif req.draft_reply:
            reply = restore(await cloud.draft_reply(r), req.text, r)
        audit(r, reply is not None)
        return TriageResponse(result=r, reply=reply, queued_locally=queued)

    @app.get("/v1/local-queue")
    async def local_queue(authorization: str | None = Header(None)):
        auth(authorization)
        p = s.data_dir / "local_queue.jsonl"
        return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []

    @app.get("/healthz")
    async def healthz():
        try:
            t = time.perf_counter()
            await node.triage(Ticket(id="healthcheck", text="Is the service up?"))
            return {"ok": True, "model": node.backend.name, "probe_ms": round((time.perf_counter() - t) * 1000)}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    @app.get("/metrics")
    async def metrics():
        lat = sorted(stats["latency"])
        pct = (lambda q: round(lat[min(len(lat) - 1, int(q * len(lat)))], 1)) if lat else (lambda q: None)
        return {"tickets": len(lat), "p50_ms": pct(0.5), "p95_ms": pct(0.95),
                "mean_ms": round(statistics.fmean(lat), 1) if lat else None,
                "routes": dict(stats["routes"]), "degraded": stats["degraded"], "queued_locally": stats["queued"],
                "egress_denied": egress.denied[-10:]}

    return app
