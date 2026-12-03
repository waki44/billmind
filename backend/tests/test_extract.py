"""Extraction chain tests (Day 5): synthesized invoice PDF end to end,
graceful failure on bad files, and the OCR stage when tesseract exists
(it does inside Docker; the VM test env may not have the binary)."""
import os
import shutil
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_billmind.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.pipeline.extract import extract_fields  # noqa: E402

INVOICE_TEXT = """ACME Supplies
INVOICE
Invoice No: INV-1042
Invoice Date: 15/11/2026
Due Date: 15/12/2026
PO No: PO-5521
Currency: PKR
Description Qty Unit Price Amount
Office chairs 2 500.00 1,000.00
Subtotal 1,000.00
Tax (18%) 180.00
Grand Total 1,180.00
"""


def _make_invoice_pdf(path: Path) -> Path:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), INVOICE_TEXT, fontsize=11)
    doc.save(path)
    doc.close()
    return path


def test_stage1_extracts_all_fields(tmp_path):
    pdf = _make_invoice_pdf(tmp_path / "invoice_1042.pdf")
    r = extract_fields(str(pdf))
    assert r["stage_used"] == "text"
    assert r["vendor_text"] == "ACME Supplies"
    assert r["invoice_number"] == "INV-1042"
    assert r["invoice_date"] == "2026-11-15"
    assert r["due_date"] == "2026-12-15"
    assert r["subtotal"] == 1000.0
    assert r["tax"] == 180.0
    assert r["total"] == 1180.0
    assert r["currency"] == "PKR"
    assert r["po_reference"] == "PO-5521"
    assert r["totals_check"] is True
    assert r["line_items"] and r["line_items"][0]["amount"] == 1000.0


def test_bad_files_never_raise(tmp_path):
    assert extract_fields(str(tmp_path / "missing.pdf"))["total"] is None
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"not a pdf at all")
    assert extract_fields(str(junk))["total"] is None


def test_process_endpoint_with_real_extractor(tmp_path):
    init_db()
    pdf = _make_invoice_pdf(tmp_path / "invoice_1042.pdf")
    with TestClient(app) as client:
        up = client.post(
            "/documents/upload",
            files={"file": ("invoice_1042.pdf", pdf.read_bytes(), "application/pdf")},
        )
        assert up.status_code == 201
        r = client.post(f"/documents/{up.json()['id']}/process")
    assert r.status_code == 200
    body = r.json()
    assert body["doc_type"] == "invoice"
    assert body["extraction"]["invoice_number"] == "INV-1042"
    assert body["extraction"]["total"] == "1180.00"


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract binary not installed")
def test_ocr_stage_on_image(tmp_path, monkeypatch):
    from PIL import Image, ImageDraw

    from app.pipeline import extract as extract_module

    # This test is about the OCR stage. Where a Gemini key is configured
    # (the builder's PC), the vision stage would run and supply the total,
    # flipping stage_used to "vision" — disable it here so the OCR path
    # is exercised deterministically in every environment.
    monkeypatch.setattr(extract_module, "_run_vision", lambda path: None)

    # Render big and clean: PIL's tiny default bitmap font is not
    # reliably readable by tesseract (the total gets lost), which made
    # this test depend on the vision stage rescuing it.
    from PIL import ImageFont

    img = Image.new("RGB", (1700, 800), "white")
    ImageDraw.Draw(img).multiline_text(
        (50, 50), INVOICE_TEXT, fill="black", spacing=14,
        font=ImageFont.load_default(size=34),
    )
    png = tmp_path / "scan.png"
    img.save(png)
    r = extract_fields(str(png))
    assert r["stage_used"] == "ocr"
    assert r["total"] == 1180.0
