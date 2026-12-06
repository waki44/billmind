"""BillMind API — entry point.

Run: uvicorn app.main:app --reload   (docs at /docs)
"""
from contextlib import asynccontextmanager

import os

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .auth import require_app_password
from .db import init_db
from .routers import benchmark, documents, ingest,qbo



@asynccontextmanager
async def lifespan(app: FastAPI):
    # Day-1 convenience: make sure the tables exist (SQLite local dev).
    # Postgres under Docker Compose uses the same models.
    init_db()
    yield


app = FastAPI(
    title="BillMind",
    description="AP inbox → coded, PO-matched, reconciled bills.",
    lifespan=lifespan,
)
# The React review UI (Vite dev server) calls this API from the browser.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        *[o.strip() for o in os.environ.get("FRONTEND_ORIGINS", "").split(",") if o.strip()],
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)
# Password (when APP_PASSWORD is set) applies at router level so no endpoint is missed.
_protected = [Depends(require_app_password)]
app.include_router(documents.router, dependencies=_protected)
app.include_router(ingest.router, dependencies=_protected)
app.include_router(benchmark.router, dependencies=_protected)
app.include_router(qbo.router, dependencies=_protected)


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "billmind"}


@app.get("/gl-accounts", dependencies=_protected)
def gl_accounts() -> list[dict]:
    """The chart of accounts, so the UI can show GL codes + names (not just ids)."""
    from .db import SessionLocal
    from .models import GLAccount

    db = SessionLocal()
    try:
        rows = db.query(GLAccount).order_by(GLAccount.code).all()
        return [{"id": r.id, "code": r.code, "name": r.name} for r in rows]
    finally:
        db.close()