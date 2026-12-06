"""Request/response models for the API."""
from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, field_validator


class LineItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    description: str
    qty: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None
    predicted_gl_account_id: int | None = None
    gl_confidence: float | None = None
    gl_reason: str | None = None


class ExtractionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    stage_used: str
    vendor_text: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    total: Decimal | None = None
    currency: str | None = None
    line_items: list[LineItemOut] = []


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str
    message_id: str | None = None
    file_path: str
    doc_type: str | None = None
    status: str
    confidence: float | None = None
    created_at: datetime | None = None


class MatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    po_id: int | None = None
    match_type: str
    qty_diff: Decimal | None = None
    price_diff: Decimal | None = None
    amount_diff: Decimal | None = None
    verdict: str | None = None


class BillOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    vendor_id: int | None = None
    status: str
    matches: list[MatchOut] = []


class DocumentDetailOut(DocumentOut):
    # Why the classifier chose doc_type (None for documents processed before this existed).
    classification_reason: str | None = None
    extraction: ExtractionOut | None = None
    bill: BillOut | None = None
    # confidence breakdown gets attached here by the judgment layer in
    # Week 2 (confidence, Day 13-14).


class CorrectionIn(BaseModel):
    """One field correction from the review queue.

    Stored as a review_actions row (field, old_value, new_value) — the
    extraction itself is never edited in place.
    """

    field: str
    old_value: str | None = None
    new_value: str



class LineItemIn(BaseModel):
    """Manual line item added by a reviewer when extraction found none."""

    description: str
    qty: float | None = None
    unit_price: float | None = None
    amount: float | None = None
    gl_account_id: int | None = None

    @field_validator("description")
    @classmethod
    def description_not_empty(cls, v: str) -> str:
        if not (v or "").strip():
            raise ValueError("description is required")
        return v.strip()


class LineItemGLIn(BaseModel):
    """Set or change the GL account on one line item by hand."""

    gl_account_id: int


class BenchmarkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_date: datetime | None = None
    benchmark_size: int
    field_accuracy_json: dict | None = None
    auto_post_rate: float | None = None
    notes: str | None = None
