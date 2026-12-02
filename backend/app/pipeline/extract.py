"""Invoice field extraction for the BillMind pipeline.

Fallback chain
--------------
1. ``text``: PDFs are read natively with PyMuPDF. Word boxes are regrouped into
   visual rows, so a table row stays on one line even when the PDF stores each
   cell as a separate text object. A PDF that yields fewer than
   ``MIN_TEXT_CHARS`` characters is treated as a scan. Image files (.jpg,
   .jpeg, .png) skip this stage.
2. ``ocr``: PDF pages are rendered at 300 dpi with PyMuPDF and passed to
   pytesseract; image files are OCR'd directly via Pillow.

If Stage 1 produced text but the parse is incomplete (no total, or the totals
cross-check fails), Stage 2 also runs and the better of the two results is
returned (see ``_pick_better``).

Totals cross-check
------------------
``totals_check`` is True when subtotal + tax equals total within
max(0.02, 0.1% of total). It is False only when all three amounts were found
and they contradict each other. If any of the three is missing it is True,
because there is nothing to contradict. A False value usually means a misread
digit (typically OCR) or a line the invoice does not itemise, such as
shipping or a discount, so downstream code should flag it for review.

``extract_fields`` never raises: unreadable or corrupt files return None
fields, ``raw_text == ''`` and the last stage attempted.
"""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any, Literal

import fitz  # PyMuPDF
import pytesseract
from PIL import Image, ImageOps

__all__ = ["extract_fields"]

logger = logging.getLogger(__name__)

Stage = Literal["text", "ocr", "vision"]
Result = dict[str, Any]

MIN_TEXT_CHARS = 40
OCR_DPI = 300
OCR_TIMEOUT_S = 60
# psm 6 (single uniform block) keeps table rows on one line better than the default.
TESSERACT_CONFIG = "--oem 3 --psm 6"
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")
VENDOR_SCAN_LINES = 15

# --------------------------------------------------------------------------- #
# Regular expressions
# --------------------------------------------------------------------------- #

_NUM = r"\d(?:[\d.,]*\d)?"
_NUM_RE = re.compile(_NUM)
_PERCENT_RE = re.compile(r"\d+(?:[.,]\d+)?\s*%")
_CUR_TOKEN = r"(?:PKR|USD|EUR|GBP|Rs\.?|[$\u20a8\u20ac\u00a3])"
_PURE_AMOUNT_RE = re.compile(rf"^(?:{_CUR_TOKEN}\s*)?{_NUM}(?:\s*/-)?$", re.I)
_COLUMN_GAP_RE = re.compile(r"\s{3,}|\t")

_MONTHS = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
_MONTH_NUM = {
    name: i
    for i, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"),
        start=1,
    )
}
_DATE_RE = re.compile(
    r"(?<!\d)(?:"
    r"(?P<iso>(?P<iy>\d{4})[-/.](?P<im>\d{1,2})[-/.](?P<iday>\d{1,2}))"
    r"|(?P<dmy>(?P<da>\d{1,2})[-/.](?P<db>\d{1,2})[-/.](?P<dy>\d{4}|\d{2}))"
    r"|(?P<dmon>(?P<dd>\d{1,2})(?:st|nd|rd|th)?[\s\-/.,]*"
    rf"(?P<dm>{_MONTHS})\b\.?[\s\-/.,]*(?P<dyr>\d{{4}}))"
    r")(?!\d)"
    rf"|\b(?P<mdy>(?P<mm>{_MONTHS})\b\.?\s*(?P<md>\d{{1,2}})(?:st|nd|rd|th)?,?\s*(?P<my>\d{{4}}))(?!\d)",
    re.I,
)

_INVOICE_DATE_RE = re.compile(
    r"invoice\s+date|date\s+of\s+issue|issue\s+date|bill\s+date", re.I
)
# Bare "date", but never the tail of "due date", "order date", etc.
_PLAIN_DATE_RE = re.compile(
    r"(?<!due\s)(?<!order\s)(?<!expiry\s)(?<!delivery\s)(?<!ship\s)\bdate\b", re.I
)
_DUE_DATE_RE = re.compile(
    r"due\s+date|payment\s+due(?:\s+date)?|date\s+due|due\s+(?:by|on)", re.I
)

_TOKEN = r"[A-Za-z0-9][A-Za-z0-9\-/_.]*"
_TOKEN_RE = re.compile(_TOKEN)
_INVOICE_NO_RE = re.compile(
    r"(?:invoice\s*(?:no\b\.?|number|num\b\.?|#)|inv\s*(?:no\b\.?|#)|bill\s*(?:no\b\.?|number|#))"
    rf"[\s:.#\-]*(?P<ref>{_TOKEN})?",
    re.I,
)
_PO_RE = re.compile(
    r"(?:\bpo\s*(?:no\b\.?|number|#|:)|purchase\s+order(?:\s*(?:no\b\.?|number|#))?)"
    rf"[\s:.#\-]*(?P<ref>{_TOKEN})?",
    re.I,
)

_SUBTOTAL_LABELS = (re.compile(r"sub[\s\-]*total|net\s+amount", re.I),)
_TAX_LABELS = (re.compile(r"\b(?:sales\s+tax|tax|vat|gst)\b", re.I),)
_TOTAL_LABELS = (
    re.compile(r"grand\s+total", re.I),
    re.compile(r"\btotal\b(?!\s*(?:tax|vat|gst|qty|quantity|items?|discount|words))", re.I),
    re.compile(r"(?:amount|balance)\s+due|total\s+due", re.I),
)
_TOTAL_SKIP_RE = re.compile(r"sub[\s\-]*total|\b(?:tax|vat|gst)\s+total", re.I)
_TAX_SKIP_RE = re.compile(
    r"tax\s+(?:invoice|id|no\b|number|reg\w*)"
    r"|\b(?:ntn|strn|due|balance|inc|incl\w*|excl\w*)\b",
    re.I,
)

_CURRENCY_PATTERNS: dict[str, re.Pattern[str]] = {
    "PKR": re.compile(r"\bPKR\b|\bRs(?![A-Za-z])|\brupees?\b|\u20a8", re.I),
    "USD": re.compile(r"\bUSD\b|\$|\bUS\s+dollars?\b", re.I),
    "EUR": re.compile(r"\bEUR\b|\u20ac|\beuros?\b", re.I),
    "GBP": re.compile(r"\bGBP\b|\u00a3", re.I),
}

_HEADER_RE = re.compile(
    r"(?:\b(?:tax\s+invoice|invoice|bill|receipt|statement|quotation|quote|proforma|"
    r"credit\s+note|debit\s+note|purchase\s+order|po|date|due|page|original|duplicate|copy|"
    r"ntn|strn|gst|vat|tax|total|subtotal|ref|reference|customer|ship|sold|attn|attention|"
    r"phone|tel|fax|email|e-mail|website|www|http|https)\b|@)",
    re.I,
)

_LINE_ITEM_RE = re.compile(
    rf"^(?P<desc>.*?[A-Za-z].*?)\s+(?P<qty>{_NUM})(?:\s+[A-Za-z]{{1,6}}\.?)?"
    rf"\s+(?:{_CUR_TOKEN}\s*)?(?P<unit>{_NUM})\s+(?:{_CUR_TOKEN}\s*)?(?P<amt>{_NUM})(?:\s*/-)?$",
    re.I,
)
_SUMMARY_ROW_RE = re.compile(
    r"^\W*(?:sub[\s\-]*total|grand|total|tax|vat|gst|discount|balance|amount\s+due)\b", re.I
)
_SERIAL_RE = re.compile(r"^\d{1,3}[.)]\s+")
_HAS_CENTS_RE = re.compile(r"[.,]\d{1,2}$")

_SCALAR_FIELDS = (
    "vendor_text", "invoice_number", "invoice_date", "due_date",
    "subtotal", "tax", "total", "currency", "po_reference",
)


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def extract_fields(file_path: str) -> dict:
    """Extract invoice fields from a PDF or image; never raises."""
    try:
        result = _run_chain(file_path)
    except Exception:  # belt and braces: each stage already guards itself
        logger.exception("extract_fields crashed for %s", file_path)
        result = _build_result("ocr" if _is_image(file_path) else "text", "")

    # Stage 3 (vision LLM): only when stages 1-2 left the result incomplete
    # and a Gemini key is configured. The vision module is imported lazily so
    # the chain keeps working before it lands / when the stage is off.
    if _is_incomplete(result):
        vision = _run_vision(file_path)
        if vision is not None:
            result = _merge_vision(result, vision)
    return result


def _run_vision(file_path: str) -> dict | None:
    from ..config import settings

    if not settings.gemini_api_key:
        return None
    try:
        from .vision import vision_extract
    except ImportError:
        logger.warning("vision stage requested but app.pipeline.vision is missing")
        return None
    try:
        return vision_extract(
            file_path, api_key=settings.gemini_api_key, model=settings.vision_model
        )
    except Exception:
        logger.exception("vision stage crashed for %s", file_path)
        return None


def _merge_vision(result: Result, vision: dict) -> Result:
    """Vision fills gaps; a complete vision result replaces the money fields.

    Rules: if vision is complete (total present, totals consistent), its
    scalar fields and line items win, keeping the earlier raw_text when
    vision returned none. Otherwise vision only fills fields that are still
    None, and stage_used becomes 'vision' only when vision supplied total.
    """
    vision_complete = vision.get("total") is not None and _totals_consistent(
        vision.get("subtotal"), vision.get("tax"), vision.get("total")
    )
    merged = dict(result)
    if vision_complete:
        for key in _SCALAR_FIELDS:
            if vision.get(key) is not None:
                merged[key] = vision[key]
        if vision.get("line_items"):
            merged["line_items"] = vision["line_items"]
        merged["stage_used"] = "vision"
    else:
        for key in _SCALAR_FIELDS:
            if merged[key] is None and vision.get(key) is not None:
                merged[key] = vision[key]
        if not merged["line_items"] and vision.get("line_items"):
            merged["line_items"] = vision["line_items"]
        if result["total"] is None and vision.get("total") is not None:
            merged["stage_used"] = "vision"
    if not merged["raw_text"] and vision.get("raw_text"):
        merged["raw_text"] = vision["raw_text"]
    merged["totals_check"] = _totals_consistent(
        merged["subtotal"], merged["tax"], merged["total"]
    )
    return merged


# --------------------------------------------------------------------------- #
# Stage orchestration
# --------------------------------------------------------------------------- #

def _run_chain(file_path: str) -> Result:
    if _is_image(file_path):
        return _run_stage("ocr", file_path)

    native = _run_stage("text", file_path)
    if len(_squash(native["raw_text"])) < MIN_TEXT_CHARS:
        return _run_stage("ocr", file_path)  # scanned PDF (or unreadable file)
    if _is_incomplete(native):
        return _pick_better(native, _run_stage("ocr", file_path))
    return native


def _run_stage(stage: Stage, file_path: str) -> Result:
    text = ""
    try:
        text = _native_text(file_path) if stage == "text" else _ocr_text(file_path)
        return _build_result(stage, text)
    except Exception:
        logger.exception("Stage %r failed for %s", stage, file_path)
        result = _build_result(stage, "")
        result["raw_text"] = text
        return result


def _is_image(file_path: str) -> bool:
    return str(file_path).lower().endswith(IMAGE_SUFFIXES)


def _squash(text: str) -> str:
    return " ".join(text.split())


def _is_incomplete(result: Result) -> bool:
    return result["total"] is None or not result["totals_check"]


def _filled(result: Result) -> int:
    return sum(result[key] is not None for key in _SCALAR_FIELDS) + bool(result["line_items"])


def _quality(result: Result) -> tuple[bool, int]:
    # totals_check is trivially True when amounts are missing, so "verified"
    # additionally requires all three amounts to be present.
    verified = result["totals_check"] and all(
        result[key] is not None for key in ("subtotal", "tax", "total")
    )
    return verified, _filled(result)


def _pick_better(first: Result, second: Result) -> Result:
    """Prefer a reconciled result, then more fields; ties keep `first` (native text)."""
    return second if _quality(second) > _quality(first) else first


# --------------------------------------------------------------------------- #
# Text acquisition
# --------------------------------------------------------------------------- #

def _native_text(file_path: str) -> str:
    with fitz.open(file_path) as doc:
        return "\n".join(_page_text(page) for page in doc).strip()


def _page_text(page: fitz.Page) -> str:
    """Rebuild visual rows from word boxes so table rows stay on a single line."""
    words = page.get_text("words")  # (x0, y0, x1, y1, text, block, line, word_no)
    words.sort(key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    rows: list[list[tuple]] = []
    row_mid = 0.0
    for word in words:
        mid, height = (word[1] + word[3]) / 2, word[3] - word[1]
        if rows and abs(mid - row_mid) <= max(2.0, height * 0.5):
            rows[-1].append(word)
        else:
            rows.append([word])
            row_mid = mid
    return "\n".join(_join_row(row) for row in rows)


def _join_row(row: list[tuple]) -> str:
    row.sort(key=lambda w: w[0])
    parts = [row[0][4]]
    for prev, cur in zip(row, row[1:]):
        # A wide gap marks a column break; later heuristics split on 3+ spaces.
        wide = cur[0] - prev[2] > max(8.0, prev[3] - prev[1])
        parts.append("   " if wide else " ")
        parts.append(cur[4])
    return "".join(parts)


def _ocr_text(file_path: str) -> str:
    return _ocr_image(file_path) if _is_image(file_path) else _ocr_pdf(file_path)


def _ocr_pdf(file_path: str) -> str:
    chunks: list[str] = []
    with fitz.open(file_path) as doc:
        for page_no, page in enumerate(doc, start=1):
            try:
                pix = page.get_pixmap(dpi=OCR_DPI, colorspace=fitz.csGRAY, alpha=False)
                image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
                chunks.append(
                    pytesseract.image_to_string(
                        image, config=TESSERACT_CONFIG, timeout=OCR_TIMEOUT_S
                    )
                )
            except Exception:
                logger.exception("OCR failed on page %d of %s", page_no, file_path)
    return "\n".join(chunks).strip()


def _ocr_image(file_path: str) -> str:
    with Image.open(file_path) as img:
        gray = _to_gray(ImageOps.exif_transpose(img))  # phone photos store rotation in EXIF
        return pytesseract.image_to_string(
            gray, config=TESSERACT_CONFIG, timeout=OCR_TIMEOUT_S
        ).strip()


def _to_gray(img: Image.Image) -> Image.Image:
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        # Transparent pixels are black after a plain convert("L"), hiding dark text.
        img = Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba)
    return img.convert("L")


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #

def _build_result(stage: Stage, text: str) -> Result:
    lines = _clean_lines(text)
    subtotal = _find_amount(lines, _SUBTOTAL_LABELS)
    tax = _find_amount(lines, _TAX_LABELS, _TAX_SKIP_RE)
    total = _find_amount(lines, _TOTAL_LABELS, _TOTAL_SKIP_RE)
    return {
        "stage_used": stage,
        "raw_text": text,
        "vendor_text": _find_vendor(lines),
        "invoice_number": _find_reference(lines, _INVOICE_NO_RE),
        "invoice_date": _find_date(lines, _INVOICE_DATE_RE) or _find_date(lines, _PLAIN_DATE_RE),
        "due_date": _find_date(lines, _DUE_DATE_RE),
        "subtotal": subtotal,
        "tax": tax,
        "total": total,
        "currency": _detect_currency(text),
        "po_reference": _find_reference(lines, _PO_RE),
        "line_items": _parse_line_items(lines),
        "totals_check": _totals_consistent(subtotal, tax, total),
    }


def _clean_lines(text: str) -> list[str]:
    stripped = (line.replace("\xa0", " ").strip() for line in text.splitlines())
    return [line for line in stripped if line]


def _totals_consistent(subtotal: float | None, tax: float | None, total: float | None) -> bool:
    if subtotal is None or tax is None or total is None:
        return True  # nothing to contradict
    tolerance = max(0.02, 0.001 * abs(total))
    return abs(subtotal + tax - total) <= tolerance + 1e-9


def _to_float(token: str) -> float | None:
    """Parse '1,180.00', '1180', '1.180,00' or '1180,50' into a float."""
    s = token.strip()
    last_dot, last_comma = s.rfind("."), s.rfind(",")
    decimal: str | None
    if last_dot >= 0 and last_comma >= 0:
        decimal = "." if last_dot > last_comma else ","
    elif last_comma >= 0:
        # "1,180" is a thousands separator; "1180,50" is a decimal comma.
        decimal = "," if s.count(",") == 1 and len(s) - last_comma - 1 in (1, 2) else None
    elif last_dot >= 0:
        decimal = "." if s.count(".") == 1 else None
    else:
        decimal = None

    if decimal:
        whole, _, frac = s.rpartition(decimal)
        s = re.sub(r"\D", "", whole) + "." + re.sub(r"\D", "", frac)
    else:
        s = re.sub(r"\D", "", s)
    try:
        return float(s)
    except ValueError:
        return None


def _last_amount(segment: str) -> float | None:
    # Drop percentages ("18%") and dates so they are not mistaken for amounts.
    segment = _DATE_RE.sub(" ", _PERCENT_RE.sub(" ", segment))
    numbers = _NUM_RE.findall(segment)
    return _to_float(numbers[-1]) if numbers else None


def _find_amount(
    lines: list[str],
    labels: tuple[re.Pattern[str], ...],
    skip: re.Pattern[str] | None = None,
) -> float | None:
    for label in labels:  # labels are in priority order
        for i in range(len(lines) - 1, -1, -1):  # summary block sits at the bottom
            line = lines[i]
            match = label.search(line)
            if match is None or (skip is not None and skip.search(line)):
                continue
            value = _last_amount(line[match.end():])
            if value is None and i + 1 < len(lines) and _PURE_AMOUNT_RE.match(lines[i + 1]):
                value = _last_amount(lines[i + 1])  # label and value on separate lines
            if value is not None:
                return value
    return None


def _expand_year(raw: str) -> int:
    year = int(raw)
    if len(raw) == 4:
        return year
    return 2000 + year if year < 70 else 1900 + year


def _match_to_iso(m: re.Match[str]) -> str | None:
    if m.group("iso"):
        year, month, day = int(m["iy"]), int(m["im"]), int(m["iday"])
    elif m.group("dmy"):
        day, month, year = int(m["da"]), int(m["db"]), _expand_year(m["dy"])
        if month > 12 >= day:  # day-first by default; swap only when unambiguously mm/dd
            day, month = month, day
    elif m.group("dmon"):
        day, month, year = int(m["dd"]), _MONTH_NUM[m["dm"][:3].lower()], int(m["dyr"])
    else:
        month, day, year = _MONTH_NUM[m["mm"][:3].lower()], int(m["md"]), int(m["my"])
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _first_date(text: str) -> str | None:
    for match in _DATE_RE.finditer(text):
        iso = _match_to_iso(match)
        if iso:
            return iso
    return None


def _find_date(lines: list[str], label: re.Pattern[str]) -> str | None:
    for i, line in enumerate(lines):
        match = label.search(line)
        if match is None:
            continue
        rest = line[match.end():]
        found = _first_date(rest)
        if found:
            return found
        # Only look at the next line when the label line carries no value at all.
        if not re.search(r"[A-Za-z0-9]", rest) and i + 1 < len(lines):
            found = _first_date(lines[i + 1])
            if found:
                return found
    return None


def _find_reference(lines: list[str], pattern: re.Pattern[str]) -> str | None:
    for i, line in enumerate(lines):
        for match in pattern.finditer(line):
            ref = match.group("ref")
            if ref is None and i + 1 < len(lines):
                nxt = _TOKEN_RE.match(lines[i + 1])  # value on the next line
                ref = nxt.group(0) if nxt else None
            ref = (ref or "").strip(".-/_")
            # Requiring a digit rejects "Invoice No Date: ..." style false hits.
            if any(ch.isdigit() for ch in ref):
                return ref
    return None


def _detect_currency(text: str) -> str | None:
    best: tuple[int, int, str] | None = None  # (-hit_count, first_position, code)
    for code, pattern in _CURRENCY_PATTERNS.items():
        positions = [m.start() for m in pattern.finditer(text)]
        if positions:
            candidate = (-len(positions), positions[0], code)
            if best is None or candidate < best:
                best = candidate
    return best[2] if best else None


def _is_vendor_candidate(segment: str) -> bool:
    letters = sum(ch.isalpha() for ch in segment)
    return letters >= 3 and not _HEADER_RE.search(segment) and not _DATE_RE.search(segment)


def _find_vendor(lines: list[str]) -> str | None:
    for line in lines[:VENDOR_SCAN_LINES]:
        # A wide gap means side-by-side columns (e.g. vendor left, invoice meta right).
        for segment in _COLUMN_GAP_RE.split(line):
            segment = segment.strip(" -|:*")
            if _is_vendor_candidate(segment):
                return segment
    return None


def _parse_line_items(lines: list[str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for line in lines:
        match = _LINE_ITEM_RE.match(line)
        if match is None:
            continue
        description = _SERIAL_RE.sub("", " ".join(match["desc"].split()))
        qty, unit, amount = (_to_float(match[key]) for key in ("qty", "unit", "amt"))
        if not description or _SUMMARY_ROW_RE.match(description):
            continue
        if qty is None or unit is None or amount is None:
            continue
        # Filters phone numbers and addresses: a real row multiplies out or prints cents.
        multiplies = abs(qty * unit - amount) <= max(0.02, 0.01 * abs(amount))
        if not (multiplies or _HAS_CENTS_RE.search(match["amt"])):
            continue
        items.append(
            {"description": description, "qty": qty, "unit_price": unit, "amount": amount}
        )
    return items