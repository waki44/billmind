"""BillMind API — entry point.

Run: uvicorn app.main:app --reload   (docs at /docs)
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .db import init_db
from .routers import benchmark, documents, ingest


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
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(documents.router)
app.include_router(ingest.router)
app.include_router(benchmark.router)


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "billmind"}
