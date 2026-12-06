"""Rules-first document classification for the BillMind intake pipeline.

Rule order
1. Filename (directories and extension ignored). It is the cheapest signal,
   always available, and usually a deliberate label from whoever uploaded or
   emailed the file.
2. Extracted text, only if the filename did not settle it. Text is noisier
   than a filename: an invoice routinely mentions "payment terms" and a
   "PO number". So hits are counted per category and the category with the
   most hits wins, instead of the first hit.
3. Otherwise 'other'.

Matching
Keywords match as whole tokens. Only letters count as word characters, so
'_', '-', digits and punctuation all separate tokens: 'PO_1234', 'po-77' and
'PO12345' match 'po'; 'portfolio', 'report' and 'invite' do not. Separators
inside a keyword are interchangeable ('purchase_order' == 'purchase order'),
and keywords of four or more letters also accept a plural 's'.

Ambiguity
A tie (e.g. 'invoice_PO_4471.pdf' with no text) is never guessed. It falls
through to 'other', which routes to human review. That is safer than silently
misfiling a payable, and it is where the LLM fallback will plug in (see the
TODO in classify_with_reason).

Receipts vs remittances
For accounts payable a vendor sales receipt that lists what was bought and a
total IS a payable bill, even though it says "receipt" or "Payment received".
A remittance advice (payment confirmation) is the opposite: money already
left, nothing to pay. The words alone cannot tell them apart, so a
'remittance' verdict that rests ONLY on 'receipt' / 'payment' wording is
upgraded to 'invoice' when the text shows both:
  * a total (a "Total" / "Amount due" label followed by an amount), and
  * itemised charges: one quantity x unit price = amount row, or at least two
    description + amount rows.
Rows that merely restate a payment (cash, change, "amount paid", bank
transfer) or reference another document ("Invoice INV-1042 5,000.00") never
count as items, so a remittance advice that lists the invoices it settles
stays a remittance. When unsure the verdict stays 'remittance': that costs a
review click, whereas a payment confirmation misfiled as a payable could be
paid twice. Explicit 'remittance' wording is never overridden.

Reasons
Every verdict carries a short human-readable reason for the review queue,
built from the same evidence that produced the verdict.
"""

import re
from pathlib import PurePath
from typing import NamedTuple

__all__ = ["Classification", "classify_document", "classify_with_reason"]

OTHER = "other"


class Classification(NamedTuple):
    """The verdict plus a one-line explanation of why."""

    doc_type: str
    reason: str


_KEYWORDS: dict[str, tuple[str, ...]] = {
    "invoice": ("invoice", "inv", "bill"),
    "purchase_order": ("purchase order", "purchase_order", "po"),
    "remittance": ("remittance", "receipt", "payment", "token-tax"),
}

_SEPARATORS = re.compile(r"[\s_\-]+")


def _normalize(text: str) -> str:
    """Lowercase and collapse whitespace, '_' and '-' into single spaces."""
    return _SEPARATORS.sub(" ", text.lower()).strip()


def _build_pattern(keywords: tuple[str, ...]) -> re.Pattern[str]:
    # Longest first so "purchase order" is tried before "po".
    normalized = sorted({_normalize(k) for k in keywords}, key=len, reverse=True)
    # Plural "s" only for 4+ letters: "pos" (point of sale) must not match "po".
    alternatives = [re.escape(k) + ("s?" if len(k) >= 4 else "") for k in normalized]
    # Lookarounds reject letters only; digits and underscores are valid boundaries.
    return re.compile(r"(?<![a-z])(?:" + "|".join(alternatives) + r")(?![a-z])")


_PATTERNS: dict[str, re.Pattern[str]] = {
    category: _build_pattern(keywords) for category, keywords in _KEYWORDS.items()
}


def _count_matches(text: str) -> dict[str, int]:
    """Keyword hits per category; categories with no hits are omitted."""
    haystack = _normalize(text)
    counts = {cat: len(pattern.findall(haystack)) for cat, pattern in _PATTERNS.items()}
    return {cat: n for cat, n in counts.items() if n}


def _leaders(counts: dict[str, int]) -> list[str]:
    """Categories sharing the highest hit count (empty if there are no hits)."""
    if not counts:
        return []
    top = max(counts.values())
    return [cat for cat, n in counts.items() if n == top]


def _matched_terms(text: str, category: str) -> list[str]:
    """Distinct keywords of one category found in text, in order of appearance."""
    terms: list[str] = []
    for match in _PATTERNS[category].finditer(_normalize(text)):
        if match.group(0) not in terms:
            terms.append(match.group(0))
    return terms


# --------------------------------------------------------------------------- #
# Receipt evidence: is there a total, and are there itemised charges?
# --------------------------------------------------------------------------- #

_NUM = r"\d[\d,]*(?:\.\d+)?"
_CUR = r"(?:PKR|Rs\.?|USD|EUR|GBP|[$€£₨])"
_MAX_LINE = 200  # real rows are short; skipping long OCR noise also bounds regex cost

_SUBTOTAL_LABEL_RE = re.compile(r"sub[\s\-]*total", re.I)
# A total label followed, on the same line, by something that starts like an amount.
_TOTAL_RE = re.compile(
    r"(?<![a-z])(?:grand\s+total|total|amount\s+due|balance\s+due)(?![a-z])"
    r"(?!\s*(?:tax|vat|gst|qty|quantity|items?|discount|words))"
    r"[^\n\d]{0,25}\d",
    re.I,
)

# desc  qty [x] unit  amount   (e.g. "Milk 1L   2 x 150.00   300.00")
_QTY_ROW_RE = re.compile(
    rf"^(?P<desc>.*?[A-Za-z].*?)\s+(?P<qty>{_NUM})(?:\s*[x×@]\s*|\s+)"
    rf"(?:{_CUR}\s*)?(?P<unit>{_NUM})\s+(?:{_CUR}\s*)?(?P<amt>{_NUM})(?:\s*/-)?$",
    re.I,
)
# desc  amount-with-cents   (e.g. "Coffee   4.50"); cents rule out phones and addresses
_PRICED_ROW_RE = re.compile(
    rf"^(?P<desc>.*?[A-Za-z].*?)\s+(?:{_CUR}\s*)?(?P<amt>\d[\d,]*\.\d{{2}})(?:\s*/-)?$",
    re.I,
)
# Summary rows are never items.
_SUMMARY_ROW_RE = re.compile(
    r"^\W*(?:sub[\s\-]*total|grand|total|tax|vat|gst|discount|balance|amount\s+due)(?![a-z])",
    re.I,
)
# A bare description + amount row is only an item if it is not restating a payment
# or pointing at another document.
_NOT_AN_ITEM_RE = re.compile(
    r"(?<![a-z])(?:sub[\s\-]*total|grand|total|tax|vat|gst|discount|balance|amount|change|"
    r"cash|tender(?:ed)?|paid|pay(?:ment)?s?|card|visa|master\s*card|rounding|tip|due|"
    r"refund|transfer|bank|cheque|check|chq|invoices?|inv|bills?|receipts?|remittance|po|"
    r"purchase\s+order|ref|reference)(?![a-z])",
    re.I,
)


class _Receipt(NamedTuple):
    has_total: bool
    items: int  # item-like rows found (quantity rows + plain priced rows)
    itemised: bool  # enough rows to call the charges itemised


def _to_number(token: str) -> float | None:
    try:
        return float(token.replace(",", ""))
    except ValueError:
        return None


def _receipt_evidence(raw_text: str) -> _Receipt:
    # POS receipts right-align amounts behind long runs of spaces; collapse them
    # so "Total <30 spaces> 865.80" is still "a total label followed by an amount".
    squeezed = re.sub(r"[ \t ]+", " ", raw_text)
    has_total = _TOTAL_RE.search(_SUBTOTAL_LABEL_RE.sub(" ", squeezed)) is not None

    quantified = 0  # qty x unit = amount: a real charge row on its own
    priced = 0  # description + amount: needs company
    for raw_line in raw_text.splitlines():
        line = " ".join(raw_line.split())
        if not line or len(line) > _MAX_LINE or _SUMMARY_ROW_RE.match(line):
            continue
        match = _QTY_ROW_RE.match(line)
        if match:
            qty, unit, amount = (_to_number(match[k]) for k in ("qty", "unit", "amt"))
            if (
                qty is not None
                and unit is not None
                and amount is not None
                and abs(qty * unit - amount) <= max(0.02, 0.01 * abs(amount))
            ):
                quantified += 1
                continue
        match = _PRICED_ROW_RE.match(line)
        if match and not _NOT_AN_ITEM_RE.search(match["desc"]):
            priced += 1

    return _Receipt(
        has_total=has_total,
        items=quantified + priced,
        itemised=quantified >= 1 or priced >= 2,
    )


# --------------------------------------------------------------------------- #
# Verdicts and reasons
# --------------------------------------------------------------------------- #

_RECEIPT_WORDING = {"receipt", "payment"}


def _quote(terms: list[str]) -> str:
    return "/".join(f"'{t}'" for t in terms[:3])


def _only_receipt_wording(terms: list[str]) -> bool:
    """True if the remittance hits are all 'receipt'/'payment' (so evidence may override)."""
    return bool(terms) and all(t.rstrip("s") in _RECEIPT_WORDING for t in terms)


def _verdict(
    category: str, source: str, source_text: str, raw_text: str | None
) -> Classification:
    """Final verdict for a keyword-decided category, with the reason built from evidence."""
    terms = _matched_terms(source_text, category)
    quoted = _quote(terms)
    receipt = _receipt_evidence(raw_text) if raw_text is not None else None

    if category == "remittance":
        wording = f"{quoted} wording in {source}"
        if receipt is None:
            return Classification(category, f"remittance — {wording}, no text to check for line items")
        if receipt.has_total and receipt.itemised:
            if _only_receipt_wording(terms):
                return Classification(
                    "invoice",
                    f"invoice — {wording}, but itemised lines + total found "
                    "(vendor receipt = payable bill)",
                )
            return Classification(
                category,
                f"remittance — {wording}; itemised lines + total found, "
                "but explicit remittance wording kept",
            )
        if receipt.items == 0:
            detail = "total but no line items" if receipt.has_total else "no line items"
        elif not receipt.has_total:
            detail = "line items but no total"
        else:
            detail = "total but too few line items to call it a bill"
        return Classification(category, f"remittance — {wording}, {detail}")

    noun = "keywords" if len(terms) > 1 else "keyword"
    reason = f"{category} — {quoted} {noun} in {source}"
    if category == "invoice" and receipt is not None and receipt.has_total:
        reason += " + total found"
    return Classification(category, reason)


def classify_with_reason(file_path: str, raw_text: str | None) -> Classification:
    """Return the verdict ('invoice', 'purchase_order', 'remittance' or 'other')
    and a short human-readable reason for it."""
    # .stem drops directories and the extension (".po" is a gettext file type).
    name = PurePath(file_path).stem
    name_leaders = _leaders(_count_matches(name))
    if len(name_leaders) == 1:
        return _verdict(name_leaders[0], "filename", name, raw_text)

    tied = name_leaders  # empty (no hits) or 2+ categories sharing the top count

    if raw_text is not None:
        text_counts = _count_matches(raw_text)
        if tied:
            # The filename already narrowed it down; text may only break the tie.
            text_counts = {c: n for c, n in text_counts.items() if c in tied}
        text_leaders = _leaders(text_counts)
        if len(text_leaders) == 1:
            return _verdict(text_leaders[0], "text", raw_text, raw_text)
        if len(text_leaders) > 1:
            tied = text_leaders

    if tied:
        # TODO(llm-fallback): resolve the ambiguity with an LLM call here and
        # return its label if confident (validate it is one of the four allowed
        # values). Deliberately not reached when nothing matched at all, so
        # unrelated files (CVs, calendar invites) stay a free 'other'.
        return Classification(
            OTHER,
            f"{OTHER} — ambiguous: {'/'.join(sorted(tied))} keywords tied, needs human review",
        )

    return Classification(OTHER, f"{OTHER} — no category keywords matched")


def classify_document(file_path: str, raw_text: str | None) -> str:
    """Return 'invoice', 'purchase_order', 'remittance' or 'other'."""
    return classify_with_reason(file_path, raw_text).doc_type
