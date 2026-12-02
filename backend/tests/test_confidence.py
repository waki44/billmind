"""Real confidence tests (confidence.py, Day 13-14): the totals hard gate,
the weighted score, and the three risk caps.
"""
import os
import sys
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_billmind.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.pipeline.confidence import composite_confidence, totals_reconcile  # noqa: E402

PERFECT = {
    "stage_used": "text",
    "totals_reconcile": True,
    "line_items_sum_to_subtotal": True,
    "vendor_recognised": True,
    "is_duplicate": False,
    "match_verdict": "matched",
    "gl_confidence_min": 0.9,
    "fields_present": {
        "vendor": True,
        "invoice_number": True,
        "total": True,
        "date": True,
    },
}


def test_totals_gate():
    assert totals_reconcile(Decimal("1000"), Decimal("180"), Decimal("1180")) is True
    assert totals_reconcile(Decimal("1000"), Decimal("180"), Decimal("1200")) is False
    assert totals_reconcile(None, Decimal("180"), Decimal("1180")) is False
    assert totals_reconcile(Decimal("1000"), None, Decimal("1180")) is False
    # One-cent rounding tolerance.
    assert totals_reconcile(Decimal("1000.00"), Decimal("180.00"), Decimal("1180.01")) is True


def test_perfect_signals_score_high():
    assert composite_confidence(PERFECT) >= 0.9


def test_duplicate_cap():
    assert composite_confidence({**PERFECT, "is_duplicate": True}) <= 0.3


def test_totals_mismatch_cap():
    assert composite_confidence({**PERFECT, "totals_reconcile": False}) <= 0.4


def test_unknown_vendor_cap():
    assert composite_confidence({**PERFECT, "vendor_recognised": False}) <= 0.6


def test_never_raises_on_garbage():
    assert composite_confidence({}) >= 0.0
    assert composite_confidence({"stage_used": 42, "gl_confidence_min": "high"}) >= 0.0
    assert composite_confidence("not a dict") == 0.0
    score = composite_confidence({"stage_used": "vision", "match_verdict": "weird"})
    assert 0.0 <= score <= 1.0
