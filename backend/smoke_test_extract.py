"""Smoke test for app.pipeline.extract. Run from backend/:  python smoke_test_extract.py"""
import json
import os
import tempfile

import fitz

from app.pipeline.extract import extract_fields

# (x, y, text, fontsize); items sharing a y form one table row.
CONTENT = [
    (72, 72, "ACME Supplies", 16), (400, 72, "INVOICE", 16),
    (72, 110, "Invoice No: INV-1042", 11),
    (72, 126, "Invoice Date: 15/11/2026", 11),
    (72, 142, "Due Date: 15 Dec 2026", 11),
    (72, 158, "PO No: PO-5521", 11),
    (72, 174, "Currency: PKR", 11),
    (72, 210, "Description", 11), (300, 210, "Qty", 11),
    (360, 210, "Unit Price", 11), (460, 210, "Amount", 11),
    (72, 228, "Office chairs", 11), (300, 228, "2", 11),
    (360, 228, "500.00", 11), (460, 228, "1,000.00", 11),
    (360, 270, "Subtotal", 11), (460, 270, "1,000.00", 11),
    (360, 286, "Tax (18%)", 11), (460, 286, "180.00", 11),
    (360, 302, "Grand Total", 11), (460, 302, "1,180.00", 11),
]


def build_sample_invoice(path: str) -> None:
    doc = fitz.open()
    page = doc.new_page()
    for x, y, text, size in CONTENT:
        page.insert_text((x, y), text, fontsize=size)
    doc.save(path)
    doc.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        pdf_path = os.path.join(tmp, "sample_invoice.pdf")
        build_sample_invoice(pdf_path)
        result = extract_fields(pdf_path)

    print(json.dumps(result, indent=2))

    assert result["stage_used"] == "text"
    assert result["vendor_text"] == "ACME Supplies"
    assert result["invoice_number"] == "INV-1042"
    assert (result["subtotal"], result["tax"], result["total"]) == (1000.0, 180.0, 1180.0)
    assert result["currency"] == "PKR"
    assert result["totals_check"] is True
    print("OK")