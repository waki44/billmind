"""Purchase-order matching and duplicate detection for BillMind invoices.

Match order (find_po_for_invoice)
---------------------------------
1. Vendor: the extraction's vendor_text is normalised with ``normalise_name`` and
   scored against every Vendor.normalised_name with rapidfuzz ``token_set_ratio``.
   The best score >= VENDOR_MATCH_THRESHOLD (85) wins; otherwise no vendor.
2. PO by reference ("exact"): ``raw_json['po_reference']`` is compared
   case-insensitively with PurchaseOrder.po_number. Cancelled POs are ignored
   and the matched vendor's POs are preferred, but another vendor's PO is still
   returned when it is the only one with that number.
3. PO by total ("fuzzy"): used when there is no reference or it resolved to
   nothing. Among the matched vendor's non-cancelled POs, take the one whose
   total is closest to the invoice total, if within max(1.00, 1% of the invoice
   total). Ties go to the lowest id. Requires a matched vendor and a total.
4. Otherwise: po_id None, match_type 'none', verdict 'no_po'.

Diffs and verdict
-----------------
amount_diff = invoice total - PO total. qty_diff = invoice line qty sum - PO line
qty sum (a missing qty counts as 0; None only if neither side has any qty).
price_diff = sum of (invoice unit_price - PO unit_price) over line pairs matched
by description (token_set_ratio >= 70, one-to-one, best scores first). It is
informational and does not feed the verdict.

Verdict tolerance is max(1.00, 0.5% of PO total). The absolute floor absorbs
rounding on small POs and the percentage absorbs it on large ones. Quantity gets
no tolerance, because a quantity difference is never rounding noise:
* 'matched'   |amount_diff| <= tolerance and qty_diff is None or 0
* 'short_pay' amount_diff < -tolerance (invoice below the PO total)
* 'mismatch'  anything else, including a missing amount_diff
An invoice with no parsed line items against a PO that has quantities gets a
non-zero qty_diff and therefore 'mismatch'. That is deliberate: it goes to a
human instead of auto-approving.

Duplicates (is_duplicate)
-------------------------
Another Extraction (different id) with an equal Decimal total, an invoice number
equal ignoring case or scoring >= 90, and a vendor scoring >= 85. Both invoice
numbers must be non-empty. A missing total or vendor_text on the extraction
returns False, since there is nothing to compare. Fuzzy invoice numbers catch OCR
variants ("INV-1042" vs "INV 1042") and can only fire when vendor and total also
agree. Extractions of the same document are not excluded; if re-extraction
creates several rows per document, add a document filter.

Fuzzy scores use rapidfuzz ``utils.default_process`` and return 0 for an empty
side. token_set_ratio scores 100 when one string's tokens are a subset of the
other's, so "acme" matches "acme supplies ltd".

Neither public function raises or writes to the database: errors are logged and
the safe default is returned (the no-match dict, or False).
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any, Sequence

from rapidfuzz import fuzz, utils
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Extraction, PurchaseOrder, Vendor
from app.textutil import normalise_name

__all__ = ["find_po_for_invoice", "is_duplicate"]

logger = logging.getLogger(__name__)

VENDOR_MATCH_THRESHOLD = 85
LINE_MATCH_THRESHOLD = 70
DUPLICATE_INVOICE_THRESHOLD = 90

AMOUNT_TOLERANCE_ABS = Decimal("1.00")
AMOUNT_TOLERANCE_PCT = Decimal("0.005")
FUZZY_TOTAL_TOLERANCE_ABS = Decimal("1.00")
FUZZY_TOTAL_TOLERANCE_PCT = Decimal("0.01")

CANCELLED_STATUS = "cancelled"


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def find_po_for_invoice(extraction, db) -> dict:
    """Match an extraction to a PurchaseOrder and report how the two compare."""
    try:
        vendor_id = _match_vendor_id(extraction.vendor_text, db)
        po, match_type = _locate_po(extraction, vendor_id, db)
        if po is None:
            return _no_match()
        return _compare(extraction, po, match_type)
    except Exception:
        logger.exception("PO matching failed for extraction %r", getattr(extraction, "id", None))
        return _no_match()


def is_duplicate(extraction, db) -> bool:
    """True if another extraction looks like the same invoice (see module docstring)."""
    try:
        invoice_number = (extraction.invoice_number or "").strip()
        vendor_name = normalise_name(extraction.vendor_text or "")
        total = _dec(extraction.total)
        if not invoice_number or not vendor_name or total is None:
            return False

        stmt = select(Extraction).where(Extraction.id != extraction.id, Extraction.total == total)
        for other in db.scalars(stmt):
            if _dec(other.total) != total:  # SQL narrowed the rows; Decimal equality decides
                continue
            if not _same_invoice_number(invoice_number, other.invoice_number):
                continue
            other_vendor = normalise_name(other.vendor_text or "")
            if _similarity(vendor_name, other_vendor) >= VENDOR_MATCH_THRESHOLD:
                return True
        return False
    except Exception:
        logger.exception("Duplicate check failed for extraction %r", getattr(extraction, "id", None))
        return False


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

def _similarity(a: str | None, b: str | None) -> float:
    if not a or not b:
        return 0.0
    return fuzz.token_set_ratio(a, b, processor=utils.default_process)


def _dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, Decimal):
        return value
    return Decimal(str(value))  # tolerate floats so Decimal arithmetic never mixes types


def _diff(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    return None if a is None or b is None else a - b


def _no_match() -> dict[str, Any]:
    return {
        "po_id": None,
        "match_type": "none",
        "qty_diff": None,
        "price_diff": None,
        "amount_diff": None,
        "verdict": "no_po",
    }


def _is_cancelled(po: PurchaseOrder) -> bool:
    status = getattr(po.status, "value", po.status)  # plain string or Enum
    return str(status or "").strip().lower() == CANCELLED_STATUS


def _po_reference(extraction) -> str | None:
    raw = extraction.raw_json
    value = raw.get("po_reference") if isinstance(raw, dict) else None
    text = str(value).strip() if value is not None else ""
    return text or None


# --------------------------------------------------------------------------- #
# Vendor and PO lookup
# --------------------------------------------------------------------------- #

def _match_vendor_id(vendor_text: str | None, db: Session) -> int | None:
    name = normalise_name(vendor_text or "")
    if not name:
        return None
    rows = db.execute(select(Vendor.id, Vendor.normalised_name))
    scored = [(_similarity(name, normalised), vendor_id) for vendor_id, normalised in rows]
    eligible = [(score, vendor_id) for score, vendor_id in scored if score >= VENDOR_MATCH_THRESHOLD]
    if not eligible:
        return None
    return max(eligible, key=lambda item: (item[0], -item[1]))[1]  # best score, then lowest id


def _prefer_vendor(candidates: list[PurchaseOrder], vendor_id: int | None) -> PurchaseOrder | None:
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda po: (vendor_id is None or po.vendor_id != vendor_id, po.id),
    )


def _find_po_by_reference(reference: str, vendor_id: int | None, db: Session) -> PurchaseOrder | None:
    stmt = select(PurchaseOrder).where(func.lower(PurchaseOrder.po_number) == reference.lower())
    candidates = [po for po in db.scalars(stmt) if not _is_cancelled(po)]
    return _prefer_vendor(candidates, vendor_id)


def _find_po_by_total(
    total: Decimal | None, vendor_id: int | None, db: Session
) -> PurchaseOrder | None:
    if total is None or vendor_id is None:
        return None
    tolerance = max(FUZZY_TOTAL_TOLERANCE_ABS, abs(total) * FUZZY_TOTAL_TOLERANCE_PCT)
    close: list[tuple[Decimal, PurchaseOrder]] = []
    for po in db.scalars(select(PurchaseOrder).where(PurchaseOrder.vendor_id == vendor_id)):
        po_total = _dec(po.total)
        if po_total is None or _is_cancelled(po):
            continue
        distance = abs(po_total - total)
        if distance <= tolerance:
            close.append((distance, po))
    if not close:
        return None
    return min(close, key=lambda item: (item[0], item[1].id))[1]


def _locate_po(
    extraction, vendor_id: int | None, db: Session
) -> tuple[PurchaseOrder | None, str]:
    reference = _po_reference(extraction)
    if reference:
        po = _find_po_by_reference(reference, vendor_id, db)
        if po is not None:
            return po, "exact"
    po = _find_po_by_total(_dec(extraction.total), vendor_id, db)
    return (po, "fuzzy") if po is not None else (None, "none")


# --------------------------------------------------------------------------- #
# Comparison
# --------------------------------------------------------------------------- #

def _qty_total(lines: Sequence[Any]) -> Decimal | None:
    quantities = [q for q in (_dec(line.qty) for line in lines) if q is not None]
    return sum(quantities, Decimal(0)) if quantities else None


def _qty_diff(bill_lines: Sequence[Any], po_lines: Sequence[Any]) -> Decimal | None:
    bill_qty, po_qty = _qty_total(bill_lines), _qty_total(po_lines)
    if bill_qty is None and po_qty is None:
        return None
    return (bill_qty or Decimal(0)) - (po_qty or Decimal(0))


def _price_diff(bill_lines: Sequence[Any], po_lines: Sequence[Any]) -> Decimal | None:
    pairs = [
        (_similarity(bill.description, po.description), i, j)
        for i, bill in enumerate(bill_lines)
        for j, po in enumerate(po_lines)
    ]
    # Best description scores claim PO lines first so each line is used once.
    pairs = sorted((p for p in pairs if p[0] >= LINE_MATCH_THRESHOLD), key=lambda p: (-p[0], p[1], p[2]))

    used_bill: set[int] = set()
    used_po: set[int] = set()
    diffs: list[Decimal] = []
    for _, i, j in pairs:
        if i in used_bill or j in used_po:
            continue
        used_bill.add(i)
        used_po.add(j)
        difference = _diff(_dec(bill_lines[i].unit_price), _dec(po_lines[j].unit_price))
        if difference is not None:  # a matched pair with a missing price is skipped
            diffs.append(difference)
    return sum(diffs, Decimal(0)) if diffs else None


def _verdict(amount_diff: Decimal | None, qty_diff: Decimal | None, po_total: Decimal | None) -> str:
    if amount_diff is None or po_total is None:
        return "mismatch"
    tolerance = max(AMOUNT_TOLERANCE_ABS, po_total * AMOUNT_TOLERANCE_PCT)
    if abs(amount_diff) <= tolerance and (qty_diff is None or qty_diff == 0):
        return "matched"
    if amount_diff < -tolerance:
        return "short_pay"
    return "mismatch"


def _compare(extraction, po: PurchaseOrder, match_type: str) -> dict[str, Any]:
    bill_lines = list(extraction.line_items or [])
    po_lines = list(po.line_items or [])
    po_total = _dec(po.total)
    amount_diff = _diff(_dec(extraction.total), po_total)
    qty_diff = _qty_diff(bill_lines, po_lines)
    return {
        "po_id": po.id,
        "match_type": match_type,
        "qty_diff": qty_diff,
        "price_diff": _price_diff(bill_lines, po_lines),
        "amount_diff": amount_diff,
        "verdict": _verdict(amount_diff, qty_diff, po_total),
    }


# --------------------------------------------------------------------------- #
# Duplicate helper
# --------------------------------------------------------------------------- #

def _same_invoice_number(number: str, other: str | None) -> bool:
    other = (other or "").strip()
    if not other:
        return False
    return number.casefold() == other.casefold() or _similarity(number, other) >= DUPLICATE_INVOICE_THRESHOLD