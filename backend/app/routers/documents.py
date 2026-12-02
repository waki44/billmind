"""Document endpoints — the review queue's API.

Working today (Day 1): upload, list (review queue), detail, reject, correct
(corrections are logged to review_actions; extractions stay immutable).
Approve posts to QuickBooks Online sandbox in Week 3 — until then it is an
honest stub that says so, instead of pretending to post.
"""
import shutil
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import Bill, Document, Extraction, ExtractionLineItem, Match, ReviewAction, Vendor
from ..pipeline.classify import classify_document
from ..pipeline.confidence import composite_confidence, totals_reconcile
from ..pipeline.extract import extract_fields
from ..pipeline.gl import predict_gl_account
from ..pipeline.matching import find_po_for_invoice, is_duplicate
from ..schemas import CorrectionIn, DocumentDetailOut, DocumentOut
from ..textutil import normalise_name

router = APIRouter(prefix="/documents", tags=["documents"])


@router.post("/upload", response_model=DocumentOut, status_code=201)
def upload_document(file: UploadFile = File(...), db: Session = Depends(get_db)):
    """Manual intake: store the file, create the document row.

    Classification + extraction run via POST /documents/{id}/process.
    """
    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)
    dest = upload_dir / file.filename
    with dest.open("wb") as out:
        shutil.copyfileobj(file.file, out)

    doc = Document(source="upload", file_path=str(dest), status="received")
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc


def _to_decimal(value) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _to_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


@router.post("/{document_id}/process", response_model=DocumentDetailOut)
def process_document(document_id: int, db: Session = Depends(get_db)):
    """Run the Week-1 pipeline on one document: extract, then classify.

    Extraction runs first because the classifier's second signal is the
    extracted raw text. The result is stored as an immutable Extraction row;
    processing the same document twice is refused (409) rather than
    overwriting history.
    """
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="document not found")
    if doc.extraction is not None:
        raise HTTPException(
            status_code=409,
            detail="document already processed; extractions are immutable",
        )
    try:
        fields = extract_fields(doc.file_path)
    except NotImplementedError:
        raise HTTPException(
            status_code=501,
            detail="extraction chain lands in Week 1 (Day 5-7); not built yet",
        )

    extraction = Extraction(
        document_id=doc.id,
        stage_used=str(fields.get("stage_used") or "text"),
        raw_json=fields,
        vendor_text=fields.get("vendor_text"),
        invoice_number=fields.get("invoice_number"),
        invoice_date=_to_date(fields.get("invoice_date")),
        due_date=_to_date(fields.get("due_date")),
        subtotal=_to_decimal(fields.get("subtotal")),
        tax=_to_decimal(fields.get("tax")),
        total=_to_decimal(fields.get("total")),
        currency=fields.get("currency"),
    )
    for item in fields.get("line_items") or []:
        extraction.line_items.append(
            ExtractionLineItem(
                description=str(item.get("description") or ""),
                qty=_to_decimal(item.get("qty")),
                unit_price=_to_decimal(item.get("unit_price")),
                amount=_to_decimal(item.get("amount")),
            )
        )
    db.add(extraction)

    # GL prediction (Week 2, Day 10-11): one prediction per line item, with
    # a shown reason. The vendor is matched on the normalised name; no
    # match means vendor_id None and the predictor leans on history alone.
    # Until gl.py lands, the stub raises NotImplementedError and the GL
    # fields honestly stay empty.
    vendor_id = None
    if extraction.vendor_text:
        vendor = (
            db.query(Vendor)
            .filter_by(normalised_name=normalise_name(extraction.vendor_text))
            .first()
        )
        vendor_id = vendor.id if vendor else None
    for item in extraction.line_items:
        try:
            pred = predict_gl_account(item.description, vendor_id, db)
        except NotImplementedError:
            break
        item.predicted_gl_account_id = pred.get("gl_account_id")
        item.gl_confidence = pred.get("confidence")
        item.gl_reason = pred.get("reason")

    doc.doc_type = classify_document(doc.file_path, fields.get("raw_text"))

    # Three-way match + duplicate detection (Week 2, Day 12): invoices become
    # bills; the match verdict lands on the matches table. A suspected
    # duplicate goes straight to the review queue. Until matching.py lands,
    # its stubs raise NotImplementedError and the bill is created without a
    # match row — honest, not faked.
    duplicate = False
    match_result = None
    if doc.doc_type == "invoice":
        bill = Bill(document_id=doc.id, vendor_id=vendor_id, status="draft")
        db.add(bill)
        db.flush()
        try:
            match_result = find_po_for_invoice(extraction, db)
            db.add(
                Match(
                    bill_id=bill.id,
                    po_id=match_result.get("po_id"),
                    match_type=match_result.get("match_type") or "none",
                    qty_diff=_to_decimal(match_result.get("qty_diff")),
                    price_diff=_to_decimal(match_result.get("price_diff")),
                    amount_diff=_to_decimal(match_result.get("amount_diff")),
                    verdict=match_result.get("verdict"),
                )
            )
        except NotImplementedError:
            pass
        try:
            duplicate = bool(is_duplicate(extraction, db))
        except NotImplementedError:
            duplicate = False

    doc.status = "review" if duplicate else "extracted"

    # Composite confidence + totals hard gate (Week 2, Day 13-14). The gate
    # is checked before the score is consulted: totals that do not
    # reconcile can NEVER auto-draft, whatever the score says. Until
    # confidence.py lands, its stubs raise NotImplementedError and the
    # document keeps the pre-confidence status above.
    if doc.doc_type == "invoice":
        try:
            reconciles = totals_reconcile(
                extraction.subtotal, extraction.tax, extraction.total
            )
            amounts = [i.amount for i in extraction.line_items if i.amount is not None]
            items_sum_ok = None
            if amounts and extraction.subtotal is not None:
                items_sum_ok = abs(sum(amounts) - extraction.subtotal) <= Decimal("0.02")
            gl_scores = [
                i.gl_confidence for i in extraction.line_items if i.gl_confidence is not None
            ]
            signals = {
                "stage_used": extraction.stage_used,
                "totals_reconcile": reconciles,
                "line_items_sum_to_subtotal": items_sum_ok,
                "vendor_recognised": vendor_id is not None,
                "is_duplicate": duplicate,
                "match_verdict": (match_result or {}).get("verdict"),
                "gl_confidence_min": min(gl_scores) if gl_scores else None,
                "fields_present": {
                    "vendor": bool(extraction.vendor_text),
                    "invoice_number": bool(extraction.invoice_number),
                    "total": extraction.total is not None,
                    "date": extraction.invoice_date is not None,
                },
            }
            score = composite_confidence(signals)
            doc.confidence = score
            if not reconciles or duplicate:
                doc.status = "review"
            elif score >= settings.auto_post_threshold:
                doc.status = "auto_drafted"
            else:
                doc.status = "review"
        except NotImplementedError:
            pass

    db.commit()
    db.refresh(doc)
    return doc


@router.get("", response_model=list[DocumentOut])
def list_documents(status: str | None = None, db: Session = Depends(get_db)):
    """The review queue is GET /documents?status=review."""
    q = db.query(Document)
    if status:
        q = q.filter(Document.status == status)
    return q.order_by(Document.created_at.desc()).all()


@router.get("/{document_id}", response_model=DocumentDetailOut)
def get_document(document_id: int, db: Session = Depends(get_db)):
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="document not found")
    return doc


@router.post("/{document_id}/correct", status_code=201)
def correct_document(document_id: int, correction: CorrectionIn, db: Session = Depends(get_db)):
    """Save a field correction — logged, never edited in place."""
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="document not found")
    action = ReviewAction(
        document_id=doc.id,
        user_action="correct",
        field=correction.field,
        old_value=correction.old_value,
        new_value=correction.new_value,
    )
    db.add(action)
    db.commit()
    db.refresh(action)
    return {"review_action_id": action.id, "document_id": doc.id}


@router.post("/{document_id}/reject", response_model=DocumentOut)
def reject_document(document_id: int, db: Session = Depends(get_db)):
    """Not an invoice / unusable."""
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="document not found")
    doc.status = "rejected"
    db.add(ReviewAction(document_id=doc.id, user_action="reject"))
    db.commit()
    db.refresh(doc)
    return doc


@router.post("/{document_id}/approve")
def approve_document(document_id: int, db: Session = Depends(get_db)):
    """Post the bill to QuickBooks Online sandbox (idempotent).

    Week 3, Day 18-19. Until the QBO integration lands this returns 501 on
    purpose: an approve that silently does nothing would be worse than an
    honest 'not built yet'.
    """
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="document not found")
    raise HTTPException(
        status_code=501,
        detail="QuickBooks posting lands in Week 3 (Day 18-19); CSV export is the interim sink.",
    )
