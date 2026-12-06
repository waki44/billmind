"""Document endpoints — the review queue's API.

Working today: upload, process (single + batch), list (review queue),
detail, correct (corrections are logged to review_actions; extractions
stay immutable), reject, approve (human sign-off), treat-as-invoice (a
human reclassifies a document the classifier got wrong, logged as a
review action), CSV export of approved bills. Posting to QuickBooks
Online (POST /{id}/post-qbo) is an honest 501 until the Intuit
integration lands in Week 3.

No dead-end documents: every document that carries an amount (a total or
a line item) gets a draft bill and a place in the review queue, whatever
the classifier called it, and every verdict comes with a stored reason.
"""
import csv
import io
import shutil
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..qbo import post_bill_to_qbo
from ..models import (
    Bill,
    Document,
    Extraction,
    ExtractionLineItem,
    GLAccount,
    Match,
    ReviewAction,
    Vendor,
)
from ..pipeline.classify import classify_with_reason
from ..pipeline.confidence import composite_confidence, totals_reconcile
from ..pipeline.extract import extract_fields
from ..pipeline.gl import predict_gl_account
from ..pipeline.matching import find_po_for_invoice, is_duplicate
from ..schemas import (
    CorrectionIn,
    DocumentDetailOut,
    DocumentOut,
    LineItemGLIn,
    LineItemIn,
)
from ..textutil import normalise_name

router = APIRouter(prefix="/documents", tags=["documents"])


ALLOWED_UPLOAD_EXT = {".pdf", ".png", ".jpg", ".jpeg"}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB


@router.post("/upload", response_model=DocumentOut, status_code=201)
def upload_document(file: UploadFile = File(...), db: Session = Depends(get_db)):
    """Manual intake: store the file, create the document row.

    Classification + extraction run via POST /documents/{id}/process.
    Only PDF / image files, max 10 MB.
    """
    # Basename only — never let a filename escape the upload dir.
    name = Path(file.filename or "").name
    if Path(name).suffix.lower() not in ALLOWED_UPLOAD_EXT:
        raise HTTPException(
            status_code=422,
            detail="Only PDF or image files are allowed",
        )

    # Prefer Content-Length when the client sent it; still stream with a hard cap.
    cl = file.headers.get("content-length") if file.headers else None
    if cl is not None:
        try:
            if int(cl) > MAX_UPLOAD_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail="File is too large (max 10 MB)",
                )
        except ValueError:
            pass

    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)
    dest = upload_dir / name

    written = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = file.file.read(1024 * 64)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    out.close()
                    dest.unlink(missing_ok=True)
                    raise HTTPException(
                        status_code=413,
                        detail="File is too large (max 10 MB)",
                    )
                out.write(chunk)
    except HTTPException:
        raise
    except Exception:
        dest.unlink(missing_ok=True)
        raise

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
        _process_document(doc, db)
    except NotImplementedError:
        raise HTTPException(
            status_code=501,
            detail="extraction chain lands in Week 1 (Day 5-7); not built yet",
        )
    db.commit()
    db.refresh(doc)
    return doc


@router.post("/process-pending")
def process_pending(db: Session = Depends(get_db)):
    """Process every received-but-unprocessed document in one call.

    Gmail sync lands attachments as status='received'; this is the batch
    counterpart of POST /{id}/process so a sync can be followed by one
    call instead of N. One bad file never kills the batch: failures are
    reported per document and the rest still process.
    """
    pending = (
        db.query(Document)
        .filter(Document.status == "received")
        .order_by(Document.created_at.asc())
        .all()
    )
    summary = {"processed": 0, "auto_drafted": 0, "review": 0, "failed": []}
    for doc in pending:
        if doc.extraction is not None:
            continue
        try:
            _process_document(doc, db)
            db.commit()
        except Exception as exc:  # per-document isolation, reported honestly
            db.rollback()
            summary["failed"].append({"document_id": doc.id, "error": str(exc)})
            continue
        summary["processed"] += 1
        if doc.status == "auto_drafted":
            summary["auto_drafted"] += 1
        elif doc.status == "review":
            summary["review"] += 1
    return summary


# Types that are not invoices but still enter the bill flow when they carry an amount.
# Purchase orders are deliberately absent: a PO is a commitment, never a payable.
_BILLABLE_NON_INVOICE_TYPES = ("remittance", "other")


def _resolve_vendor_id(extraction: Extraction, db: Session) -> int | None:
    """Known vendor for the extracted name (normalised match), else None."""
    if not extraction.vendor_text:
        return None
    vendor = (
        db.query(Vendor)
        .filter_by(normalised_name=normalise_name(extraction.vendor_text))
        .first()
    )
    return vendor.id if vendor else None


def _attach_draft_bill(
    doc: Document, extraction: Extraction, vendor_id: int | None, db: Session
) -> dict | None:
    """Create the draft Bill plus its three-way-match row (Week 2, Day 12).

    Returns the match result, or None until matching.py lands — its stub
    raises NotImplementedError and the bill is then created without a match
    row: honest, not faked. Flushes but does not commit.
    """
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
        return None
    return match_result


def _process_document(doc: Document, db: Session) -> None:
    """The pipeline itself: extract -> classify -> GL -> match -> confidence.

    Shared by the single-document and batch endpoints. Does not commit;
    the caller owns the transaction.

    Which documents get a draft bill: every invoice (as always), plus any
    remittance or 'other' document whose extraction has a total or at least
    one line item — otherwise a misclassified payable would be a dead end
    with nothing to review or approve. Purchase orders never get a bill.
    A bill on a non-invoice is a human's call: such a document is forced
    into the review queue and can never auto-draft, whatever its score.
    """
    fields = extract_fields(doc.file_path)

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
    vendor_id = _resolve_vendor_id(extraction, db)
    for item in extraction.line_items:
        try:
            pred = predict_gl_account(item.description, vendor_id, db)
        except NotImplementedError:
            break
        item.predicted_gl_account_id = pred.get("gl_account_id")
        item.gl_confidence = pred.get("confidence")
        item.gl_reason = pred.get("reason")

    verdict = classify_with_reason(doc.file_path, fields.get("raw_text"))
    doc.doc_type = verdict.doc_type
    doc.classification_reason = verdict.reason

    has_amount = extraction.total is not None or bool(extraction.line_items)
    has_bill = doc.doc_type == "invoice" or (
        doc.doc_type in _BILLABLE_NON_INVOICE_TYPES and has_amount
    )

    # Three-way match + duplicate detection (Week 2, Day 12): documents that
    # enter the bill flow become bills; the match verdict lands on the matches
    # table. A suspected duplicate goes straight to the review queue. Until
    # matching.py lands, its stubs raise NotImplementedError and the bill is
    # created without a match row — honest, not faked.
    duplicate = False
    match_result = None
    if has_bill:
        match_result = _attach_draft_bill(doc, extraction, vendor_id, db)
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
    if has_bill:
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

        # Only a real invoice may auto-draft. A bill on a remittance / 'other'
        # document needs a human to confirm what it is, so it is forced into
        # review whatever the score said (or even if scoring is not built yet).
        if doc.doc_type != "invoice":
            doc.status = "review"


@router.get("", response_model=list[DocumentOut])
def list_documents(status: str | None = None, db: Session = Depends(get_db)):
    """The review queue is GET /documents?status=review."""
    q = db.query(Document)
    if status:
        q = q.filter(Document.status == status)
    return q.order_by(Document.created_at.desc()).all()


@router.get("/export.csv")
def export_approved_csv(db: Session = Depends(get_db)):
    """Approved/posted bills as CSV — the interim sink until QBO posting.

    One row per line item (the shape accountants import), with the
    predicted GL code + name so the coding is visible outside the app.
    Defined before /{document_id} so 'export.csv' is never read as an id.
    """
    bills = (
        db.query(Bill)
        .filter(Bill.status.in_(["approved", "posted"]))
        .order_by(Bill.id.asc())
        .all()
    )
    gl_by_id = {g.id: g for g in db.query(GLAccount).all()}
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        [
            "bill_id", "vendor", "invoice_number", "invoice_date", "due_date",
            "currency", "line_description", "qty", "unit_price", "amount",
            "gl_code", "gl_name", "bill_total", "bill_status",
        ]
    )
    for bill in bills:
        ext = bill.document.extraction
        if ext is None:
            continue
        vendor_name = bill.vendor.name if bill.vendor else (ext.vendor_text or "")
        for item in ext.line_items:
            gl = gl_by_id.get(item.predicted_gl_account_id)
            writer.writerow(
                [
                    bill.id,
                    vendor_name,
                    ext.invoice_number or "",
                    ext.invoice_date.isoformat() if ext.invoice_date else "",
                    ext.due_date.isoformat() if ext.due_date else "",
                    ext.currency or "",
                    item.description,
                    item.qty if item.qty is not None else "",
                    item.unit_price if item.unit_price is not None else "",
                    item.amount if item.amount is not None else "",
                    gl.code if gl else "",
                    gl.name if gl else "",
                    ext.total if ext.total is not None else "",
                    bill.status,
                ]
            )
    return Response(
        content=out.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=billmind-approved-bills.csv"},
    )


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


@router.post("/{document_id}/approve", response_model=DocumentDetailOut)
def approve_document(document_id: int, db: Session = Depends(get_db)):
    """Human sign-off: the bill is approved and ready to post.

    Approval and posting are separate steps on purpose — approval is a
    judgement recorded here (bill -> approved, review action logged);
    posting to QuickBooks is POST /{id}/post-qbo, which stays an honest
    501 until the QBO integration lands (Week 3, Day 18-19). CSV export
    is the interim sink.
    """
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="document not found")
    if doc.bill is None:
        raise HTTPException(
            status_code=409,
            detail="document has no bill (only processed invoices can be approved)",
        )
    if doc.bill.status in ("approved", "posted"):
        raise HTTPException(status_code=409, detail=f"bill already {doc.bill.status}")
    doc.bill.status = "approved"
    doc.status = "approved"
    db.add(ReviewAction(document_id=doc.id, user_action="approve"))
    db.commit()
    db.refresh(doc)
    return doc


@router.post("/{document_id}/treat-as-invoice", response_model=DocumentDetailOut)
def treat_as_invoice(document_id: int, db: Session = Depends(get_db)):
    """Human override: this document is a payable the classifier did not call one.

    Reclassifies to 'invoice' (logged as a review action — the extraction and
    the classifier's own reason stay untouched), creates the draft bill if
    there is none, and puts the document in the review queue to approve like
    any other. Idempotent: an invoice that already has a bill is returned
    as it is, with nothing logged.
    """
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="document not found")
    if doc.doc_type == "invoice" and doc.bill is not None:
        return doc

    extraction = doc.extraction
    if extraction is None:
        raise HTTPException(
            status_code=409,
            detail="document has not been processed yet; process it before reclassifying",
        )
    if doc.bill is not None and doc.bill.status in ("approved", "posted"):
        raise HTTPException(
            status_code=409,
            detail=f"bill already {doc.bill.status}; cannot reclassify the document",
        )

    previous = doc.doc_type
    if previous != "invoice":
        doc.doc_type = "invoice"
        db.add(
            ReviewAction(
                document_id=doc.id,
                user_action="correct",
                field="doc_type",
                old_value=previous,
                new_value="invoice",
            )
        )
    if doc.bill is None:
        _attach_draft_bill(doc, extraction, _resolve_vendor_id(extraction, db), db)
    doc.status = "review"
    db.commit()
    db.refresh(doc)
    return doc



def _assert_editable(doc: Document) -> None:
    """Approved/posted documents cannot gain new lines or GL edits."""
    if doc.status in ("approved", "posted") or (
        doc.bill is not None and doc.bill.status in ("approved", "posted")
    ):
        raise HTTPException(
            status_code=409,
            detail="This bill is already approved or posted — line items cannot be changed.",
        )


@router.post("/{document_id}/line-items", response_model=DocumentDetailOut)
def add_line_item(document_id: int, body: LineItemIn, db: Session = Depends(get_db)):
    """Add a line item by hand when extraction found none (or missed some).

    Creates a new ExtractionLineItem — never edits an existing extracted row.
    When the user picks a GL account, confidence is 1.0 and the reason records
    that it was set manually. Logs a ReviewAction for the audit trail.
    """
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="document not found")
    _assert_editable(doc)
    if doc.extraction is None:
        raise HTTPException(
            status_code=409,
            detail="Document has not been processed yet — process it before adding line items.",
        )

    if body.gl_account_id is not None and db.get(GLAccount, body.gl_account_id) is None:
        raise HTTPException(status_code=422, detail="GL account not found")

    item = ExtractionLineItem(
        extraction_id=doc.extraction.id,
        description=body.description.strip(),
        qty=_to_decimal(body.qty),
        unit_price=_to_decimal(body.unit_price),
        amount=_to_decimal(body.amount),
        predicted_gl_account_id=body.gl_account_id,
        gl_confidence=1.0 if body.gl_account_id is not None else None,
        gl_reason="Added manually by user",
    )
    db.add(item)
    db.add(
        ReviewAction(
            document_id=doc.id,
            user_action="add_line_item",
            field="line_items",
            old_value=None,
            new_value=body.description.strip(),
        )
    )
    db.commit()
    db.refresh(doc)
    return doc


@router.post("/{document_id}/line-items/{item_id}/gl", response_model=DocumentDetailOut)
def set_line_item_gl(
    document_id: int,
    item_id: int,
    body: LineItemGLIn,
    db: Session = Depends(get_db),
):
    """Set or change the GL account on one line item by hand.

    Does not rewrite the description/qty/amount — only the coding fields.
    Logs a ReviewAction (user_action=correct, field=gl_account_id).
    """
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="document not found")
    _assert_editable(doc)
    if doc.extraction is None:
        raise HTTPException(status_code=409, detail="Document has not been processed yet.")

    item = db.get(ExtractionLineItem, item_id)
    if item is None or item.extraction_id != doc.extraction.id:
        raise HTTPException(status_code=404, detail="line item not found on this document")

    if db.get(GLAccount, body.gl_account_id) is None:
        raise HTTPException(status_code=422, detail="GL account not found")

    old = "" if item.predicted_gl_account_id is None else str(item.predicted_gl_account_id)
    item.predicted_gl_account_id = body.gl_account_id
    item.gl_confidence = 1.0
    item.gl_reason = "Set manually by user"

    db.add(
        ReviewAction(
            document_id=doc.id,
            user_action="correct",
            field="gl_account_id",
            old_value=old,
            new_value=str(body.gl_account_id),
        )
    )
    db.commit()
    db.refresh(doc)
    return doc


@router.post("/{document_id}/post-qbo")
def post_to_qbo(document_id: int, db: Session = Depends(get_db)):
    """Post an approved bill to QuickBooks Online (sandbox). Idempotent."""
    return post_bill_to_qbo(document_id, db)