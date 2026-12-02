"""Confidence scoring for BillMind accounts-payable automation.

totals_reconcile is a HARD GATE. Callers must check it before consulting
composite_confidence; a document whose totals do not reconcile can never
auto-post, regardless of the numerical score.

composite_confidence produces a continuous score in [0.0, 1.0] from a
dictionary of extraction and matching signals. Weights are exposed as
module-level named constants so the calibration story can be defended and
later tuned against the benchmark set (precision/recall at various
auto-post thresholds). The current weights reflect an initial heuristic
prioritising extraction stage quality, PO-match verdict, and field
completeness, with explicit caps for known risk factors (duplicate,
totals mismatch, unknown vendor).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

# ---------------------------------------------------------------------------
# Scoring weights and lookup tables (calibrate against benchmark set)
# ---------------------------------------------------------------------------

# Relative importance of extraction stage quality.
STAGE_WEIGHT = 0.35

# Relative importance of PO / match verdict.
VERDICT_WEIGHT = 0.25

# Relative importance of presence of the four key header fields.
FIELDS_WEIGHT = 0.15

# Relative importance of the weakest line-item GL confidence.
GL_WEIGHT = 0.15

# Relative importance of whether line items sum to the reported subtotal.
ITEMS_WEIGHT = 0.10

# Stage quality multipliers.
STAGE_FACTORS: dict[str, float] = {
    "text": 1.0,    # native text extraction – highest trust
    "ocr": 0.85,    # OCR of a scanned page
    "vision": 0.8,  # pure vision / multimodal extraction
}
DEFAULT_STAGE_FACTOR = 0.7

# Match-verdict scores.
VERDICT_SCORES: dict[str | None, float] = {
    "matched": 1.0,
    "short_pay": 0.5,
    "no_po": 0.4,
    "mismatch": 0.2,
    None: 0.4,
}

# Hard caps applied after the weighted base score.
DUPLICATE_CAP = 0.3
TOTALS_MISMATCH_CAP = 0.4
VENDOR_UNKNOWN_CAP = 0.6

# Tolerance for monetary equality (one cent).
_CENT = Decimal("0.01")


def totals_reconcile(
    subtotal: Decimal | None,
    tax: Decimal | None,
    total: Decimal | None,
) -> bool:
    """Return True only when all three amounts are present and
    subtotal + tax equals total within one cent.

    This is a HARD GATE: callers must refuse auto-post when the result
    is False, irrespective of the composite confidence score.
    """
    if subtotal is None or tax is None or total is None:
        return False
    try:
        return abs((subtotal + tax) - total) <= _CENT
    except Exception:
        return False


def _stage_factor(stage: Any) -> float:
    if not isinstance(stage, str):
        return DEFAULT_STAGE_FACTOR
    return STAGE_FACTORS.get(stage, DEFAULT_STAGE_FACTOR)


def _verdict_score(verdict: Any) -> float:
    if verdict is None or isinstance(verdict, str):
        return VERDICT_SCORES.get(verdict, VERDICT_SCORES[None])
    return VERDICT_SCORES[None]


def _fields_ratio(fields: Any) -> float:
    if not isinstance(fields, dict):
        return 0.5
    keys = ("vendor", "invoice_number", "total", "date")
    present = sum(1 for k in keys if fields.get(k) is True)
    return present / 4.0


def _gl_score(gl_min: Any) -> float:
    if gl_min is None:
        return 0.5
    try:
        return float(gl_min)
    except (TypeError, ValueError):
        return 0.5


def _items_score(flag: Any) -> float:
    if flag is True:
        return 1.0
    if flag is False:
        return 0.3
    return 0.6  # None or unexpected


def composite_confidence(signals: dict) -> float:
    """Combine extraction / matching signals into a confidence score in [0, 1].

    All keys are optional; missing or malformed values fall back to
    conservative defaults.  Any unexpected internal error yields 0.0.
    """
    try:
        if not isinstance(signals, dict):
            return 0.0

        stage_factor = _stage_factor(signals.get("stage_used"))
        verdict_score = _verdict_score(signals.get("match_verdict"))
        fields_ratio = _fields_ratio(signals.get("fields_present"))
        gl_score = _gl_score(signals.get("gl_confidence_min"))
        items_score = _items_score(signals.get("line_items_sum_to_subtotal"))

        base = (
            STAGE_WEIGHT * stage_factor
            + VERDICT_WEIGHT * verdict_score
            + FIELDS_WEIGHT * fields_ratio
            + GL_WEIGHT * gl_score
            + ITEMS_WEIGHT * items_score
        )

        score = base

        # Risk caps (applied after the weighted sum).
        if signals.get("is_duplicate") is True:
            score = min(score, DUPLICATE_CAP)
        if signals.get("totals_reconcile") is False:
            score = min(score, TOTALS_MISMATCH_CAP)
        if signals.get("vendor_recognised") is not True:
            score = min(score, VENDOR_UNKNOWN_CAP)

        # Final clamp and rounding.
        score = max(0.0, min(1.0, score))
        return round(score, 4)
    except Exception:
        return 0.0