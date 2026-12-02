"""Confidence wiring tests: the totals hard gate beats any score, a high
score auto-drafts, a low score goes to review.

totals_reconcile / composite_confidence are monkeypatched — the real
formula (confidence.py, Day 13-14) is tested against its own contract
once it lands.
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_billmind.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

import app.routers.documents as documents_router  # noqa: E402
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402

CANNED = {
    "stage_used": "text",
    "raw_text": "ACME Supplies\nInvoice No: INV-1042\nTotal: 1,180.00",
    "vendor_text": "ACME Supplies",
    "invoice_number": "INV-1042",
    "invoice_date": "2026-11-15",
    "due_date": "2026-12-15",
    "subtotal": 1000.0,
    "tax": 180.0,
    "total": 1180.0,
    "currency": "PKR",
    "po_reference": "PO-77",
    "line_items": [
        {"description": "Printer paper A4", "qty": 10, "unit_price": 100.0, "amount": 1000.0}
    ],
    "totals_check": True,
}


def _process(client: TestClient, name: str) -> dict:
    r = client.post("/documents/upload", files={"file": (name, b"%PDF-fake", "application/pdf")})
    doc_id = r.json()["id"]
    r = client.post(f"/documents/{doc_id}/process")
    assert r.status_code == 200
    return r.json()


def _patch(monkeypatch, reconciles: bool, score: float):
    monkeypatch.setattr(documents_router, "extract_fields", lambda path: dict(CANNED))
    monkeypatch.setattr(
        documents_router,
        "predict_gl_account",
        lambda d, v, db: {"gl_account_id": None, "confidence": 0.0, "reason": "test"},
    )
    monkeypatch.setattr(
        documents_router,
        "find_po_for_invoice",
        lambda e, db: {
            "po_id": None,
            "match_type": "none",
            "qty_diff": None,
            "price_diff": None,
            "amount_diff": None,
            "verdict": "no_po",
        },
    )
    monkeypatch.setattr(documents_router, "is_duplicate", lambda e, db: False)
    monkeypatch.setattr(documents_router, "totals_reconcile", lambda s, t, tot: reconciles)
    monkeypatch.setattr(documents_router, "composite_confidence", lambda signals: score)


def test_totals_gate_beats_high_score(monkeypatch):
    init_db()
    _patch(monkeypatch, reconciles=False, score=0.99)
    with TestClient(app) as client:
        body = _process(client, "invoice_gate.pdf")
    assert body["confidence"] == 0.99
    assert body["status"] == "review"  # hard gate: never auto-draft


def test_high_score_auto_drafts(monkeypatch):
    init_db()
    _patch(monkeypatch, reconciles=True, score=0.9)
    with TestClient(app) as client:
        body = _process(client, "invoice_auto.pdf")
    assert body["status"] == "auto_drafted"


def test_low_score_goes_to_review(monkeypatch):
    init_db()
    _patch(monkeypatch, reconciles=True, score=0.5)
    with TestClient(app) as client:
        body = _process(client, "invoice_low.pdf")
    assert body["status"] == "review"
