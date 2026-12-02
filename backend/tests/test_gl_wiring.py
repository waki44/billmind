"""GL wiring tests: POST /documents/{id}/process stores a GL prediction
(account, confidence, reason) on every extracted line item.

predict_gl_account is monkeypatched — the real predictor (gl.py, Day 10-11)
is tested against its own contract once it lands.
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
from app.models import GLAccount, Vendor  # noqa: E402
from app.textutil import normalise_name  # noqa: E402

CANNED = {
    "stage_used": "text",
    "raw_text": "CloudServe Hosting (Pvt) Ltd\nInvoice No: INV-9\nTotal: 5,000.00",
    "vendor_text": "CloudServe Hosting (Pvt) Ltd",
    "invoice_number": "INV-9",
    "invoice_date": "2026-11-20",
    "due_date": None,
    "subtotal": 5000.0,
    "tax": 0.0,
    "total": 5000.0,
    "currency": "PKR",
    "po_reference": None,
    "line_items": [
        {"description": "VPS hosting November", "qty": 1, "unit_price": 5000.0, "amount": 5000.0}
    ],
    "totals_check": True,
}


def _seed_vendor_and_account() -> int:
    init_db()
    db = SessionLocal()
    try:
        acct = db.query(GLAccount).filter_by(code="5200").first()
        if acct is None:
            acct = GLAccount(code="5200", name="Cloud Hosting & Infrastructure")
            db.add(acct)
            db.flush()
        vendor = (
            db.query(Vendor)
            .filter_by(normalised_name=normalise_name("CloudServe Hosting (Pvt) Ltd"))
            .first()
        )
        if vendor is None:
            vendor = Vendor(
                name="CloudServe Hosting (Pvt) Ltd",
                normalised_name=normalise_name("CloudServe Hosting (Pvt) Ltd"),
                default_gl_account_id=acct.id,
            )
            db.add(vendor)
        db.commit()
        return acct.id
    finally:
        db.close()


def test_process_stores_gl_prediction(monkeypatch):
    account_id = _seed_vendor_and_account()
    seen = {}

    def fake_predict(description, vendor_id, db):
        seen["description"] = description
        seen["vendor_id"] = vendor_id
        return {
            "gl_account_id": account_id,
            "confidence": 0.7,
            "reason": "vendor default account",
        }

    monkeypatch.setattr(documents_router, "extract_fields", lambda path: dict(CANNED))
    monkeypatch.setattr(documents_router, "predict_gl_account", fake_predict)
    with TestClient(app) as client:
        r = client.post(
            "/documents/upload",
            files={"file": ("hosting_invoice.pdf", b"%PDF-fake", "application/pdf")},
        )
        doc_id = r.json()["id"]
        r = client.post(f"/documents/{doc_id}/process")
    assert r.status_code == 200
    item = r.json()["extraction"]["line_items"][0]
    assert item["predicted_gl_account_id"] == account_id
    assert item["gl_confidence"] == 0.7
    assert item["gl_reason"] == "vendor default account"
    # The wiring matched the vendor on the normalised name.
    assert seen["vendor_id"] is not None
    assert seen["description"] == "VPS hosting November"
