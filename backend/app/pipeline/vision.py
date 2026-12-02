"""Vision-LLM stage (stage 3) of the BillMind extraction chain.

Renders the document to one PNG, sends it to the Gemini REST API and maps the
JSON reply onto the same field set that ``extract.py`` parses with regexes, so
the result can replace an incomplete text/OCR result. ``stage_used`` is
``"vision"``.

Limitations
-----------
* PDFs: only the FIRST page is rendered (200 dpi) and sent. Invoices whose
  totals or line items continue on page 2+ come back incomplete.
* Image files are flattened onto white and downscaled to ``MAX_IMAGE_SIDE``.

Trust model
-----------
Model output is untrusted. Every field is coerced to its declared type, bad
values become None, and ``totals_check`` is recomputed locally (never taken
from the model): True when subtotal + tax equals total within
max(0.02, 0.1% of total), False when all three are present but disagree, True
when any is missing because there is nothing to contradict.

Failure contract
----------------
``vision_extract`` never raises. Any failure (unreadable file, network error,
non-200 response, malformed JSON) is logged and returns None, so the caller
can keep its best earlier result.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import math
import re
from datetime import date
from pathlib import Path
from typing import Any

import fitz  # PyMuPDF
import httpx
from PIL import Image, ImageOps

__all__ = ["vision_extract"]

logger = logging.getLogger(__name__)

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
PDF_DPI = 200
REQUEST_TIMEOUT_S = 30
# Inline image data counts toward a request-size limit, so cap huge phone photos.
MAX_IMAGE_SIDE = 3000
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")

PROMPT = """You are an accounts-payable data-entry assistant. Extract the invoice fields from the attached image.

Return ONLY a JSON object (no markdown, no commentary) with exactly these keys:
- "vendor_text": name of the company that issued the invoice (string)
- "invoice_number": the invoice or bill number (string)
- "invoice_date": the invoice date in ISO format YYYY-MM-DD
- "due_date": the payment due date in ISO format YYYY-MM-DD
- "subtotal": amount before tax (number)
- "tax": total tax / VAT / GST amount (number)
- "total": final amount payable (number)
- "currency": ISO 4217 code such as "PKR" or "USD"
- "po_reference": the purchase order reference (string)
- "line_items": a list of objects {"description": string, "qty": number, "unit_price": number, "amount": number}
- "raw_text": a full transcription of all visible text, in reading order

Rules:
- Do not invent values. Use null when a field is not visible in the image.
- Money values must be plain numbers with no currency symbols or thousands separators (1180.5, not "Rs 1,180.50").
- Convert all dates to YYYY-MM-DD. Treat dd/mm/yyyy as day-first unless the document clearly uses month-first.
- Use null for any missing value inside a line item, and [] when there are no line items.
"""

_NULL_STRINGS = frozenset({"", "null", "none", "n/a"})
_FENCE_RE = re.compile(r"^```[a-z]*\s*(.*?)\s*```$", re.S | re.I)
_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")


class VisionError(Exception):
    """Expected, already-described failure of the vision stage."""


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def vision_extract(file_path: str, api_key: str, model: str) -> dict | None:
    """Extract invoice fields from the first page of a PDF or an image via Gemini.

    Returns the extract-style result dict with ``stage_used == "vision"``,
    or None on any failure.
    """
    try:
        if not api_key or not model:
            raise VisionError("api_key and model are required")
        png_bytes = _render_to_png(file_path)
        model_text = _request_model_output(png_bytes, api_key, model)
        return _build_result(_parse_model_json(model_text))
    except VisionError as exc:
        logger.warning("Vision extraction failed for %s: %s", file_path, exc)
    except httpx.HTTPError as exc:
        logger.warning("Gemini request failed for %s: %r", file_path, exc)
    except Exception:
        logger.exception("Unexpected error in vision_extract for %s", file_path)
    return None


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #

def _render_to_png(file_path: str) -> bytes:
    suffix = Path(file_path).suffix.lower()
    if suffix == ".pdf":
        return _render_pdf_first_page(file_path)
    if suffix in IMAGE_SUFFIXES:
        return _image_file_to_png(file_path)
    raise VisionError(f"unsupported file type: {suffix or '(none)'}")


def _render_pdf_first_page(file_path: str) -> bytes:
    with fitz.open(file_path) as doc:
        if doc.page_count == 0:
            raise VisionError("PDF has no pages")
        return doc.load_page(0).get_pixmap(dpi=PDF_DPI, alpha=False).tobytes("png")


def _image_file_to_png(file_path: str) -> bytes:
    with Image.open(file_path) as img:
        img = ImageOps.exif_transpose(img)  # phone photos store rotation in EXIF
        img = _flatten(img)
        img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))  # only ever shrinks
        buffer = io.BytesIO()
        img.save(buffer, format="PNG")
        return buffer.getvalue()


def _flatten(img: Image.Image) -> Image.Image:
    """Return an opaque RGB image; transparent pixels become white, not black."""
    if img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGBA", rgba.size, "white")
        return Image.alpha_composite(background, rgba).convert("RGB")
    return img.convert("RGB")


# --------------------------------------------------------------------------- #
# Gemini call
# --------------------------------------------------------------------------- #

def _request_model_output(png_bytes: bytes, api_key: str, model: str) -> str:
    body = {
        "contents": [
            {
                "parts": [
                    {"text": PROMPT},
                    {
                        "inline_data": {
                            "mime_type": "image/png",
                            "data": base64.b64encode(png_bytes).decode("ascii"),
                        }
                    },
                ]
            }
        ],
        "generationConfig": {"response_mime_type": "application/json", "temperature": 0},
    }
    response = httpx.post(
        API_URL.format(model=model),
        headers={"x-goog-api-key": api_key},
        json=body,
        timeout=REQUEST_TIMEOUT_S,
    )
    if response.status_code != 200:
        raise VisionError(f"Gemini returned HTTP {response.status_code}: {response.text[:300]}")
    try:
        text = response.json()["candidates"][0]["content"]["parts"][0]["text"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        # Blocked or empty generations have no candidates/content/parts.
        raise VisionError(f"unexpected Gemini response shape ({exc!r})") from exc
    if not isinstance(text, str):
        raise VisionError("Gemini response text is not a string")
    return text


def _parse_model_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    fenced = _FENCE_RE.match(cleaned)
    if fenced:
        cleaned = fenced.group(1)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise VisionError(f"model did not return valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise VisionError("model JSON is not an object")
    return data


# --------------------------------------------------------------------------- #
# Type coercion
# --------------------------------------------------------------------------- #

def _to_str(value: Any) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = str(value).strip()
    return None if text.lower() in _NULL_STRINGS else text


def _parse_numeric_string(text: str) -> float | None:
    s = re.sub(r"[^\d.,\-]", "", text)
    if not re.search(r"\d", s):
        return None
    last_dot, last_comma = s.rfind("."), s.rfind(",")
    if last_comma > last_dot and len(s) - last_comma - 1 in (1, 2):
        s = s.replace(".", "").replace(",", ".")  # decimal comma: "1.180,00", "1180,50"
    else:
        s = s.replace(",", "")  # thousands separators: "1,180.00", "1,180"
    try:
        return float(s)
    except ValueError:
        return None


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number: float | None = float(value)
    elif isinstance(value, str):
        number = _parse_numeric_string(value)
    else:
        return None
    return number if number is not None and math.isfinite(number) else None


def _to_money(value: Any) -> float | None:
    number = _to_float(value)
    return None if number is None else round(number, 2)


def _to_iso_date(value: Any) -> str | None:
    text = _to_str(value)
    if text is None:
        return None
    match = _ISO_DATE_RE.match(text)  # tolerates a trailing time component
    if match is None:
        logger.debug("Dropping non-ISO date from model: %r", text)
        return None
    try:
        return date(int(match[1]), int(match[2]), int(match[3])).isoformat()
    except ValueError:
        return None


def _to_currency(value: Any) -> str | None:
    text = _to_str(value)
    if text is None:
        return None
    code = text.upper()
    return code if re.fullmatch(r"[A-Z]{3}", code) else None


def _to_line_items(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    items: list[dict[str, Any]] = []
    for row in value:
        if not isinstance(row, dict):
            continue
        item = {
            "description": _to_str(row.get("description")) or "",
            "qty": _to_float(row.get("qty")),
            "unit_price": _to_money(row.get("unit_price")),
            "amount": _to_money(row.get("amount")),
        }
        has_numbers = any(item[key] is not None for key in ("qty", "unit_price", "amount"))
        if item["description"] or has_numbers:
            items.append(item)
    return items


# --------------------------------------------------------------------------- #
# Result assembly
# --------------------------------------------------------------------------- #

def _totals_consistent(subtotal: float | None, tax: float | None, total: float | None) -> bool:
    if subtotal is None or tax is None or total is None:
        return True  # nothing to contradict
    tolerance = max(0.02, 0.001 * abs(total))
    return abs(subtotal + tax - total) <= tolerance + 1e-9


def _build_result(data: dict[str, Any]) -> dict[str, Any]:
    subtotal = _to_money(data.get("subtotal"))
    tax = _to_money(data.get("tax"))
    total = _to_money(data.get("total"))
    return {
        "stage_used": "vision",
        "raw_text": _to_str(data.get("raw_text")) or "",
        "vendor_text": _to_str(data.get("vendor_text")),
        "invoice_number": _to_str(data.get("invoice_number")),
        "invoice_date": _to_iso_date(data.get("invoice_date")),
        "due_date": _to_iso_date(data.get("due_date")),
        "subtotal": subtotal,
        "tax": tax,
        "total": total,
        "currency": _to_currency(data.get("currency")),
        "po_reference": _to_str(data.get("po_reference")),
        "line_items": _to_line_items(data.get("line_items")),
        "totals_check": _totals_consistent(subtotal, tax, total),
    }