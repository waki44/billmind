"""Small text helpers shared across the app."""
import re


def normalise_name(name: str) -> str:
    """Lowercase, punctuation-stripped form — the key vendor matching runs on."""
    return re.sub(r"[^a-z0-9 ]", "", name.lower()).strip()
