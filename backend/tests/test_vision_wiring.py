"""Vision-stage wiring tests (Week 2, Day 8-9): the chain calls the vision
module only when stages 1-2 are incomplete and a key is configured, merges
its fields, and stays silent otherwise. The vision module itself is faked —
its real implementation is tested against the same contract when it lands.
"""
import os
import sys
import types
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_billmind.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz  # noqa: E402

from app.config import settings  # noqa: E402
from app.pipeline.extract import extract_fields  # noqa: E402

VISION_COMPLETE = {
    "stage_used": "vision",
    "raw_text": "",
    "vendor_text": "Scan Co",
    "invoice_number": "SC-9",
    "invoice_date": "2026-11-01",
    "due_date": None,
    "subtotal": 500.0,
    "tax": 90.0,
    "total": 590.0,
    "currency": "PKR",
    "po_reference": None,
    "line_items": [],
    "totals_check": True,
}


def _blank_pdf(tmp_path: Path) -> Path:
    doc = fitz.open()
    doc.new_page()
    path = tmp_path / "scan.pdf"
    doc.save(path)
    doc.close()
    return path


def _fake_vision(monkeypatch, result):
    module = types.ModuleType("app.pipeline.vision")
    module.vision_extract = lambda file_path, api_key, model: result
    monkeypatch.setitem(sys.modules, "app.pipeline.vision", module)


def test_vision_fills_incomplete_result(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "test-key")
    _fake_vision(monkeypatch, dict(VISION_COMPLETE))
    r = extract_fields(str(_blank_pdf(tmp_path)))
    assert r["stage_used"] == "vision"
    assert r["total"] == 590.0
    assert r["invoice_number"] == "SC-9"
    assert r["totals_check"] is True


def test_vision_off_without_key(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    _fake_vision(monkeypatch, dict(VISION_COMPLETE))
    r = extract_fields(str(_blank_pdf(tmp_path)))
    assert r["total"] is None
    assert r["stage_used"] != "vision"


def test_vision_failure_keeps_stage_result(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "test-key")
    _fake_vision(monkeypatch, None)
    r = extract_fields(str(_blank_pdf(tmp_path)))
    assert r["total"] is None


def test_vision_not_called_when_stage1_complete(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "test-key")

    def _boom(file_path, api_key, model):
        raise AssertionError("vision must not run on a complete result")

    module = types.ModuleType("app.pipeline.vision")
    module.vision_extract = _boom
    monkeypatch.setitem(sys.modules, "app.pipeline.vision", module)

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text(
        (72, 72),
        "ACME\nInvoice No: INV-1\nSubtotal 100.00\nTax 18.00\nGrand Total 118.00",
        fontsize=11,
    )
    path = tmp_path / "invoice.pdf"
    doc.save(path)
    doc.close()
    r = extract_fields(str(path))
    assert r["stage_used"] == "text"
    assert r["total"] == 118.0
