"""Shared Google OAuth2 helper.

Credentials setup (one-time, on the host):
    python setup_google_auth.py

That writes ~/.config/obsidian-hub/token.json. The compose file mounts
~/.config/obsidian-hub → /credentials (read-only), so the container can
reuse the token without a browser.

Scopes (all readonly — this integration only reads, never writes):
    Gmail, Calendar, Drive
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
]


def get_credentials(
    credentials_file: str = "/credentials/credentials.json",
    token_file: str = "/credentials/token.json",
) -> Any:
    """Return valid google.oauth2.credentials.Credentials, refreshing if needed.

    Raises FileNotFoundError if credentials_file is absent (run setup first).
    Raises RuntimeError if token is missing and no browser is available (container).
    """
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds_path = Path(credentials_file)
    token_path = Path(token_file)

    if not creds_path.exists():
        raise FileNotFoundError(
            f"Google credentials not found at {credentials_file}. "
            "Run: python setup_google_auth.py"
        )

    creds: Credentials | None = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            token_path.write_text(creds.to_json())
        else:
            raise RuntimeError(
                f"Google token missing or invalid at {token_file}. "
                "Run setup_google_auth.py on the host to obtain a fresh token."
            )

    return creds


def build_service(service_name: str, version: str, **kwargs: Any) -> Any:
    """Build a Google API service using stored credentials."""
    from googleapiclient.discovery import build  # type: ignore[import]

    creds = get_credentials(
        credentials_file=kwargs.pop("credentials_file", "/credentials/credentials.json"),
        token_file=kwargs.pop("token_file", "/credentials/token.json"),
    )
    return build(service_name, version, credentials=creds, **kwargs)
