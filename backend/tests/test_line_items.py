"""Manual line-item entry: a reviewer can add a line item by hand when
extraction found none, and set/change the GL account on a line. Manual rows
are new rows (never edits of extracted values), the GL coding records that a
human set it, every change lands in review_actions, and approved/posted
documents refuse with 409.

Same pattern as test_no_dead_ends.py: real classifier, monkeypatched
extraction + Week-2 judgment stages, in-memory SQLite.
"""
import itertools
import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite://")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

import app.routers.documents as documents_router  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import GLAccount, ReviewAction  # noqa: E402

_counter = itertools.count(1)

PAYMENT_TEXT = "Payment Confirmation\nPayment received from ACME Supplies Ltd\nThank you for your payment."


def _fields(raw_text: str, **overrides) -> dict:
    base = {
        "stage_used": "text",
        "raw_text": raw_text,
        "vendor_text": "ACME Supplies",
        "invoice_number": "INV-1042",
        "invoice_date": "2026-11-15",
        "due_date": "2026-12-15",
        "subtotal": 1000.0,
        "tax": 180.0,
        "total": 1180.0,
        "currency": "PKR",
        "po_reference": None,
        "line_items": [],  # extraction found NO lines — the dead-end this feature fixes
        "totals_check": True,
    }
    base.update(overrides)
    return base


def _patch(monkeypatch, fields: dict):
    monkeypatch.setattr(documents_router, "extract_fields", lambda path: dict(fields))
    monkeypatch.setattr(
        documents_router,
        "predict_gl_account",
        lambda d, v, db: {"gl_account_id": None, "confidence": 0.9, "reason": "test"},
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
    monkeypatch.setattr(documents_router, "composite_confidence", lambda signals: 0.99)


def _seed_gl(code: str = "6100", name: str = "Office Supplies") -> int:
    db = SessionLocal()
    try:
        acct = db.query(GLAccount).filter_by(code=code).first()
        if acct is None:
            acct = GLAccount(code=code, name=name)
            db.add(acct)
            db.commit()
            db.refresh(acct)
        return acct.id
    finally:
        db.close()


def _upload(client: TestClient, stem: str) -> int:
    name = f"{stem}_{next(_counter)}_{os.getpid()}.pdf"
    r = client.post("/documents/upload", files={"file": (name, b"%PDF-fake", "application/pdf")})
    assert r.status_code == 201
    return r.json()["id"]


def _process(client: TestClient, stem: str) -> dict:
    doc_id = _upload(client, stem)
    r = client.post(f"/documents/{doc_id}/process")
    assert r.status_code == 200
    return r.json()


def _actions(doc_id: int, field: str | None = None) -> list[ReviewAction]:
    db = SessionLocal()
    try:
        q = db.query(ReviewAction).filter_by(document_id=doc_id)
        if field:
            q = q.filter_by(field=field)
        return q.order_by(ReviewAction.id.asc()).all()
    finally:
        db.close()


def test_add_line_item_happy_path(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields(PAYMENT_TEXT))
    gl_id = _seed_gl()
    with TestClient(app) as client:
        body = _process(client, "payment_confirmation")
        assert body["extraction"]["line_items"] == []
        r = client.post(
            f"/documents/{body['id']}/line-items",
            json={
                "description": "Office supplies",
                "qty": 2,
                "unit_price": 50,
                "amount": 100,
                "gl_account_id": gl_id,
            },
        )
    assert r.status_code == 200
    items = r.json()["extraction"]["line_items"]
    manual = next(i for i in items if i["description"] == "Office supplies")
    assert manual["predicted_gl_account_id"] == gl_id
    assert manual["gl_confidence"] == 1.0
    assert "manually" in (manual["gl_reason"] or "").lower()
    actions = _actions(body["id"], field="line_items")
    assert actions and actions[-1].user_action == "add_line_item"
    assert actions[-1].new_value == "Office supplies"


def test_add_line_item_empty_description_422(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields(PAYMENT_TEXT))
    with TestClient(app) as client:
        body = _process(client, "payment_confirmation")
        r = client.post(
            f"/documents/{body['id']}/line-items",
            json={"description": "  ", "amount": 10},
        )
    assert r.status_code == 422


def test_add_line_item_unknown_gl_422(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields(PAYMENT_TEXT))
    with TestClient(app) as client:
        body = _process(client, "payment_confirmation")
        r = client.post(
            f"/documents/{body['id']}/line-items",
            json={"description": "Paper", "amount": 10, "gl_account_id": 999999},
        )
    assert r.status_code == 422


def test_set_gl_logs_review_action(monkeypatch):
    init_db()
    fields = _fields(
        PAYMENT_TEXT,
        line_items=[{"description": "Printer paper A4", "qty": 10, "unit_price": 100.0, "amount": 1000.0}],
    )
    _patch(monkeypatch, fields)
    gl_id = _seed_gl(code="6200", name="Printing & Stationery")
    with TestClient(app) as client:
        body = _process(client, "payment_confirmation")
        item_id = body["extraction"]["line_items"][0]["id"]
        r = client.post(
            f"/documents/{body['id']}/line-items/{item_id}/gl",
            json={"gl_account_id": gl_id},
        )
    assert r.status_code == 200
    item = r.json()["extraction"]["line_items"][0]
    assert item["predicted_gl_account_id"] == gl_id
    assert item["gl_confidence"] == 1.0
    assert "manually" in (item["gl_reason"] or "").lower()
    actions = _actions(body["id"], field="gl_account_id")
    assert actions and actions[-1].user_action == "correct"
    assert actions[-1].new_value == str(gl_id)


def test_add_line_item_on_approved_409(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields(PAYMENT_TEXT))
    with TestClient(app) as client:
        body = _process(client, "payment_confirmation")
        r = client.post(f"/documents/{body['id']}/approve")
        assert r.status_code == 200
        r = client.post(
            f"/documents/{body['id']}/line-items",
            json={"description": "Late add", "amount": 1},
        )
    assert r.status_code == 409


def test_add_line_item_before_process_409():
    init_db()
    with TestClient(app) as client:
        doc_id = _upload(client, "fresh")
        r = client.post(
            f"/documents/{doc_id}/line-items",
            json={"description": "Too early", "amount": 1},
        )
    assert r.status_code == 409
