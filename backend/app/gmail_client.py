"""Gmail API plumbing (Week 1, Day 2-3) — boilerplate, not judgment.

Everything here is mechanical: load OAuth credentials, build the Gmail
service, list messages that carry attachments, download attachment bytes.
The judgment layer (what a document IS, whether to trust it) lives in
app/pipeline/ and is the builder's own work.

One-time setup: run `python -m app.gmail_auth` once to create token.json
from credentials.json (see README). After that, this module refreshes the
access token silently.

Scope is read-only on purpose: BillMind never sends, deletes or labels
mail. Least privilege.
"""
import base64
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from .config import settings

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]


class GmailNotConnected(RuntimeError):
    """Raised when token.json is missing/unusable — the API turns this into
    an honest 503 that names the one-time auth step, instead of pretending."""


def load_credentials() -> Credentials:
    token_path = Path(settings.gmail_token_file)
    if not token_path.exists():
        raise GmailNotConnected(
            "Gmail is not connected yet. Run the one-time auth step: "
            "docker compose exec api python -m app.gmail_auth"
        )
    creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token_path.write_text(creds.to_json())
    if not creds.valid:
        raise GmailNotConnected(
            "Stored Gmail token is no longer valid. Re-run: "
            "docker compose exec api python -m app.gmail_auth"
        )
    return creds


def build_service():
    return build("gmail", "v1", credentials=load_credentials(), cache_discovery=False)


def list_message_ids_with_attachments(service, max_results: int) -> list[str]:
    """Newest-first ids of messages that have at least one attachment."""
    resp = (
        service.users()
        .messages()
        .list(userId="me", q="has:attachment", maxResults=max_results)
        .execute()
    )
    return [m["id"] for m in resp.get("messages", [])]


def fetch_attachments(service, message_id: str) -> list[tuple[str, bytes]]:
    """Return [(filename, bytes), ...] for every attachment on a message."""
    msg = service.users().messages().get(userId="me", id=message_id).execute()
    out: list[tuple[str, bytes]] = []

    def walk(part: dict) -> None:
        filename = part.get("filename")
        body = part.get("body", {})
        if filename and body.get("attachmentId"):
            att = (
                service.users()
                .messages()
                .attachments()
                .get(userId="me", messageId=message_id, id=body["attachmentId"])
                .execute()
            )
            out.append((filename, base64.urlsafe_b64decode(att["data"])))
        for child in part.get("parts", []) or []:
            walk(child)

    walk(msg.get("payload", {}))
    return out
