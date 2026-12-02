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
TODO in classify_document).
"""

import re
from pathlib import PurePath

__all__ = ["classify_document"]

OTHER = "other"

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


def classify_document(file_path: str, raw_text: str | None) -> str:
    """Return 'invoice', 'purchase_order', 'remittance' or 'other'."""
    # .stem drops directories and the extension (".po" is a gettext file type).
    name_leaders = _leaders(_count_matches(PurePath(file_path).stem))
    if len(name_leaders) == 1:
        return name_leaders[0]

    ambiguous = len(name_leaders) > 1

    if raw_text is not None:
        text_counts = _count_matches(raw_text)
        if ambiguous:
            # The filename already narrowed it down; text may only break the tie.
            text_counts = {c: n for c, n in text_counts.items() if c in name_leaders}
        text_leaders = _leaders(text_counts)
        if len(text_leaders) == 1:
            return text_leaders[0]
        ambiguous = ambiguous or len(text_leaders) > 1

    if ambiguous:
        # TODO(llm-fallback): resolve the ambiguity with an LLM call here and
        # return its label if confident (validate it is one of the four allowed
        # values). Deliberately not reached when nothing matched at all, so
        # unrelated files (CVs, calendar invites) stay a free 'other'.
        pass

    return OTHER