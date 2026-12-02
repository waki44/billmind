"""One-time Gmail OAuth consent (Week 1, Day 2-3 setup).

Run once, inside the api container (port 8080 is mapped to the host so the
browser on the PC can complete the redirect):

    docker compose exec api python -m app.gmail_auth

It prints a URL — open it in the PC browser, sign in with the mailbox that
receives supplier invoices, approve the read-only access. token.json is
written next to credentials.json and is git-ignored; never commit either.
"""
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

from .config import settings
from .gmail_client import SCOPES


def main() -> None:
    creds_path = Path(settings.gmail_credentials_file)
    if not creds_path.exists():
        raise SystemExit(
            f"{creds_path} not found. Download the OAuth client JSON from "
            "Google Cloud Console (APIs & Services -> Credentials) and save "
            "it as backend/credentials.json first."
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
    # bind_addr 0.0.0.0 so the host-mapped port can reach it from the browser.
    creds = flow.run_local_server(host="0.0.0.0", port=8080, open_browser=False)
    Path(settings.gmail_token_file).write_text(creds.to_json())
    print(f"Gmail connected. Token saved to {settings.gmail_token_file}")


if __name__ == "__main__":
    main()
