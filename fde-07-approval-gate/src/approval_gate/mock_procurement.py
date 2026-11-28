"""A fake procurement/ERP API with idempotency keys and failure injection.

Idempotency-Key semantics, as in Stripe's and most payment APIs: the first request with a
key does the work and stores the response; any later request with the same key gets the
stored response. That's what turns "at least once" (retries) into "exactly once" (effect).
"""

from __future__ import annotations

import asyncio

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse


def create_procurement() -> FastAPI:
    app = FastAPI()
    app.state.orders = {}          # idempotency key → order
    app.state.calls = 0
    app.state.fail_next = 0        # return 503 this many times
    app.state.drop_after_commit = 0  # create the order, then fail without telling the caller the PO number
    app.state.delay_after_commit_s = 0.0  # create the order, then stall (time to kill -9 the worker)

    @app.post("/purchase-orders")
    async def create(request: Request, idempotency_key: str | None = Header(None)):
        app.state.calls += 1
        if not idempotency_key:
            return JSONResponse({"error": "Idempotency-Key header required"}, status_code=400)
        body = await request.json()
        if body["amount_cents"] <= 0:
            return JSONResponse({"error": "amount must be positive"}, status_code=422)
        if app.state.fail_next:
            app.state.fail_next -= 1
            return JSONResponse({"error": "temporarily unavailable"}, status_code=503)
        if idempotency_key not in app.state.orders:
            app.state.orders[idempotency_key] = {"po_number": f"PO-{4500017000 + len(app.state.orders)}",
                                                 "amount_cents": body["amount_cents"], "vendor": body["request"]["vendor"],
                                                 "approved_by": body["approved_by"]}
        if app.state.delay_after_commit_s:
            delay, app.state.delay_after_commit_s = app.state.delay_after_commit_s, 0.0
            await asyncio.sleep(delay)
        if app.state.drop_after_commit:
            # The order IS saved, but the caller never learns the PO number (crash, timeout,
            # load balancer reset). The caller will retry; the key makes that retry safe.
            app.state.drop_after_commit -= 1
            return JSONResponse({"error": "gateway timeout (order was committed)"}, status_code=504)
        return app.state.orders[idempotency_key]

    @app.post("/_faults")
    async def faults(request: Request):
        """Not part of any real API: lets the crash test inject failures into this process."""
        for k, v in (await request.json()).items():
            setattr(app.state, k, v)
        return {"ok": True}

    @app.get("/_stats")
    async def stats():
        return {"calls": app.state.calls, "orders": len(app.state.orders)}

    @app.get("/purchase-orders")
    async def list_orders():
        return list(app.state.orders.values())

    return app
