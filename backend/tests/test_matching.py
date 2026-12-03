"""Real matcher tests (matching.py, Day 12): matched / short_pay / no_po
verdicts and duplicate detection, against a seeded vendor + PO.
"""
import os
import sys
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_billmind.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import SessionLocal, init_db  # noqa: E402
from app.models import (  # noqa: E402
    Document,
    Extraction,
    ExtractionLineItem,
    POLineItem,
    PurchaseOrder,
    Vendor,
)
from app.pipeline.matching import find_po_for_invoice, is_duplicate  # noqa: E402
from app.textutil import normalise_name  # noqa: E402


def _fixtures():
    init_db()
    db = SessionLocal()
    vendor = (
        db.query(Vendor)
        .filter_by(normalised_name=normalise_name("TechMart Supplies"))
        .first()
    )
    if vendor is None:
        vendor = Vendor(
            name="TechMart Supplies",
            normalised_name=normalise_name("TechMart Supplies"),
        )
        db.add(vendor)
        db.flush()
    po = db.query(PurchaseOrder).filter_by(po_number="PO-77").first()
    if po is None:
        po = PurchaseOrder(
            vendor_id=vendor.id,
            po_number="PO-77",
            total=Decimal("1180.00"),
            status="open",
        )
        po.line_items.append(
            POLineItem(
                description="Printer paper A4",
                qty=Decimal("10"),
                unit_price=Decimal("100.00"),
                amount=Decimal("1000.00"),
            )
        )
        db.add(po)
    db.commit()
    return db, vendor, po


def _extraction(db, total: str, po_reference: str | None, number: str = "INV-1") -> Extraction:
    doc = Document(source="upload", file_path=f"uploads/{number}.pdf", status="extracted")
    db.add(doc)
    db.flush()
    ext = Extraction(
        document_id=doc.id,
        stage_used="text",
        vendor_text="TechMart Supplies",
        invoice_number=number,
        total=Decimal(total),
        raw_json={"po_reference": po_reference},
    )
    ext.line_items.append(
        ExtractionLineItem(
            description="Printer paper A4",
            qty=Decimal("10"),
            unit_price=Decimal("100.00"),
            amount=Decimal("1000.00"),
        )
    )
    db.add(ext)
    db.commit()
    return ext


def test_matched_verdict():
    db, _, po = _fixtures()
    try:
        ext = _extraction(db, "1180.00", "PO-77", number="INV-MATCH-1")
        result = find_po_for_invoice(ext, db)
    finally:
        db.close()
    assert result["po_id"] == po.id
    assert result["match_type"] == "exact"
    assert result["verdict"] == "matched"
    assert result["amount_diff"] == Decimal("0.00")


def test_short_pay_verdict():
    db, _, _ = _fixtures()
    try:
        ext = _extraction(db, "900.00", "PO-77", number="INV-SHORT-1")
        result = find_po_for_invoice(ext, db)
    finally:
        db.close()
    assert result["verdict"] == "short_pay"
    assert result["amount_diff"] == Decimal("-280.00")


def test_no_po_verdict():
    db, _, _ = _fixtures()
    try:
        ext = _extraction(db, "5000.00", None, number="INV-NOPO-1")
        result = find_po_for_invoice(ext, db)
    finally:
        db.close()
    assert result["po_id"] is None
    assert result["verdict"] == "no_po"


def test_duplicate_detection():
    import uuid

    # Unique invoice numbers per run: the shared test DB persists
    # between runs, so fixed numbers would make a re-run's "third"
    # extraction an exact duplicate of a leftover row from the
    # previous run.
    suffix = uuid.uuid4().hex[:8]
    db, _, _ = _fixtures()
    try:
        first = _extraction(db, "1180.00", "PO-77", number=f"INV-DUP-{suffix}")
        second = _extraction(db, "1180.00", "PO-77", number=f"INV-DUP-{suffix}")
        assert is_duplicate(second, db) is True
        # A genuinely different number (fuzzy similarity well under the
        # duplicate threshold) with the same total/vendor is NOT a dup.
        third = _extraction(db, "1180.00", "PO-77", number=f"INV-OTHER-{suffix}")
        assert is_duplicate(third, db) is False
        assert first.id != second.id
    finally:
        db.close()
