"""Password gate + upload validation.

APP_PASSWORD unset = open mode (existing suite unchanged). Set = protected
routes need the X-App-Password header; /health stays public. Uploads are
PDF/image only, max 10 MB, streamed with a hard cap.
"""
import io
import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_billmind.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture
def client_open(monkeypatch):
    monkeypatch.delenv("APP_PASSWORD", raising=False)
    init_db()
    return TestClient(app)


@pytest.fixture
def client_locked(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "secret-test-pw")
    init_db()
    return TestClient(app)


def test_health_always_open(client_locked):
    r = client_locked.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_no_header_401(client_locked):
    r = client_locked.get("/documents")
    assert r.status_code == 401
    assert r.json()["detail"] == "Password required"


def test_wrong_header_401(client_locked):
    r = client_locked.get("/documents", headers={"X-App-Password": "nope"})
    assert r.status_code == 401


def test_correct_header_200(client_locked):
    r = client_locked.get("/documents", headers={"X-App-Password": "secret-test-pw"})
    assert r.status_code == 200


def test_gl_accounts_also_protected(client_locked):
    assert client_locked.get("/gl-accounts").status_code == 401
    r = client_locked.get("/gl-accounts", headers={"X-App-Password": "secret-test-pw"})
    assert r.status_code == 200


def test_open_mode_no_password_needed(client_open):
    r = client_open.get("/documents")
    assert r.status_code == 200


def test_upload_exe_422(client_open):
    files = {"file": ("malware.exe", io.BytesIO(b"MZ"), "application/octet-stream")}
    r = client_open.post("/documents/upload", files=files)
    assert r.status_code == 422
    assert "PDF or image" in r.json()["detail"]


def test_upload_too_large_413(client_open):
    big = io.BytesIO(b"x" * (10 * 1024 * 1024 + 1))
    files = {"file": ("huge.pdf", big, "application/pdf")}
    r = client_open.post("/documents/upload", files=files)
    assert r.status_code == 413
    assert "too large" in r.json()["detail"].lower()


def test_upload_pdf_still_works(client_open):
    files = {"file": ("ok_invoice.pdf", io.BytesIO(b"%PDF-fake"), "application/pdf")}
    r = client_open.post("/documents/upload", files=files)
    assert r.status_code == 201