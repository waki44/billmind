"""GL account prediction for BillMind invoice line items.

Approach
--------
The only training signal is human-approved posting history. A new line item's
description is scored against every history description with rapidfuzz
``token_set_ratio`` (lower-cased, punctuation stripped). The best neighbours
(at most 5, score >= 60) vote for their GL account. Same-vendor neighbours
weigh 2.0 and all others 1.0. Confidence is the winner's share of the total
vote weight.

Effective account (why history is not just predicted_gl_account_id)
-------------------------------------------------------------------
Extractions are immutable: ExtractionLineItem.predicted_gl_account_id is the
machine's prediction and is never overwritten. Human corrections live in
ReviewAction, recorded as field "line_item_gl:{line_item_id}" with
user_action 'correct' and the new account id in new_value. History is every
line item of a Document whose Bill is 'posted', with its effective account
resolved as:

    effective_gl = new_value of the LATEST matching ReviewAction for that
                   document and line item, if one exists;
                   otherwise predicted_gl_account_id.

"Latest" means highest created_at, ties broken by ReviewAction.id when the
model has one. Line items whose effective_gl is None are not history. If the
latest correction's new_value is not a valid integer (the reviewer cleared the
code), the effective account is None and the machine's rejected prediction is
NOT used as a fallback. This module only reads: no Extraction, ExtractionLineItem
or ReviewAction row is ever modified.

Decision order
--------------
1. At least 2 neighbours and confidence >= 0.6: predict the winning account.
2. Otherwise, if the vendor has default_gl_account_id: predict it at 0.7.
3. Otherwise: gl_account_id=None, confidence 0.0, "needs human coding".

If the winning or default account id no longer exists in gl_accounts, that
step is skipped and the next one runs, so a dangling id is never predicted.

Cold start
----------
With no posted bills there are no neighbours, so step 1 never fires. Vendors
with a default account get it; everything else gets "no posting history yet -
needs human coding". As bills are posted (and corrected), the vote takes over.

Assumptions
-----------
* A bill with vendor_id=None is never "same vendor", even for a lookup with
  vendor_id=None.
* "Past posted bills" in the reason counts distinct bills (documents), not
  line items, so several lines on one bill count once.
* The whole history is loaded and scored per call, which is fine for
  thousands of rows; pre-filter or cache if it grows much larger.
* token_set_ratio scores 100 when one description's tokens are a subset of the
  other's ("paper" vs "A4 copy paper"), so very short descriptions match
  generously.

``predict_gl_account`` never raises; failures are logged and return
'prediction failed'. ``db`` is a SQLAlchemy ``Session``.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from rapidfuzz import fuzz, utils
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Bill, Extraction, ExtractionLineItem, GLAccount, ReviewAction, Vendor

__all__ = ["predict_gl_account"]

logger = logging.getLogger(__name__)

POSTED_STATUS = "posted"
CORRECT_ACTION = "correct"
GL_FIELD_PREFIX = "line_item_gl:"

MIN_SIMILARITY = 60.0
MAX_NEIGHBOURS = 5
MIN_NEIGHBOURS = 2
MIN_CONFIDENCE = 0.6
SAME_VENDOR_WEIGHT = 2.0
OTHER_VENDOR_WEIGHT = 1.0
VENDOR_DEFAULT_CONFIDENCE = 0.7

# (document_id, line_item_id) -> account id of the latest correction (None = cleared/invalid)
Corrections = dict[tuple[int, int], int | None]


@dataclass(frozen=True)
class HistoryLine:
    document_id: int
    description: str
    gl_account_id: int  # effective account: latest human correction, else prediction
    vendor_id: int | None  # vendor of the posted bill


@dataclass(frozen=True)
class Neighbour:
    gl_account_id: int
    document_id: int
    score: float
    same_vendor: bool

    @property
    def weight(self) -> float:
        return SAME_VENDOR_WEIGHT if self.same_vendor else OTHER_VENDOR_WEIGHT


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def predict_gl_account(line_item_description: str, vendor_id: int | None, db) -> dict:
    """Suggest a GL account for a line item; returns gl_account_id, confidence, reason."""
    try:
        history = _load_history(db)
        neighbours = _find_neighbours(line_item_description, vendor_id, history)

        prediction = (
            _predict_from_neighbours(neighbours, db)
            or _predict_from_vendor_default(vendor_id, db)
        )
        if prediction is not None:
            return prediction
        return _result(None, 0.0, "no posting history yet - needs human coding")
    except Exception:
        logger.exception(
            "GL prediction failed (vendor_id=%r, description=%r)",
            vendor_id,
            line_item_description,
        )
        return _result(None, 0.0, "prediction failed")


# --------------------------------------------------------------------------- #
# History with effective account resolution
# --------------------------------------------------------------------------- #

def _parse_int(value: str | None) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _review_order() -> list[Any]:
    columns: list[Any] = [ReviewAction.created_at]
    review_id = getattr(ReviewAction, "id", None)
    if review_id is not None:  # deterministic tie-break for identical timestamps
        columns.append(review_id)
    return columns


def _load_corrections(db: Session) -> Corrections:
    """Latest GL correction per (document, line item), for posted bills only."""
    stmt = (
        select(ReviewAction.document_id, ReviewAction.field, ReviewAction.new_value)
        .join(Bill, Bill.document_id == ReviewAction.document_id)
        .where(
            Bill.status == POSTED_STATUS,
            ReviewAction.user_action == CORRECT_ACTION,
            ReviewAction.field.startswith(GL_FIELD_PREFIX, autoescape=True),
        )
        .order_by(*_review_order())
    )
    latest: Corrections = {}
    for row in db.execute(stmt):
        line_item_id = _parse_int(row.field[len(GL_FIELD_PREFIX):])
        if line_item_id is None:
            continue
        # Rows arrive oldest to newest, so later corrections overwrite earlier ones.
        latest[(row.document_id, line_item_id)] = _parse_int(row.new_value)
    return latest


def _load_history(db: Session) -> list[HistoryLine]:
    corrections = _load_corrections(db)
    stmt = (
        select(
            ExtractionLineItem.id,
            ExtractionLineItem.description,
            ExtractionLineItem.predicted_gl_account_id,
            Extraction.document_id,
            Bill.vendor_id,
        )
        .join(Extraction, Extraction.id == ExtractionLineItem.extraction_id)
        .join(Bill, Bill.document_id == Extraction.document_id)
        .where(Bill.status == POSTED_STATUS)
    )
    history: list[HistoryLine] = []
    for row in db.execute(stmt):
        key = (row.document_id, row.id)
        # A correction that cleared the code means "no approved account": it
        # does not fall back to the machine prediction the human rejected.
        gl_id = corrections[key] if key in corrections else row.predicted_gl_account_id
        if gl_id is None or not row.description:
            continue
        history.append(HistoryLine(row.document_id, row.description, gl_id, row.vendor_id))
    return history


# --------------------------------------------------------------------------- #
# Similarity vote
# --------------------------------------------------------------------------- #

def _similarity(a: str, b: str) -> float:
    return fuzz.token_set_ratio(a, b, processor=utils.default_process)


def _find_neighbours(
    description: str, vendor_id: int | None, history: list[HistoryLine]
) -> list[Neighbour]:
    if not (description or "").strip():
        return []
    scored = [
        Neighbour(
            gl_account_id=line.gl_account_id,
            document_id=line.document_id,
            score=_similarity(description, line.description),
            # Guard the None case: a bill with no vendor must not "match" a
            # lookup that also has no vendor.
            same_vendor=vendor_id is not None and line.vendor_id == vendor_id,
        )
        for line in history
    ]
    close = [n for n in scored if n.score >= MIN_SIMILARITY]
    # Same-vendor neighbours win score ties so they are not cut by the top-5 limit.
    close.sort(key=lambda n: (n.score, n.same_vendor), reverse=True)
    return close[:MAX_NEIGHBOURS]


def _predict_from_neighbours(neighbours: list[Neighbour], db: Session) -> dict[str, Any] | None:
    if len(neighbours) < MIN_NEIGHBOURS:
        return None

    weights: dict[int, float] = defaultdict(float)
    for n in neighbours:
        weights[n.gl_account_id] += n.weight

    # Highest weight wins; ties go to the lower account id so results are stable.
    winner_id, winner_weight = max(weights.items(), key=lambda kv: (kv[1], -kv[0]))
    confidence = winner_weight / sum(weights.values())
    if confidence < MIN_CONFIDENCE:
        return None

    account = db.get(GLAccount, winner_id)
    if account is None:  # account deleted since it was used; don't predict a dangling id
        logger.warning("History points at missing GL account id %s", winner_id)
        return None

    bills = len({n.document_id for n in neighbours if n.gl_account_id == winner_id})
    noun = "bill" if bills == 1 else "bills"
    reason = (
        f"coded to {account.code} {account.name} because {bills} past posted {noun} "
        "with similar descriptions went there"
    )
    return _result(account.id, confidence, reason)


# --------------------------------------------------------------------------- #
# Vendor default
# --------------------------------------------------------------------------- #

def _predict_from_vendor_default(vendor_id: int | None, db: Session) -> dict[str, Any] | None:
    if vendor_id is None:
        return None
    vendor = db.get(Vendor, vendor_id)
    if vendor is None or vendor.default_gl_account_id is None:
        return None
    account = db.get(GLAccount, vendor.default_gl_account_id)
    if account is None:
        logger.warning(
            "Vendor %s default GL account %s does not exist", vendor_id, vendor.default_gl_account_id
        )
        return None
    return _result(
        account.id,
        VENDOR_DEFAULT_CONFIDENCE,
        f"vendor's default account ({account.code} {account.name})",
    )


def _result(gl_account_id: int | None, confidence: float, reason: str) -> dict[str, Any]:
    return {"gl_account_id": gl_account_id, "confidence": confidence, "reason": reason}