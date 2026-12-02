"""One-time Gmail OAuth consent (Week 1, Day 2-3 setup).

Run once, inside the api container (port 8080 is mapped to the host so the
browser on the PC can complete the redirect):

    docker compose exec api python -m app.gmail_auth

It prints a URL — open it in the PC browser, sign in with the mailbox that
receives supplier invoices, approve the read-only access. token.json is
written next to credentials.json and is git-ignored; never commit either.

Why not flow.run_local_server()? That helper builds the redirect URI from
the bind host, and inside a container the server must bind 0.0.0.0 for the
published port to reach it — but Google rejects http://0.0.0.0:8080/ as a
redirect URI (Error 400: invalid_request). So this script sets the redirect
URI to the loopback address Google accepts (http://127.0.0.1:8080/) while
binding the capture server on all interfaces.
"""
import wsgiref.simple_server
from pathlib import Path
from urllib.parse import parse_qs

from google_auth_oauthlib.flow import InstalledAppFlow

from .config import settings
from .gmail_client import SCOPES

REDIRECT_URI = "http://127.0.0.1:8080/"


def _capture_code() -> str:
    captured: dict[str, str] = {}

    def app(environ, start_response):
        params = parse_qs(environ.get("QUERY_STRING", ""))
        if "code" in params:
            captured["code"] = params["code"][0]
            start_response("200 OK", [("Content-Type", "text/html")])
            return [b"<h1>Gmail connected. You can close this tab.</h1>"]
        start_response("404 Not Found", [("Content-Type", "text/plain")])
        return [b"waiting for the OAuth redirect..."]

    server = wsgiref.simple_server.make_server("0.0.0.0", 8080, app)
    # Browsers may ask for /favicon.ico first — keep serving until the
    # redirect with the code arrives (a handful of requests at most).
    for _ in range(10):
        server.handle_request()
        if "code" in captured:
            break
    if "code" not in captured:
        raise SystemExit("No authorization code received. Re-run and approve in the browser.")
    return captured["code"]


def main() -> None:
    creds_path = Path(settings.gmail_credentials_file)
    if not creds_path.exists():
        raise SystemExit(
            f"{creds_path} not found. Download the OAuth client JSON from "
            "Google Cloud Console (APIs & Services -> Credentials) and save "
            "it as backend/credentials.json first."
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
    flow.redirect_uri = REDIRECT_URI
    auth_url, _ = flow.authorization_url(access_type="offline", prompt="consent")
    print("Open this URL in your browser and approve access:\n")
    print(auth_url)
    print("\nWaiting for approval...")
    flow.fetch_token(code=_capture_code())
    Path(settings.gmail_token_file).write_text(flow.credentials.to_json())
    print(f"Gmail connected. Token saved to {settings.gmail_token_file}")


if __name__ == "__main__":
    main()
