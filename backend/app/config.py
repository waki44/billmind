"""Application settings. Values come from the environment / .env file."""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Local dev default is SQLite so the project runs with zero setup;
    # Docker Compose overrides this with the Postgres URL.
    database_url: str = "sqlite:///./billmind.db"

    # Week 2: a document at or above this composite confidence auto-drafts its
    # bill; below it, the document goes to the human review queue.
    # Calibrated against the benchmark set — not a number to guess.
    auto_post_threshold: float = 0.85

    upload_dir: str = "uploads"

    # Week 1 (Day 2-3) — Gmail OAuth. Both files are git-ignored; the token
    # is created by the one-time `python -m app.gmail_auth` consent step.
    # The token lives under uploads/ on purpose: under Docker that is a
    # named volume (always writable), while the bind-mounted code folder
    # may be read-only depending on where the project sits on the host.
    gmail_credentials_file: str = "credentials.json"
    gmail_token_file: str = "uploads/token.json"
    # Week 2 (Day 8-9) — vision LLM stage (Gemini). Empty key = stage off.
    gemini_api_key: str = ""
    vision_model: str = "gemini-3.5-flash-lite"
    gmail_sync_max_messages: int = 50


settings = Settings()
