"""Real GL predictor tests (gl.py, Day 10-11): similarity vote over posted
history, vendor-default fallback, and the no-signal case.

History fixtures are posted bills — the human-approved ground truth the
predictor is allowed to learn from.
"""
import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_billmind.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import SessionLocal, init_db  # noqa: E402
from app.models import (  # noqa: E402
    Bill,
    Document,
    Extraction,
    ExtractionLineItem,
    GLAccount,
    Vendor,
)
from app.pipeline.gl import predict_gl_account  # noqa: E402
from app.textutil import normalise_name  # noqa: E402


def _account(db, code: str, name: str) -> GLAccount:
    acct = db.query(GLAccount).filter_by(code=code).first()
    if acct is None:
        acct = GLAccount(code=code, name=name)
        db.add(acct)
        db.flush()
    return acct


def _posted_history(db, vendor: Vendor, account: GLAccount, description: str) -> None:
    doc = Document(source="upload", file_path=f"uploads/{description[:20]}.pdf", status="posted")
    db.add(doc)
    db.flush()
    ext = Extraction(document_id=doc.id, stage_used="text")
    ext.line_items.append(
        ExtractionLineItem(description=description, predicted_gl_account_id=account.id)
    )
    db.add(ext)
    db.add(Bill(document_id=doc.id, vendor_id=vendor.id, status="posted"))
    db.flush()


def _fixtures():
    init_db()
    db = SessionLocal()
    hosting = _account(db, "5200", "Cloud Hosting & Infrastructure")
    supplies = _account(db, "5000", "Office Supplies")
    vendor = (
        db.query(Vendor)
        .filter_by(normalised_name=normalise_name("CloudServe Hosting (Pvt) Ltd"))
        .first()
    )
    if vendor is None:
        vendor = Vendor(
            name="CloudServe Hosting (Pvt) Ltd",
            normalised_name=normalise_name("CloudServe Hosting (Pvt) Ltd"),
            default_gl_account_id=hosting.id,
        )
        db.add(vendor)
        db.flush()
    # Only seed history once (the test DB file persists across runs).
    marker = "VPS hosting monthly plan"
    exists = (
        db.query(ExtractionLineItem).filter_by(description=marker).first() is not None
    )
    if not exists:
        _posted_history(db, vendor, hosting, marker)
        _posted_history(db, vendor, hosting, "VPS hosting monthly renewal")
        _posted_history(db, vendor, supplies, "Printer paper A4 ream")
    db.commit()
    return db, vendor, hosting, supplies


def test_similarity_vote_uses_posted_history():
    db, vendor, hosting, _ = _fixtures()
    try:
        pred = predict_gl_account("VPS hosting monthly", vendor.id, db)
    finally:
        db.close()
    assert pred["gl_account_id"] == hosting.id
    assert pred["confidence"] >= 0.6
    assert "past posted" in pred["reason"]


def test_vendor_default_fallback():
    db, vendor, hosting, _ = _fixtures()
    try:
        pred = predict_gl_account("Completely unrelated xyzzy item", vendor.id, db)
    finally:
        db.close()
    assert pred["gl_account_id"] == hosting.id
    assert pred["confidence"] == 0.7
    assert "default" in pred["reason"]


def test_no_signal_returns_none():
    db, _, _, _ = _fixtures()
    try:
        pred = predict_gl_account("Completely unrelated xyzzy item", None, db)
    finally:
        db.close()
    assert pred["gl_account_id"] is None
    assert pred["confidence"] == 0.0
