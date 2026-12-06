"""Week 3 API tests: batch processing, human approval, QBO posting
(honest 400 when QuickBooks is not connected),
and the CSV export sink.

Pipeline stages are monkeypatched the same way as the wiring tests, so
these tests cover the endpoints, not the judgment code.
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_billmind.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

import app.routers.documents as documents_router  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import ReviewAction  # noqa: E402
from app.pipeline.classify import Classification  # noqa: E402
from app.seed import seed  # noqa: E402

CANNED = {
    "stage_used": "text",
    "raw_text": "TechMart Supplies\nInvoice No: INV-9001\nTotal: 1,180.00",
    "vendor_text": "TechMart Supplies",
    "invoice_number": "INV-9001",
    "invoice_date": "2026-11-15",
    "due_date": "2026-12-15",
    "subtotal": 1000.0,
    "tax": 180.0,
    "total": 1180.0,
    "currency": "PKR",
    "po_reference": None,
    "line_items": [
        {"description": "Printer paper A4", "qty": 10, "unit_price": 100.0, "amount": 1000.0}
    ],
    "totals_check": True,
}


def _patch(monkeypatch, score: float = 0.95):
    monkeypatch.setattr(documents_router, "extract_fields", lambda path: dict(CANNED))
    monkeypatch.setattr(
        documents_router,
        "predict_gl_account",
        lambda d, v, db: {"gl_account_id": 1, "confidence": 0.9, "reason": "test"},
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
    monkeypatch.setattr(documents_router, "totals_reconcile", lambda s, t, tot: True)
    monkeypatch.setattr(documents_router, "composite_confidence", lambda signals: score)


def _upload(client: TestClient, name: str) -> int:
    r = client.post("/documents/upload", files={"file": (name, b"%PDF-fake", "application/pdf")})
    assert r.status_code == 201
    return r.json()["id"]


def test_process_pending_batches_and_is_idempotent(monkeypatch):
    init_db()
    _patch(monkeypatch)
    with TestClient(app) as client:
        _upload(client, "batch_a.pdf")
        _upload(client, "batch_b.pdf")
        r = client.post("/documents/process-pending")
        assert r.status_code == 200
        body = r.json()
        assert body["processed"] >= 2
        assert body["failed"] == []
        r2 = client.post("/documents/process-pending")
        assert r2.json()["processed"] == 0  # nothing left pending


def test_approve_flow_and_guards(monkeypatch):
    init_db()
    db = SessionLocal()
    try:
        seed(db)
    finally:
        db.close()
    _patch(monkeypatch)
    with TestClient(app) as client:
        doc_id = _upload(client, "approve_me.pdf")
        r = client.post(f"/documents/{doc_id}/process")
        assert r.status_code == 200

        r = client.post(f"/documents/{doc_id}/approve")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "approved"
        assert body["bill"]["status"] == "approved"

        # Second approve is a conflict, not a silent no-op.
        r = client.post(f"/documents/{doc_id}/approve")
        assert r.status_code == 409

        # QBO posting must fail honestly, never fake a posted bill:
        # 400 when QuickBooks is not connected, 422 when connected but
        # the bill's GL account is not in QBO yet (live-connected DB),
        # 502 when QuickBooks is unreachable from the test network.
        r = client.post(f"/documents/{doc_id}/post-qbo")
        assert r.status_code in (400, 422, 502)

    db = SessionLocal()
    try:
        actions = (
            db.query(ReviewAction)
            .filter_by(document_id=doc_id, user_action="approve")
            .count()
        )
        assert actions == 1
    finally:
        db.close()


def test_approve_without_bill_conflicts(monkeypatch):
    init_db()
    _patch(monkeypatch)
    monkeypatch.setattr(
        documents_router,
        "classify_with_reason",
        lambda path, text=None: Classification("other", "other — test"),
    )
    # A non-invoice that carries an amount now gets a draft bill (no dead-end
    # documents), so this stays a bill-less document only if nothing was extracted.
    empty = {**CANNED, "subtotal": None, "tax": None, "total": None, "line_items": []}
    monkeypatch.setattr(documents_router, "extract_fields", lambda path: dict(empty))
    with TestClient(app) as client:
        doc_id = _upload(client, "not_an_invoice.pdf")
        client.post(f"/documents/{doc_id}/process")
        r = client.post(f"/documents/{doc_id}/approve")
        assert r.status_code == 409


def test_csv_export_contains_approved_bill(monkeypatch):
    init_db()
    _patch(monkeypatch)
    with TestClient(app) as client:
        r = client.get("/documents/export.csv")
        assert r.status_code == 200
        assert "INV-9001" in r.text
        assert "Printer paper A4" in r.text
        assert r.headers["content-type"].startswith("text/csv")
