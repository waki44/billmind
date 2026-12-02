"""Pipeline wiring tests: POST /documents/{id}/process stores the extraction,
classifies the document, and refuses to overwrite an immutable extraction.

extract_fields is monkeypatched — the real extraction chain (Day 5-7) is
tested against its own contract once it lands.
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


def _upload(client: TestClient, name: str) -> int:
    r = client.post("/documents/upload", files={"file": (name, b"%PDF-fake", "application/pdf")})
    assert r.status_code == 201
    return r.json()["id"]


def test_process_stores_extraction_and_classifies(monkeypatch):
    init_db()
    monkeypatch.setattr(documents_router, "extract_fields", lambda path: dict(CANNED))
    # Isolate from Day-12 matching: this test is about extraction+classify,
    # and the shared test DB would otherwise flag CANNED as a duplicate.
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
    # Isolate from Day 13-14 confidence: this test is about extraction+classify.
    def _not_built(signals):
        raise NotImplementedError

    monkeypatch.setattr(documents_router, "composite_confidence", _not_built)
    with TestClient(app) as client:
        doc_id = _upload(client, "invoice_1042.pdf")
        r = client.post(f"/documents/{doc_id}/process")
    assert r.status_code == 200
    body = r.json()
    assert body["doc_type"] == "invoice"
    assert body["status"] == "extracted"
    ext = body["extraction"]
    assert ext["invoice_number"] == "INV-1042"
    assert ext["total"] == "1180.00"
    assert ext["line_items"][0]["description"] == "Printer paper A4"


def test_process_refuses_second_run(monkeypatch):
    init_db()
    monkeypatch.setattr(documents_router, "extract_fields", lambda path: dict(CANNED))
    with TestClient(app) as client:
        doc_id = _upload(client, "invoice_2048.pdf")
        assert client.post(f"/documents/{doc_id}/process").status_code == 200
        assert client.post(f"/documents/{doc_id}/process").status_code == 409


def test_process_is_honest_501_until_extraction_lands(monkeypatch):
    init_db()

    def _not_built(path):
        raise NotImplementedError("Week 1, Day 5-7")

    monkeypatch.setattr(documents_router, "extract_fields", _not_built)
    with TestClient(app) as client:
        doc_id = _upload(client, "invoice_3072.pdf")
        assert client.post(f"/documents/{doc_id}/process").status_code == 501
