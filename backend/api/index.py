"""Vercel serverless entrypoint — exposes the FastAPI app.

Vercel's Python runtime imports this file and serves `app` (ASGI).
The real application lives in ../app; make sure it is importable.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.main import app  # noqa: E402,F401
