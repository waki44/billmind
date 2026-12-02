"""Gmail ingestion (Week 1, Day 2-3).

POST /ingest/gmail/sync pulls the newest messages that carry attachments,
stores every attachment under uploads/gmail/, and creates one documents row
per attachment (source='gmail', message_id set, status='received').
Classification (Day 4) and extraction (Day 5-7) run later, on these rows.

Sync is idempotent: a (message_id, filename) pair already in the documents
table is skipped, so re-running sync never duplicates a document.
"""
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import gmail_client
from ..config import settings
from ..db import get_db
from ..models import Document

router = APIRouter(prefix="/ingest", tags=["ingest"])


@router.post("/gmail/sync")
def gmail_sync(db: Session = Depends(get_db)):
    try:
        service = gmail_client.build_service()
    except gmail_client.GmailNotConnected as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    message_ids = gmail_client.list_message_ids_with_attachments(
        service, settings.gmail_sync_max_messages
    )

    gmail_dir = Path(settings.upload_dir) / "gmail"
    gmail_dir.mkdir(parents=True, exist_ok=True)

    created, skipped = 0, 0
    for message_id in message_ids:
        for filename, data in gmail_client.fetch_attachments(service, message_id):
            dest = gmail_dir / f"{message_id}_{filename}"
            already = (
                db.query(Document)
                .filter_by(message_id=message_id, file_path=str(dest))
                .first()
            )
            if already is not None:
                skipped += 1
                continue
            dest.write_bytes(data)
            db.add(
                Document(
                    source="gmail",
                    message_id=message_id,
                    file_path=str(dest),
                    status="received",
                )
            )
            created += 1
    db.commit()

    return {
        "messages_checked": len(message_ids),
        "documents_created": created,
        "attachments_skipped_already_synced": skipped,
    }
