"""No dead-end documents: a remittance / 'other' document that carries an amount
gets a draft bill and lands in the review queue (never auto-drafted), purchase
orders never get a bill, every verdict stores its reason, and a human can
force a misfiled document through with POST /documents/{id}/treat-as-invoice.

The classifier itself is NOT patched here — filenames and raw_text drive the
real rules. Extraction and the Week-2 judgment stages are monkeypatched the
same way as the wiring tests, so these cover the endpoints, not those stages.
"""
import itertools
import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_billmind.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app.routers.documents as documents_router  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Bill, ReviewAction  # noqa: E402

_counter = itertools.count(1)

LINE_ITEM = {"description": "Printer paper A4", "qty": 10, "unit_price": 100.0, "amount": 1000.0}

PAYMENT_TEXT = "Payment Confirmation\nPayment received from ACME Supplies Ltd\nThank you for your payment."
OTHER_TEXT = "Miscellaneous paperwork"
POS_TEXT = """ACME Mart
Receipt #4821
Milk 1L        2 x 150.00     300.00
Bread          1 x  80.00      80.00
Subtotal                       380.00
Total                          380.00
Payment received.
"""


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
        "line_items": [dict(LINE_ITEM)],
        "totals_check": True,
    }
    base.update(overrides)
    return base


def _patch(monkeypatch, fields: dict, score: float = 0.99, reconciles: bool = True):
    """High score + reconciling totals: only the document type may stop an auto-draft."""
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
    monkeypatch.setattr(documents_router, "totals_reconcile", lambda s, t, tot: reconciles)
    monkeypatch.setattr(documents_router, "composite_confidence", lambda signals: score)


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


def _bill_count(doc_id: int) -> int:
    db = SessionLocal()
    try:
        return db.query(Bill).filter_by(document_id=doc_id).count()
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Part 1: the classification reason is stored and exposed
# --------------------------------------------------------------------------- #

def test_classification_reason_is_stored_and_in_the_detail_response(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields(PAYMENT_TEXT))
    with TestClient(app) as client:
        body = _process(client, "payment_confirmation")
        detail = client.get(f"/documents/{body['id']}").json()
    assert body["doc_type"] == "remittance"
    assert body["classification_reason"].startswith("remittance — ")
    assert "'payment' wording" in body["classification_reason"]
    assert detail["classification_reason"] == body["classification_reason"]


def test_unprocessed_document_has_no_reason_yet():
    init_db()
    with TestClient(app) as client:
        doc_id = _upload(client, "fresh")
        detail = client.get(f"/documents/{doc_id}").json()
    assert detail["classification_reason"] is None


# --------------------------------------------------------------------------- #
# Part 3: draft bill for remittance / other with an amount — always to review
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "stem,raw_text,doc_type",
    [
        ("payment_confirmation", PAYMENT_TEXT, "remittance"),
        ("scan", OTHER_TEXT, "other"),
    ],
)
def test_non_invoice_with_total_and_items_gets_a_draft_bill_and_review(
    monkeypatch, stem, raw_text, doc_type
):
    init_db()
    _patch(monkeypatch, _fields(raw_text), score=0.99, reconciles=True)
    with TestClient(app) as client:
        body = _process(client, stem)
        queue = client.get("/documents", params={"status": "review"}).json()
    assert body["doc_type"] == doc_type
    assert body["bill"] is not None and body["bill"]["status"] == "draft"
    assert body["extraction"]["total"] == "1180.00"  # fields pre-filled for review
    assert body["status"] == "review"  # never auto_drafted, despite 0.99
    assert body["confidence"] == 0.99  # the score is still recorded
    assert body["id"] in [d["id"] for d in queue]


@pytest.mark.parametrize(
    "overrides",
    [
        {"subtotal": None, "tax": None, "line_items": []},  # a total only
        {"subtotal": None, "tax": None, "total": None},  # a line item only
    ],
    ids=["total-only", "line-item-only"],
)
def test_either_a_total_or_a_line_item_is_enough_for_a_bill(monkeypatch, overrides):
    init_db()
    _patch(monkeypatch, _fields(OTHER_TEXT, **overrides))
    with TestClient(app) as client:
        body = _process(client, "scan")
    assert body["doc_type"] == "other"
    assert body["bill"] is not None
    assert body["status"] == "review"


def test_non_invoice_is_forced_to_review_even_before_scoring_exists(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields(PAYMENT_TEXT))

    def _not_built(signals):
        raise NotImplementedError

    monkeypatch.setattr(documents_router, "composite_confidence", _not_built)
    with TestClient(app) as client:
        body = _process(client, "payment_confirmation")
    assert body["bill"] is not None
    assert body["status"] == "review"  # not 'extracted': the queue is where it is handled


def test_other_document_with_nothing_extracted_gets_no_bill_and_stays_quiet(monkeypatch):
    # Calendar invites, CVs and the like: no amount, so no bill and no queue noise.
    init_db()
    _patch(monkeypatch, _fields(OTHER_TEXT, subtotal=None, tax=None, total=None, line_items=[]))
    with TestClient(app) as client:
        body = _process(client, "scan")
    assert body["doc_type"] == "other"
    assert body["bill"] is None
    assert body["status"] == "extracted"


def test_purchase_order_never_gets_a_bill(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields("Purchase Order PO-77"))
    with TestClient(app) as client:
        body = _process(client, "PO")
    assert body["doc_type"] == "purchase_order"
    assert body["bill"] is None
    assert body["status"] == "extracted"
    assert _bill_count(body["id"]) == 0


def test_vendor_receipt_with_items_and_total_is_processed_as_an_invoice(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields(POS_TEXT))
    with TestClient(app) as client:
        body = _process(client, "receipt")
    assert body["doc_type"] == "invoice"
    assert "itemised lines + total" in body["classification_reason"]
    assert body["bill"]["status"] == "draft"
    assert body["status"] == "auto_drafted"  # a real invoice may auto-draft; gate + score decide


def test_invoice_still_goes_through_the_hard_gate(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields("Invoice No: INV-1"), reconciles=False, score=0.99)
    with TestClient(app) as client:
        body = _process(client, "invoice")
    assert body["doc_type"] == "invoice"
    assert body["status"] == "review"


# --------------------------------------------------------------------------- #
# Part 3: POST /documents/{id}/treat-as-invoice
# --------------------------------------------------------------------------- #

def test_treat_as_invoice_reclassifies_logs_and_enters_the_approve_flow(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields(OTHER_TEXT))
    with TestClient(app) as client:
        before = _process(client, "scan")
        assert before["doc_type"] == "other"
        r = client.post(f"/documents/{before['id']}/treat-as-invoice")
        assert r.status_code == 200
        body = r.json()

        assert body["doc_type"] == "invoice"
        assert body["status"] == "review"
        assert body["bill"]["status"] == "draft"
        # The extraction is immutable and the classifier's own reason is kept.
        assert body["extraction"] == before["extraction"]
        assert body["classification_reason"] == before["classification_reason"]

        approved = client.post(f"/documents/{before['id']}/approve")
        assert approved.status_code == 200
        assert approved.json()["bill"]["status"] == "approved"

    actions = _actions(before["id"], field="doc_type")
    assert len(actions) == 1
    assert actions[0].user_action == "correct"
    assert actions[0].old_value == "other"
    assert actions[0].new_value == "invoice"


def test_treat_as_invoice_creates_the_missing_bill(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields(OTHER_TEXT, subtotal=None, tax=None, total=None, line_items=[]))
    with TestClient(app) as client:
        before = _process(client, "scan")
        assert before["bill"] is None and before["status"] == "extracted"
        r = client.post(f"/documents/{before['id']}/treat-as-invoice")
    assert r.status_code == 200
    body = r.json()
    assert body["doc_type"] == "invoice"
    assert body["bill"] is not None and body["bill"]["status"] == "draft"
    assert body["status"] == "review"
    assert len(body["bill"]["matches"]) == 1  # matched like any other bill
    assert _bill_count(before["id"]) == 1


def test_treat_as_invoice_is_idempotent(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields(PAYMENT_TEXT))
    with TestClient(app) as client:
        doc_id = _process(client, "payment_confirmation")["id"]
        first = client.post(f"/documents/{doc_id}/treat-as-invoice")
        second = client.post(f"/documents/{doc_id}/treat-as-invoice")
    assert first.status_code == 200 and second.status_code == 200
    assert second.json() == first.json()
    assert len(_actions(doc_id, field="doc_type")) == 1
    assert _bill_count(doc_id) == 1


def test_treat_as_invoice_on_an_invoice_with_a_bill_changes_nothing(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields("Invoice No: INV-1"))
    with TestClient(app) as client:
        before = _process(client, "invoice")
        r = client.post(f"/documents/{before['id']}/treat-as-invoice")
    assert r.status_code == 200
    assert r.json() == before  # status, bill and extraction exactly as they were
    assert _actions(before["id"]) == []


def test_treat_as_invoice_404_for_a_missing_document():
    init_db()
    with TestClient(app) as client:
        r = client.post("/documents/999999/treat-as-invoice")
    assert r.status_code == 404


def test_treat_as_invoice_needs_a_processed_document():
    init_db()
    with TestClient(app) as client:
        doc_id = _upload(client, "fresh")
        r = client.post(f"/documents/{doc_id}/treat-as-invoice")
        detail = client.get(f"/documents/{doc_id}").json()
    assert r.status_code == 409
    assert detail["doc_type"] is None  # nothing was changed
    assert _actions(doc_id) == []


def test_treat_as_invoice_refuses_once_the_bill_is_approved(monkeypatch):
    init_db()
    _patch(monkeypatch, _fields(PAYMENT_TEXT))
    with TestClient(app) as client:
        doc_id = _process(client, "payment_confirmation")["id"]
        assert client.post(f"/documents/{doc_id}/approve").status_code == 200
        r = client.post(f"/documents/{doc_id}/treat-as-invoice")
        detail = client.get(f"/documents/{doc_id}").json()
    assert r.status_code == 409
    assert detail["doc_type"] == "remittance"
    assert detail["status"] == "approved"
    assert _actions(doc_id, field="doc_type") == []
