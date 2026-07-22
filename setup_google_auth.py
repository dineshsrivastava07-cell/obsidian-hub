"""One-time Google OAuth2 setup.

Run this ONCE on the host (not in Docker) to obtain a token.json:

    python setup_google_auth.py

Prerequisites:
1. Go to https://console.cloud.google.com/
2. Create a project (or select an existing one)
3. Enable these APIs:
     - Gmail API
     - Google Calendar API
     - Google Drive API
4. Create an OAuth 2.0 Client ID:
     - Application type: Desktop app
     - Download the JSON → save as ~/.config/obsidian-hub/credentials.json
5. Run this script — a browser window opens for consent
6. token.json is written to ~/.config/obsidian-hub/token.json

The Docker container mounts ~/.config/obsidian-hub as /credentials (read-only)
and reads both files from there. The token auto-refreshes; re-run this script
only if the refresh token is revoked.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
]

CREDS_DIR = Path.home() / ".config" / "obsidian-hub"
CREDENTIALS_FILE = CREDS_DIR / "credentials.json"
TOKEN_FILE = CREDS_DIR / "token.json"


def main() -> None:
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
    except ImportError:
        print("ERROR: google-auth-oauthlib not installed.")
        print("Run: pip install google-auth-oauthlib google-api-python-client")
        sys.exit(1)

    if not CREDENTIALS_FILE.exists():
        print(f"ERROR: credentials.json not found at {CREDENTIALS_FILE}")
        print(
            "\nSteps:\n"
            "1. https://console.cloud.google.com/ → your project\n"
            "2. APIs & Services → Credentials → Create OAuth 2.0 Client ID\n"
            "3. Application type: Desktop app → Download JSON\n"
            f"4. Save it to: {CREDENTIALS_FILE}\n"
            "5. Re-run this script."
        )
        sys.exit(1)

    creds = None
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            print("Refreshing existing token...")
            creds.refresh(Request())
        else:
            print("Opening browser for Google consent...")
            flow = InstalledAppFlow.from_client_secrets_file(
                str(CREDENTIALS_FILE), SCOPES
            )
            creds = flow.run_local_server(port=0)

        CREDS_DIR.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(creds.to_json())
        print(f"\n✓ Token saved to {TOKEN_FILE}")
    else:
        print(f"✓ Token at {TOKEN_FILE} is already valid.")

    # Quick sanity check
    try:
        from googleapiclient.discovery import build
        svc = build("calendar", "v3", credentials=creds)
        result = svc.calendarList().list(maxResults=1).execute()
        name = result.get("items", [{}])[0].get("summary", "?")
        print(f"✓ Calendar API reachable — first calendar: {name}")
    except Exception as exc:
        print(f"⚠  Calendar API check failed: {exc}")

    print("\nSetup complete. You can now run: docker compose up -d --build")


if __name__ == "__main__":
    main()
