"""
Tests for QuickBooks Online integration (fully mocked — no network).
Uses its own db session so it does not depend on a missing conftest fixture.
"""
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import (
    Base,
    Bill,
    Document,
    Extraction,
    ExtractionLineItem,
    GLAccount,
    QBOToken,
)
from app.qbo import (
    _oauth_states,
    build_connect_url,
    exchange_code_for_tokens,
    get_valid_token,
    post_bill_to_qbo,
    resolve_gl_code,
)


# ---------------------------------------------------------------------------
# Local test DB (in-memory)
# ---------------------------------------------------------------------------
@pytest.fixture()
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def _make_token(**kwargs):
    t = QBOToken(
        id=1,
        realm_id="1234567890",
        access_token="access-abc",
        refresh_token="refresh-xyz",
        access_token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    for k, v in kwargs.items():
        setattr(t, k, v)
    return t


# ---------------------------------------------------------------------------
# OAuth
# ---------------------------------------------------------------------------
def test_build_connect_url_contains_required_params():
    url = build_connect_url()
    assert "appcenter.intuit.com/connect/oauth2" in url
    assert "scope=com.intuit.quickbooks.accounting" in url
    assert "response_type=code" in url
    assert "state=" in url


def test_exchange_code_success(db):
    state = "teststate123"
    _oauth_states[state] = datetime.now(timezone.utc)

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "access_token": "new-access",
        "refresh_token": "new-refresh",
        "expires_in": 3600,
        "x_refresh_token_expires_in": 8640000,
    }

    with patch("httpx.Client") as mock_client:
        mock_client.return_value.__enter__.return_value.post.return_value = mock_resp
        token = exchange_code_for_tokens("authcode", state, "999888777", db)

    assert token.access_token == "new-access"
    assert token.refresh_token == "new-refresh"
    assert token.realm_id == "999888777"
    assert state not in _oauth_states


def test_exchange_invalid_state_raises(db):
    with pytest.raises(Exception) as exc:
        exchange_code_for_tokens("code", "badstate", "1", db)
    assert exc.value.status_code == 400


# ---------------------------------------------------------------------------
# Token refresh
# ---------------------------------------------------------------------------
def test_refresh_on_expiry(db):
    expired = _make_token(
        access_token_expires_at=datetime.now(timezone.utc) - timedelta(minutes=1)
    )
    db.add(expired)
    db.commit()

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "access_token": "refreshed-access",
        "refresh_token": "rotated-refresh",
        "expires_in": 3600,
    }

    with patch("httpx.Client") as mock_client:
        mock_client.return_value.__enter__.return_value.post.return_value = mock_resp
        token = get_valid_token(db)

    assert token.access_token == "refreshed-access"
    assert token.refresh_token == "rotated-refresh"


# ---------------------------------------------------------------------------
# GL code resolution (the important fix)
# ---------------------------------------------------------------------------
def test_resolve_gl_code(db):
    gl = GLAccount(id=3, code="5400", name="Equipment & Hardware")
    db.add(gl)
    db.commit()

    code = resolve_gl_code(db, 3)
    assert code == "5400"


def test_resolve_gl_code_missing_raises(db):
    with pytest.raises(Exception) as exc:
        resolve_gl_code(db, 999)
    assert exc.value.status_code == 422


# ---------------------------------------------------------------------------
# Idempotent re-post
# ---------------------------------------------------------------------------
def test_idempotent_repost(db):
    doc = Document(
        id=10,
        source="upload",
        file_path="/tmp/inv.pdf",
        status="approved",
    )
    bill = Bill(
        id=5,
        document_id=10,
        status="posted",
        qbo_bill_id="QB-999",
    )
    db.add_all([doc, bill])
    db.commit()

    result = post_bill_to_qbo(10, db)
    assert result["qbo_bill_id"] == "QB-999"
    assert result["already_posted"] is True


# ---------------------------------------------------------------------------
# Intuit 400 -> clean HTTPException
# ---------------------------------------------------------------------------
def test_intuit_400_maps_cleanly(db):
    doc = Document(
        id=11,
        source="upload",
        file_path="/tmp/inv2.pdf",
        status="approved",
    )
    bill = Bill(id=6, document_id=11, status="approved")
    extraction = Extraction(
        id=20,
        document_id=11,
        stage_used="text",
        vendor_text="Test Vendor",
        invoice_number="INV-1",
        invoice_date=date(2025, 1, 1),
    )
    gl = GLAccount(id=1, code="5000", name="Office Supplies")
    line = ExtractionLineItem(
        id=30,
        extraction_id=20,
        description="Widget",
        amount=50.0,
        predicted_gl_account_id=1,
    )
    token = _make_token()
    db.add_all([doc, bill, extraction, gl, line, token])
    db.commit()

    with patch("app.qbo.get_valid_token", return_value=token), \
         patch("app.qbo.find_or_create_vendor", return_value="1"), \
         patch("app.qbo.find_account_by_acct_num", return_value="7"), \
         patch("app.qbo._qbo_post") as mock_post:

        mock_resp = MagicMock()
        mock_resp.status_code = 400
        mock_resp.json.return_value = {
            "Fault": {
                "Error": [{"Message": "Duplicate Document Number Error"}]
            }
        }
        mock_resp.text = "error"
        from app.qbo import _intuit_error
        mock_post.side_effect = _intuit_error(mock_resp)

        with pytest.raises(Exception) as exc:
            post_bill_to_qbo(11, db)

        assert exc.value.status_code == 400
        assert "Duplicate Document Number" in str(exc.value.detail)
