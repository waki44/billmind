"""
QuickBooks Online sandbox client for BillMind.
Handles OAuth2, token refresh, vendor/account lookup, and Bill creation.
"""
from __future__ import annotations

import base64
import importlib
import json
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import httpx

try:
    from sqlalchemy.orm import Session
except ModuleNotFoundError:
    class Session:
        """Minimal fallback for environments where SQLAlchemy is unavailable."""

try:
    HTTPException = importlib.import_module("fastapi").HTTPException
except ModuleNotFoundError:
    class HTTPException(Exception):
        """Minimal fallback for environments where FastAPI is unavailable."""

        def __init__(self, status_code: int, detail: str):
            self.status_code = status_code
            self.detail = detail
            super().__init__(detail)

from app.models import (
    Bill,
    Document,
    Extraction,
    ExtractionLineItem,
    GLAccount,
    QBOToken,
    Vendor,
)

logger = logging.getLogger(__name__)


class _Response:
    def __init__(self, status_code: int, body: bytes):
        self.status_code = status_code
        self.text = body.decode("utf-8", errors="replace")

    def json(self) -> dict:
        return json.loads(self.text)


def _request(
    method: str,
    url: str,
    headers: dict[str, str],
    *,
    data: Optional[dict] = None,
    payload: Optional[dict] = None,
    params: Optional[dict] = None,
) -> _Response:
    if params:
        url += ("&" if "?" in url else "?") + urlencode(params)
    request_headers = dict(headers)
    body = None
    if data is not None:
        body = urlencode(data).encode("utf-8")
    elif payload is not None:
        body = json.dumps(payload).encode("utf-8")
    request = Request(url, data=body, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=30) as response:
            return _Response(response.status, response.read())
    except HTTPError as error:
        return _Response(error.code, error.read())

# ---------------------------------------------------------------------------
# Config (never log the actual values)
# ---------------------------------------------------------------------------
QBO_CLIENT_ID = os.getenv("QBO_CLIENT_ID", "")
QBO_CLIENT_SECRET = os.getenv("QBO_CLIENT_SECRET", "")
QBO_REDIRECT_URI = os.getenv("QBO_REDIRECT_URI", "http://localhost:8000/qbo/callback")

AUTH_URL = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
SANDBOX_BASE = "https://sandbox-quickbooks.api.intuit.com"

# In-memory CSRF state store (fine for single-process / demo)
_oauth_states: dict[str, datetime] = {}


def _basic_auth_header() -> str:
    raw = f"{QBO_CLIENT_ID}:{QBO_CLIENT_SECRET}".encode()
    return "Basic " + base64.b64encode(raw).decode()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_aware(dt: datetime) -> datetime:
    """SQLite sometimes returns naive datetimes; make them UTC-aware."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


# ---------------------------------------------------------------------------
# OAuth helpers
# ---------------------------------------------------------------------------
def build_connect_url() -> str:
    if not QBO_CLIENT_ID:
        raise HTTPException(status_code=500, detail="QBO_CLIENT_ID is not configured")
    state = secrets.token_urlsafe(32)
    _oauth_states[state] = _now()
    cutoff = _now() - timedelta(minutes=10)
    for k in list(_oauth_states):
        if _oauth_states[k] < cutoff:
            del _oauth_states[k]

    params = {
        "client_id": QBO_CLIENT_ID,
        "redirect_uri": QBO_REDIRECT_URI,
        "response_type": "code",
        "scope": "com.intuit.quickbooks.accounting",
        "state": state,
    }
    return f"{AUTH_URL}?{urlencode(params)}"


def exchange_code_for_tokens(code: str, state: str, realm_id: str, db: Session) -> QBOToken:
    if state not in _oauth_states:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state")
    del _oauth_states[state]

    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": QBO_REDIRECT_URI,
    }
    headers = {
        "Authorization": _basic_auth_header(),
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    with httpx.Client(timeout=30) as client:
        resp = client.post(TOKEN_URL, data=data, headers=headers)

    if resp.status_code != 200:
        logger.error("QBO token exchange failed: status=%s", resp.status_code)
        raise HTTPException(status_code=502, detail="Failed to exchange authorization code with Intuit")

    body = resp.json()
    access_token = body["access_token"]
    refresh_token = body["refresh_token"]
    expires_in = int(body.get("expires_in", 3600))
    x_refresh_expires = body.get("x_refresh_token_expires_in")

    token = db.query(QBOToken).filter(QBOToken.id == 1).first()
    if not token:
        token = QBOToken(id=1)
        db.add(token)

    token.realm_id = realm_id
    token.access_token = access_token
    token.refresh_token = refresh_token
    token.access_token_expires_at = _now() + timedelta(seconds=expires_in)
    if x_refresh_expires:
        token.refresh_token_expires_at = _now() + timedelta(seconds=int(x_refresh_expires))
    db.commit()
    db.refresh(token)
    logger.info("QBO tokens stored for realm_id=%s", realm_id)
    return token


def _refresh_tokens(token: QBOToken, db: Session) -> QBOToken:
    data = {
        "grant_type": "refresh_token",
        "refresh_token": token.refresh_token,
    }
    headers = {
        "Authorization": _basic_auth_header(),
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    with httpx.Client(timeout=30) as client:
        resp = client.post(TOKEN_URL, data=data, headers=headers)

    if resp.status_code != 200:
        logger.error("QBO token refresh failed: status=%s", resp.status_code)
        raise HTTPException(status_code=502, detail="Failed to refresh QuickBooks access token")

    body = resp.json()
    token.access_token = body["access_token"]
    token.refresh_token = body["refresh_token"]  # Intuit rotates it
    expires_in = int(body.get("expires_in", 3600))
    token.access_token_expires_at = _now() + timedelta(seconds=expires_in)
    if body.get("x_refresh_token_expires_in"):
        token.refresh_token_expires_at = _now() + timedelta(seconds=int(body["x_refresh_token_expires_in"]))
    db.commit()
    db.refresh(token)
    logger.info("QBO tokens refreshed for realm_id=%s", token.realm_id)
    return token


def get_valid_token(db: Session) -> QBOToken:
    token = db.query(QBOToken).filter(QBOToken.id == 1).first()
    if not token:
        raise HTTPException(
            status_code=400,
            detail="QuickBooks is not connected. Visit GET /qbo/connect first.",
        )
    expires_at = _ensure_aware(token.access_token_expires_at)
    if expires_at <= _now() + timedelta(minutes=5):
        token = _refresh_tokens(token, db)
    return token


# ---------------------------------------------------------------------------
# Low-level API helpers
# ---------------------------------------------------------------------------
def _api_headers(access_token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def _qbo_get(path: str, token: QBOToken, params: Optional[dict] = None) -> dict:
    url = f"{SANDBOX_BASE}/v3/company/{token.realm_id}/{path}"
    with httpx.Client(timeout=30) as client:
        resp = client.get(url, headers=_api_headers(token.access_token), params=params)
    if resp.status_code >= 400:
        raise _intuit_error(resp)
    return resp.json()


def _qbo_post(path: str, token: QBOToken, payload: dict) -> dict:
    url = f"{SANDBOX_BASE}/v3/company/{token.realm_id}/{path}"
    with httpx.Client(timeout=30) as client:
        resp = client.post(url, headers=_api_headers(token.access_token), json=payload)
    if resp.status_code >= 400:
        raise _intuit_error(resp)
    return resp.json()


def _intuit_error(resp: httpx.Response) -> HTTPException:
    try:
        body = resp.json()
        fault = body.get("Fault", {})
        errors = fault.get("Error", [])
        if errors:
            msg = errors[0].get("Message") or errors[0].get("Detail") or str(errors[0])
        else:
            msg = body.get("message") or resp.text[:300]
    except Exception:
        msg = resp.text[:300] or f"Intuit HTTP {resp.status_code}"
    return HTTPException(status_code=resp.status_code, detail=f"QuickBooks error: {msg}")


def _escape(value: str) -> str:
    return value.replace("'", "\\'")


# ---------------------------------------------------------------------------
# Domain helpers
# ---------------------------------------------------------------------------
def find_or_create_vendor(token: QBOToken, vendor_name: str) -> str:
    query = f"SELECT * FROM Vendor WHERE DisplayName = '{_escape(vendor_name)}'"
    data = _qbo_get("query", token, params={"query": query, "minorversion": "65"})
    vendors = data.get("QueryResponse", {}).get("Vendor", [])
    if vendors:
        return str(vendors[0]["Id"])

    payload = {"DisplayName": vendor_name}
    created = _qbo_post("vendor", token, payload)
    return str(created["Vendor"]["Id"])


def find_account_by_acct_num(token: QBOToken, acct_num: str) -> str:
    """Look up QBO Account by AcctNum (the real GL code like '5400')."""
    query = f"SELECT * FROM Account WHERE AcctNum = '{_escape(str(acct_num))}'"
    data = _qbo_get("query", token, params={"query": query, "minorversion": "65"})
    accounts = data.get("QueryResponse", {}).get("Account", [])
    if not accounts:
        raise HTTPException(
            status_code=422,
            detail=(
                f"QuickBooks Account with AcctNum '{acct_num}' not found. "
                f"Create the account in QBO or map a different GL code."
            ),
        )
    return str(accounts[0]["Id"])


def resolve_gl_code(db: Session, predicted_gl_account_id: int | None) -> str:
    """
    predicted_gl_account_id is the *primary key* of gl_accounts.
    We need the real code (e.g. '5400') that lives in GLAccount.code.
    """
    if predicted_gl_account_id is None:
        raise HTTPException(status_code=422, detail="Line item has no predicted GL account")
    gl = db.query(GLAccount).filter(GLAccount.id == predicted_gl_account_id).first()
    if not gl:
        raise HTTPException(
            status_code=422,
            detail=f"GLAccount id={predicted_gl_account_id} not found in local database",
        )
    if not gl.code:
        raise HTTPException(
            status_code=422,
            detail=f"GLAccount id={predicted_gl_account_id} has no code",
        )
    return str(gl.code)


# ---------------------------------------------------------------------------
# Post Bill
# ---------------------------------------------------------------------------
def post_bill_to_qbo(document_id: int, db: Session) -> dict[str, Any]:
    doc = db.query(Document).filter(Document.id == document_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    bill = db.query(Bill).filter(Bill.document_id == document_id).first()
    if not bill:
        raise HTTPException(status_code=404, detail="No bill associated with this document")

    if bill.status not in ("approved", "posted"):
        raise HTTPException(
            status_code=400,
            detail=f"Bill must be 'approved' (or already 'posted') to post to QBO. Current status: {bill.status}",
        )

    # Idempotency
    if bill.qbo_bill_id:
        return {"qbo_bill_id": bill.qbo_bill_id, "already_posted": True}

    extraction = db.query(Extraction).filter(Extraction.document_id == document_id).first()
    if not extraction:
        raise HTTPException(status_code=422, detail="Document has no extraction data")

    line_items = (
        db.query(ExtractionLineItem)
        .filter(ExtractionLineItem.extraction_id == extraction.id)
        .all()
    )
    if not line_items:
        raise HTTPException(status_code=422, detail="Extraction has no line items")

    token = get_valid_token(db)

    # Vendor
    vendor_name = extraction.vendor_text or "Unknown Vendor"
    if bill.vendor_id:
        v = db.query(Vendor).filter(Vendor.id == bill.vendor_id).first()
        if v and getattr(v, "name", None):
            vendor_name = v.name
    vendor_qbo_id = find_or_create_vendor(token, vendor_name)

    # Resolve each line's real GL code -> QBO Account Id
    qbo_lines = []
    for li in line_items:
        gl_code = resolve_gl_code(db, li.predicted_gl_account_id)  # e.g. "5400"
        qbo_account_id = find_account_by_acct_num(token, gl_code)
        qbo_lines.append({
            "DetailType": "AccountBasedExpenseLineDetail",
            "Amount": float(li.amount or 0),
            "Description": (li.description or "")[:4000],
            "AccountBasedExpenseLineDetail": {
                "AccountRef": {"value": qbo_account_id},
            },
        })

    payload: dict[str, Any] = {
        "VendorRef": {"value": vendor_qbo_id},
        "Line": qbo_lines,
    }
    if extraction.invoice_date:
        payload["TxnDate"] = str(extraction.invoice_date)[:10]
    if extraction.due_date:
        payload["DueDate"] = str(extraction.due_date)[:10]
    if extraction.invoice_number:
        payload["DocNumber"] = str(extraction.invoice_number)[:21]

    result = _qbo_post("bill", token, payload)
    qbo_id = str(result["Bill"]["Id"])

    bill.qbo_bill_id = qbo_id
    bill.status = "posted"
    bill.posted_at = _now()
    db.commit()

    logger.info("Posted bill %s to QBO as Id=%s", bill.id, qbo_id)
    return {"qbo_bill_id": qbo_id, "already_posted": False}
