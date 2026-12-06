"""Classifier tests: the existing keyword rules, the classification reason, and
the receipt rule (a vendor receipt with line items + a total is a payable
invoice; a payment confirmation is still a remittance).

Pure functions — no database, no HTTP.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from app.pipeline.classify import (  # noqa: E402
    Classification,
    classify_document,
    classify_with_reason,
)

# A till receipt: quantity rows, subtotal/tax/total, then the tender lines.
POS_RECEIPT = """ACME Mart
Receipt #4821
Date: 2026-12-01
Milk 1L        2 x 150.00     300.00
Bread          1 x  80.00      80.00
Eggs (12)      3 x 120.00     360.00
Subtotal                       740.00
Tax 17%                        125.80
Total                          865.80
Cash                         1,000.00
Change                         134.20
Thank you for shopping with us. Payment received.
"""

# Money already moved: a total and an amount, but nothing was itemised.
PAYMENT_CONFIRMATION = """Payment Confirmation
Payment received from ACME Supplies Ltd
Reference: PAY-20261201-77
Payment date: 2026-12-01
Amount paid: 5,000.00
Total paid: 5,000.00
Paid against invoice INV-1042
Thank you for your payment.
"""

# A remittance advice that lists the invoices it settles with an amount each.
REMITTANCE_LISTING = """Payment Advice
Invoice INV-1042      2,000.00
Invoice INV-1043      3,000.00
Total paid            5,000.00
"""


# --------------------------------------------------------------------------- #
# Existing keyword behaviour — must not move
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "filename,text,expected",
    [
        ("invoice_1042.pdf", None, "invoice"),
        ("INV-77.pdf", None, "invoice"),
        ("PO_1234.pdf", None, "purchase_order"),
        ("po-77.pdf", None, "purchase_order"),
        ("purchase_order_9.pdf", None, "purchase_order"),
        ("remittance_advice.pdf", None, "remittance"),
        ("token-tax.pdf", None, "remittance"),
        ("portfolio.pdf", None, "other"),  # 'po' only as a whole token
        ("report.pdf", "hello", "other"),
        ("scan_001.pdf", "Invoice No: INV-1 Total: 100.00 payment terms net 30", "invoice"),
        ("scan_001.pdf", "Purchase Order PO-77 please deliver", "purchase_order"),
        ("invoice_PO_4471.pdf", None, "other"),  # a tie is never guessed
        ("dir/sub/Invoice 5.pdf", None, "invoice"),
    ],
)
def test_existing_keyword_rules_unchanged(filename, text, expected):
    assert classify_document(filename, text) == expected


def test_classify_document_still_returns_a_plain_string():
    verdict = classify_document("invoice_1042.pdf", None)
    assert verdict == "invoice"
    assert isinstance(verdict, str) and not isinstance(verdict, tuple)


@pytest.mark.parametrize(
    "filename,text",
    [
        ("invoice_1042.pdf", None),
        ("receipt_4821.pdf", POS_RECEIPT),
        ("scan_001.pdf", PAYMENT_CONFIRMATION),
        ("PO_1234.pdf", POS_RECEIPT),
        ("report.pdf", "hello"),
    ],
)
def test_classify_document_is_the_type_of_classify_with_reason(filename, text):
    assert classify_document(filename, text) == classify_with_reason(filename, text).doc_type


# --------------------------------------------------------------------------- #
# Classification reason — present for every category
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "filename,text,doc_type,fragments",
    [
        ("invoice_1042.pdf", "Total: 100.00", "invoice", ["'invoice' keyword", "filename", "total found"]),
        ("scan_7.pdf", "Invoice No: INV-9", "invoice", ["keyword", "text"]),
        ("PO_1234.pdf", None, "purchase_order", ["'po' keyword", "filename"]),
        ("scan_001.pdf", PAYMENT_CONFIRMATION, "remittance", ["'payment' wording", "no line items"]),
        ("report.pdf", "hello", "other", ["no category keywords matched"]),
        ("invoice_PO_4471.pdf", None, "other", ["ambiguous", "needs human review"]),
    ],
)
def test_every_category_carries_a_reason(filename, text, doc_type, fragments):
    result = classify_with_reason(filename, text)
    assert isinstance(result, Classification)
    assert result.doc_type == doc_type
    assert result.reason.startswith(doc_type)  # reads "<type> — <why>"
    assert len(result.reason) < 200  # short enough for a review-queue row
    for fragment in fragments:
        assert fragment in result.reason


# --------------------------------------------------------------------------- #
# Receipt rule: items + total => payable invoice; payment confirmation stays
# --------------------------------------------------------------------------- #

def test_pos_receipt_with_items_and_total_is_an_invoice():
    result = classify_with_reason("receipt_4821.pdf", POS_RECEIPT)
    assert result.doc_type == "invoice"
    assert "'receipt' wording" in result.reason
    assert "itemised lines + total" in result.reason


def test_pos_receipt_is_an_invoice_from_its_text_alone():
    # Neutral filename: the 'receipt' / 'payment' words only appear in the body.
    result = classify_with_reason("scan_001.pdf", POS_RECEIPT)
    assert result.doc_type == "invoice"
    assert "wording in text" in result.reason


def test_priced_rows_without_quantities_count_when_there_are_two():
    text = "Coffee      4.50\nMuffin      3.25\nTotal       7.75\n"
    assert classify_document("receipt.pdf", text) == "invoice"


def test_payment_confirmation_stays_a_remittance():
    result = classify_with_reason("scan_001.pdf", PAYMENT_CONFIRMATION)
    assert result.doc_type == "remittance"
    assert "total but no line items" in result.reason


def test_remittance_listing_the_invoices_it_settles_stays_a_remittance():
    # "Invoice INV-1042 2,000.00" restates what was paid; it is not a charge.
    result = classify_with_reason("payment_advice.pdf", REMITTANCE_LISTING)
    assert result.doc_type == "remittance"
    assert "no line items" in result.reason


def test_tender_lines_do_not_count_as_items():
    text = "Cash        1,000.00\nChange        134.20\nTotal paid  865.80\n"
    assert classify_document("receipt.pdf", text) == "remittance"


def test_a_single_unquantified_line_is_not_enough():
    result = classify_with_reason("receipt.pdf", "Monitor   45,000.00\nTotal   45,000.00\n")
    assert result.doc_type == "remittance"  # conservative: review, not a silent payable
    assert "too few line items" in result.reason


def test_line_items_without_a_total_stay_a_remittance():
    result = classify_with_reason("receipt.pdf", "Milk 1L   2 x 150.00   300.00\n")
    assert result.doc_type == "remittance"
    assert "line items but no total" in result.reason


def test_phone_numbers_and_addresses_are_not_line_items():
    text = "Tel 042 111 222 333\nHouse 12 Street 5 Block 400\nTotal 100.00\n"
    assert classify_document("receipt.pdf", text) == "remittance"


def test_a_receipt_with_no_text_to_inspect_stays_a_remittance():
    result = classify_with_reason("payment_receipt.pdf", None)
    assert result.doc_type == "remittance"
    assert "no text to check" in result.reason


def test_explicit_remittance_wording_is_never_overridden():
    result = classify_with_reason("remittance_advice.pdf", POS_RECEIPT)
    assert result.doc_type == "remittance"
    assert "explicit remittance wording kept" in result.reason


def test_purchase_orders_with_items_and_total_stay_purchase_orders():
    assert classify_document("PO_1234.pdf", POS_RECEIPT) == "purchase_order"


def test_subtotal_alone_is_not_a_total():
    text = "Milk 1L   2 x 150.00   300.00\nSubtotal   300.00\n"
    assert classify_with_reason("receipt.pdf", text).doc_type == "remittance"
