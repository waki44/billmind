"""Day 2-3 Gmail sync tests — a fake Gmail service stands in for Google.

What is proven here: sync stores attachments and creates documents rows,
re-running sync dedupes instead of duplicating, and a missing token is an
honest 503 (never a fake success). The real OAuth consent is exercised by
hand on the builder's PC — it needs a browser and a human.
"""
import base64
import os
import sys
from pathlib import Path

os.environ["DATABASE_URL"] = "sqlite:///./test_billmind.db"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import gmail_client, models  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.main import app  # noqa: E402


class _Exec:
    def __init__(self, payload):
        self._payload = payload

    def execute(self):
        return self._payload


class FakeGmailService:
    """Minimal stand-in for the Gmail API surface gmail_client uses.

    ``suffix`` makes the message IDs unique per test run: sync dedupes on
    (message_id, filename), and the shared test DB persists between runs
    on the builder's PC, so fixed IDs would make the first sync of a
    re-run create nothing.
    """

    def __init__(self, suffix=""):
        self._messages = {
            f"msg1{suffix}": {
                "payload": {
                    "parts": [
                        {
                            "filename": "invoice-101.pdf",
                            "body": {"attachmentId": "att1"},
                        }
                    ]
                }
            },
            f"msg2{suffix}": {
                "payload": {
                    "parts": [
                        {"filename": "po-55.pdf", "body": {"attachmentId": "att2"}},
                        {"filename": "notes.txt", "body": {"attachmentId": "att3"}},
                    ]
                }
            },
        }
        self._attachments = {
            "att1": b"%PDF-1.4 invoice",
            "att2": b"%PDF-1.4 po",
            "att3": b"hello",
        }

    def users(self):
        return self

    def messages(self):
        return self

    def list(self, userId, q, maxResults):
        assert q == "has:attachment"
        return _Exec({"messages": [{"id": mid} for mid in self._messages]})

    def get(self, userId, id):
        return _Exec(self._messages[id])

    def attachments(self):
        return self

    def get_attachment(self, userId, messageId, id):
        data = base64.urlsafe_b64encode(self._attachments[id]).decode()
        return _Exec({"data": data})


# The real client calls .attachments().get(...); route it to get_attachment.
FakeGmailService.get = FakeGmailService.get  # messages().get stays as-is


def _fake_service(monkeypatch, suffix=""):
    fake = FakeGmailService(suffix=suffix)

    class _Attachments:
        def get(self, userId, messageId, id):
            return fake.get_attachment(userId, messageId, id)

    fake.attachments = lambda: _Attachments()
    monkeypatch.setattr(gmail_client, "build_service", lambda: fake)
    return fake


@pytest.fixture(scope="module", autouse=True)
def _db():
    # Shares test_billmind.db with test_smoke.py (one global engine); the
    # smoke module owns file cleanup — deleting it here would leave the
    # pooled connections pointing at a dead inode.
    init_db()
    yield


def test_sync_creates_documents_and_dedupes(tmp_path, monkeypatch):
    import uuid

    from app.config import settings

    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    # Unique message IDs per run — the shared test DB persists between
    # runs, and sync dedupes on (message_id, filename), so fixed IDs
    # would make a re-run's first sync create nothing. (Deleting the old
    # rows instead breaks FK constraints on PostgreSQL.)
    suffix = "-" + uuid.uuid4().hex[:8]
    msg_ids = [f"msg1{suffix}", f"msg2{suffix}"]
    _fake_service(monkeypatch, suffix=suffix)

    with TestClient(app) as client:
        r = client.post("/ingest/gmail/sync")
        assert r.status_code == 200
        body = r.json()
        assert body["messages_checked"] == 2
        assert body["documents_created"] == 3
        assert body["attachments_skipped_already_synced"] == 0

        # Second run: everything already synced — no duplicates.
        r = client.post("/ingest/gmail/sync")
        body = r.json()
        assert body["documents_created"] == 0
        assert body["attachments_skipped_already_synced"] == 3

    db = SessionLocal()
    try:
        # Scope to this run's messages — the shared test DB may hold
        # gmail documents from other runs/tests.
        docs = (
            db.query(models.Document)
            .filter(models.Document.message_id.in_(msg_ids))
            .all()
        )
        assert len(docs) == 3
        assert {d.message_id for d in docs} == set(msg_ids)
        assert all(d.status == "received" for d in docs)
        for d in docs:
            assert Path(d.file_path).exists()
    finally:
        db.close()


def test_sync_without_token_is_honest_503(monkeypatch):
    def _raise():
        raise gmail_client.GmailNotConnected("run the one-time auth step")

    monkeypatch.setattr(gmail_client, "build_service", _raise)
    with TestClient(app) as client:
        r = client.post("/ingest/gmail/sync")
    assert r.status_code == 503
    assert "auth" in r.json()["detail"]
