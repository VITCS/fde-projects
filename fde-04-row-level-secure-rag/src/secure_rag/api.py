"""HTTP API. Thin on purpose: verify the token, call the service, shape the response.

Response hygiene matters as much as filtering:
  * every authentication failure gets the SAME 401 (no "token expired" vs "bad signature" hints),
  * a document you may not see returns the SAME 404 as one that doesn't exist,
  * answers never say "3 more results were hidden".
Each of those differences would be an oracle an attacker could use to learn that a
secret document exists, even without reading it.
"""


import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi import Path as PathParam
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from .config import Settings
from .db import Database
from .embed import make_embedder
from .identity import AuthError, Caller, DevIssuer, TokenVerifier
from .selfcheck import assert_safe
from .service import RagService

log = logging.getLogger("secure_rag")
UNAUTHORIZED = HTTPException(401, "Not authenticated", headers={"WWW-Authenticate": "Bearer"})
NOT_FOUND = HTTPException(404, "Not found")


class QueryIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    k: int = Field(5, ge=1, le=10)
    mode: Literal["hybrid", "dense", "sparse"] = "hybrid"


def create_app(settings: Settings | None = None, embedder=None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.dev_mode:
            DevIssuer(settings)   # creates the local signing key + JWKS on first run
        db = Database(settings)
        with db.raw_reader() as conn:
            assert_safe(conn)     # crash on deploy rather than leak in production
        app.state.verifier = TokenVerifier(settings)
        app.state.service = RagService(settings, db, embedder or make_embedder(settings))
        yield
        db.close()

    app = FastAPI(title="Row-Level Secure RAG", version="1.0.0", lifespan=lifespan)
    bearer = HTTPBearer(auto_error=False)

    def caller(request: Request,
               creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> Caller:
        if creds is None:
            raise UNAUTHORIZED
        try:
            return request.app.state.verifier.verify(creds.credentials)
        except AuthError as e:
            log.info("rejected token: %s", e)   # the detail goes to OUR log, never to the caller
            raise UNAUTHORIZED from None

    CallerDep = Annotated[Caller, Depends(caller)]

    def run(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except psycopg.errors.InsufficientPrivilege:
            raise UNAUTHORIZED from None   # unknown or deactivated user: same 401 as a bad token

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.post("/v1/query")
    def query(body: QueryIn, who: CallerDep, request: Request):
        result = run(request.app.state.service.ask, who.subject, body.question, k=body.k,
                     mode=body.mode, actor=who.actor)
        result.pop("retrieved", None)   # internal detail: scores and ranks stay server-side
        return result

    @app.get("/v1/me")
    def me(who: CallerDep, request: Request):
        return run(request.app.state.service.whoami, who.subject)

    @app.get("/v1/documents/{document_id}")
    def document(document_id: Annotated[str, PathParam(pattern=r"^[a-z0-9-]{1,100}$")], who: CallerDep, request: Request):
        doc = run(request.app.state.service.document, who.subject, document_id)
        if doc is None:
            raise NOT_FOUND
        return doc

    @app.get("/v1/chunks/{chunk_id}")
    def chunk(chunk_id: Annotated[str, PathParam(pattern=r"^[0-9a-f-]{36}$")], who: CallerDep, request: Request):
        found = run(request.app.state.service.chunk, who.subject, chunk_id)
        if found is None:
            raise NOT_FOUND
        return found

    if settings.dev_mode:
        # Local demo only: mint a token for any directory user, and a tiny UI.
        @app.post("/dev/token/{username}")
        def dev_token(username: str):
            return {"access_token": DevIssuer(settings).mint(username), "token_type": "Bearer"}

        @app.get("/", response_class=HTMLResponse)
        def demo_page():
            return (Path(__file__).parent / "static" / "index.html").read_text()

    return app
