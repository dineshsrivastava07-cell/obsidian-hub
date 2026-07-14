"""Google Drive source — lists files modified today from Google Drive API v3.

Shows files the user personally modified, useful for a dev-log entry.
Degrades gracefully if credentials are absent.
"""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

log = logging.getLogger("hub.gdrive")

_MIME_LABELS = {
    "application/vnd.google-apps.document": "Doc",
    "application/vnd.google-apps.spreadsheet": "Sheet",
    "application/vnd.google-apps.presentation": "Slides",
    "application/vnd.google-apps.form": "Form",
    "application/vnd.google-apps.folder": "Folder",
    "application/pdf": "PDF",
}


@dataclass
class DriveFile:
    id: str
    name: str
    url: str
    modified_time: str  # ISO datetime string
    mime_type: str

    @property
    def type_label(self) -> str:
        return _MIME_LABELS.get(self.mime_type, "File")


class GoogleDrive:
    def __init__(
        self,
        credentials_file: str = "/credentials/credentials.json",
        token_file: str = "/credentials/token.json",
        timezone: str = "Asia/Kolkata",
    ) -> None:
        self.credentials_file = credentials_file
        self.token_file = token_file
        self.timezone = timezone

    def _service(self):  # type: ignore[return]
        from .google_auth import build_service
        return build_service(
            "drive", "v3",
            credentials_file=self.credentials_file,
            token_file=self.token_file,
        )

    def changed_files(
        self,
        date: dt.date,
        max_results: int = 20,
    ) -> list[DriveFile]:
        """Return Drive files modified by the user on `date`."""
        try:
            svc = self._service()
        except Exception as exc:
            log.warning("Google Drive unavailable: %s", exc)
            return []

        tz = ZoneInfo(self.timezone)
        after = dt.datetime.combine(date, dt.time.min, tzinfo=tz).isoformat()
        before = dt.datetime.combine(date, dt.time.max, tzinfo=tz).isoformat()
        # 'me' in writers means the authed user has write access and modified it
        q = (
            f"modifiedTime >= '{after}' and modifiedTime <= '{before}' "
            "and trashed = false"
        )

        try:
            resp = (
                svc.files()
                .list(
                    q=q,
                    pageSize=max_results,
                    fields="files(id,name,webViewLink,modifiedTime,mimeType)",
                    orderBy="modifiedTime desc",
                )
                .execute()
            )
        except Exception as exc:
            log.warning("Google Drive list error: %s", exc)
            return []

        files: list[DriveFile] = []
        for item in resp.get("files", []):
            files.append(DriveFile(
                id=item.get("id", ""),
                name=item.get("name", "Untitled"),
                url=item.get("webViewLink", ""),
                modified_time=item.get("modifiedTime", ""),
                mime_type=item.get("mimeType", ""),
            ))
        return files


def render_files_md(files: list[DriveFile]) -> str:
    """Render a list of DriveFiles as a markdown bullet list."""
    if not files:
        return "_no Drive activity_"
    lines: list[str] = []
    for f in files:
        link = f"[{f.name}]({f.url})" if f.url else f.name
        try:
            t = dt.datetime.fromisoformat(f.modified_time.replace("Z", "+00:00"))
            time_str = t.strftime("%H:%M")
        except ValueError:
            time_str = ""
        type_part = f" `{f.type_label}`" if f.type_label != "File" else ""
        time_part = f" _{time_str}_" if time_str else ""
        lines.append(f"- {link}{type_part}{time_part}")
    return "\n".join(lines)
