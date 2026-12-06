"""Optional shared-password gate via APP_PASSWORD env var.

When APP_PASSWORD is set (non-empty), protected routes require the
header X-App-Password to match (constant-time compare). When unset,
local dev stays open and existing tests keep passing.
"""
from __future__ import annotations

import os
import secrets

from fastapi import Header, HTTPException


def require_app_password(
    x_app_password: str | None = Header(default=None, alias="X-App-Password"),
) -> None:
    expected = os.environ.get("APP_PASSWORD") or ""
    if not expected:
        return  # open mode — no password configured
    if not x_app_password or not secrets.compare_digest(x_app_password, expected):
        raise HTTPException(status_code=401, detail="Password required")