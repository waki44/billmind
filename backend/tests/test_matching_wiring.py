"""Matching wiring tests: an invoice processed via POST /documents/{id}/process
becomes a Bill with a Match row; a suspected duplicate goes to review.

find_po_for_invoice / is_duplicate are monkeypatched — the real matcher
(matching.py, Day 12) is tested against its own contract once it lands.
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

MATCH = {
    "po_id": None,
    "match_type": "none",
    "qty_diff": None,
    "price_diff": None,
    "amount_diff": None,
    "verdict": "no_po",
}


def _process(client: TestClient, name: str) -> dict:
    r = client.post("/documents/upload", files={"file": (name, b"%PDF-fake", "application/pdf")})
    doc_id = r.json()["id"]
    r = client.post(f"/documents/{doc_id}/process")
    assert r.status_code == 200
    return r.json()


def _patch(monkeypatch, duplicate: bool):
    monkeypatch.setattr(documents_router, "extract_fields", lambda path: dict(CANNED))
    monkeypatch.setattr(
        documents_router,
        "predict_gl_account",
        lambda d, v, db: {"gl_account_id": None, "confidence": 0.0, "reason": "test"},
    )
    monkeypatch.setattr(documents_router, "find_po_for_invoice", lambda e, db: dict(MATCH))
    monkeypatch.setattr(documents_router, "is_duplicate", lambda e, db: duplicate)
    # Isolate from Day 13-14 confidence: this test is about bill+match wiring.
    def _not_built(signals):
        raise NotImplementedError

    monkeypatch.setattr(documents_router, "composite_confidence", _not_built)


def test_invoice_becomes_bill_with_match(monkeypatch):
    init_db()
    _patch(monkeypatch, duplicate=False)
    with TestClient(app) as client:
        body = _process(client, "invoice_match.pdf")
    assert body["status"] == "extracted"
    assert body["bill"] is not None
    assert body["bill"]["status"] == "draft"
    assert body["bill"]["matches"][0]["verdict"] == "no_po"


def test_duplicate_goes_to_review(monkeypatch):
    init_db()
    _patch(monkeypatch, duplicate=True)
    with TestClient(app) as client:
        body = _process(client, "invoice_dup.pdf")
    assert body["status"] == "review"
    assert body["bill"] is not None
