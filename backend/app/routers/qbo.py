from fastapi import APIRouter, Depends, Query
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ..db import get_db
from ..qbo import build_connect_url, exchange_code_for_tokens

router = APIRouter(prefix="/qbo", tags=["quickbooks"])


@router.get("/connect")
def qbo_connect():
    """Redirect the user to Intuit's authorization page."""
    url = build_connect_url()
    return RedirectResponse(url)


@router.get("/callback")
def qbo_callback(
    code: str = Query(...),
    state: str = Query(...),
    realmId: str = Query(..., alias="realmId"),
    db: Session = Depends(get_db),
):
    """OAuth callback — exchange code, store tokens."""
    exchange_code_for_tokens(code, state, realmId, db)
    return {
        "status": "connected",
        "realm_id": realmId,
        "message": "QuickBooks Online connected successfully. You can close this window.",
    }
