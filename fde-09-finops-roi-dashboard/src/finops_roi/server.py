"""The service: an OTLP/HTTP endpoint the AI apps export to, an endpoint for the customer's
task data, and the report (HTML for people, JSON and CSV for their finance tools).

    POST /v1/traces        OTLP/HTTP JSON (point OTEL_EXPORTER_OTLP_TRACES_ENDPOINT here)
    POST /v1/api-usage     metered API usage [{id, ts, user_id, unit, quantity, task_id}]
    POST /v1/tasks         the customer's tasks [{task_id, user_id, day, minutes, ai_used}]
    GET  /                 the dashboard
    GET  /api/report       the same numbers as JSON
    GET  /api/report.csv   per department, for a spreadsheet
"""

from __future__ import annotations

import csv
import io
import threading

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from .config import Settings
from .dashboard import render
from .ingest import ingest_otlp, store_api_usage
from .pricing import PriceBook
from .roi import build
from .store import connect


def create_app(s: Settings) -> FastAPI:
    app = FastAPI(title="finops-roi")
    db = connect(s.db_path)
    prices = PriceBook(s.prices_path)
    lock = threading.Lock()
    cache: dict = {}

    def need(token: str, authorization: str | None) -> None:
        if token and (authorization or "").removeprefix("Bearer ").strip() != token:
            raise HTTPException(401, "bad token")

    def report() -> dict:
        # The bootstrap takes seconds, so the report is cached until new data arrives.
        with lock:
            if "r" not in cache:
                cache["r"] = build(db, prices, boot=s.bootstrap)
            return cache["r"]

    @app.post("/v1/traces")
    async def traces(request: Request, authorization: str | None = Header(None)):
        need(s.ingest_token, authorization)
        if "json" not in request.headers.get("content-type", ""):
            raise HTTPException(415, "send OTLP/HTTP with JSON encoding (OTEL_EXPORTER_OTLP_PROTOCOL=http/json)")
        with lock:
            out = ingest_otlp(db, prices, await request.json())
            cache.clear()
        return {"partialSuccess": {"rejectedSpans": out["rejected"], "errorMessage": "; ".join(out["rejections"])} if out["rejected"] else {}, **out}

    @app.post("/v1/api-usage")
    async def api_usage(rows: list[dict], authorization: str | None = Header(None)):
        need(s.ingest_token, authorization)
        with lock:
            n = store_api_usage(db, prices, rows)
            cache.clear()
        return {"accepted": n}

    @app.post("/v1/tasks")
    async def tasks(rows: list[dict], authorization: str | None = Header(None)):
        need(s.ingest_token, authorization)
        with lock:
            db.executemany("INSERT OR REPLACE INTO tasks (task_id, user_id, day, minutes, ai_used) VALUES (?,?,?,?,?)",
                           [(r["task_id"], r["user_id"], r["day"], float(r["minutes"]), int(r.get("ai_used", 0))) for r in rows])
            db.commit()
            cache.clear()
        return {"accepted": len(rows)}

    @app.get("/", response_class=HTMLResponse)
    async def dashboard(authorization: str | None = Header(None)):
        need(s.report_token, authorization)
        return render(report(), s.customer)

    @app.get("/api/report")
    async def report_json(authorization: str | None = Header(None)):
        need(s.report_token, authorization)
        return report()

    @app.get("/api/report.csv", response_class=PlainTextResponse)
    async def report_csv(authorization: str | None = Header(None)):
        need(s.report_token, authorization)
        r = report()
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["department", "cost_usd", "value_usd", "value_low", "value_high", "roi", "roi_low", "roi_high", "hours_saved", "pct_change", "verdict"])
        for d in r["departments"]:
            lo, hi = d["roi_ci"]
            w.writerow([d["department"], f"{d['cost_cents'] / 100:.2f}", f"{d['value']:.2f}", f"{d['value_ci'][0]:.2f}", f"{d['value_ci'][1]:.2f}",
                        f"{d['roi']:.4f}", f"{lo:.4f}", f"{hi:.4f}", d["hours_saved"], f"{d['pct_change']:.4f}",
                        "pays for itself" if lo > 0 else "costs more than it saves" if hi < 0 else "not proven"])
        return PlainTextResponse(buf.getvalue(), media_type="text/csv")

    @app.get("/healthz")
    async def healthz():
        return {"ok": True, "events": db.execute("SELECT COUNT(*) FROM events").fetchone()[0]}

    return app
