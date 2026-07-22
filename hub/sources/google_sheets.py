from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .google_auth import build_service

log = logging.getLogger("hub.google_sheets")


@dataclass
class SheetData:
    spreadsheet_id: str
    sheet_name: str
    gid: int
    headers: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)


class GoogleSheets:
    def __init__(
        self,
        credentials_file: str = "/credentials/credentials.json",
        token_file: str = "/credentials/token.json",
    ) -> None:
        self.credentials_file = credentials_file
        self.token_file = token_file

    def _svc(self):
        from .google_auth import build_service
        return build_service(
            "sheets", "v4",
            credentials_file=self.credentials_file,
            token_file=self.token_file,
        )

    def read_sheet(self, spreadsheet_id: str, gid: int) -> SheetData | None:
        try:
            svc = self._svc()
        except Exception as exc:
            log.warning("Google Sheets unavailable: %s", exc)
            return None

        try:
            meta = svc.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
        except Exception as exc:
            log.warning("Sheets metadata error for %s: %s", spreadsheet_id, exc)
            return None

        sheet_name: str | None = None
        for s in meta.get("sheets", []):
            props = s.get("properties", {})
            if props.get("sheetId") == gid:
                sheet_name = props.get("title", f"Sheet{gid}")
                break

        if sheet_name is None:
            log.warning("gid=%d not found in spreadsheet %s", gid, spreadsheet_id)
            return None

        try:
            result = svc.spreadsheets().values().get(
                spreadsheetId=spreadsheet_id,
                range=sheet_name,
                valueRenderOption="FORMATTED_VALUE",
            ).execute()
        except Exception as exc:
            log.warning("Sheets values error for %s/%s: %s", spreadsheet_id, sheet_name, exc)
            return None

        values = result.get("values", [])
        if not values:
            return SheetData(spreadsheet_id=spreadsheet_id, sheet_name=sheet_name, gid=gid)

        headers = [str(h).strip() for h in values[0]]
        rows: list[list[str]] = []
        for raw_row in values[1:]:
            padded = [str(c).replace("|", "\\|").replace("\n", " ").strip() for c in raw_row]
            while len(padded) < len(headers):
                padded.append("")
            rows.append(padded[: len(headers)])

        return SheetData(
            spreadsheet_id=spreadsheet_id,
            sheet_name=sheet_name,
            gid=gid,
            headers=headers,
            rows=rows,
        )


def render_sheet_md(data: SheetData, max_rows: int = 100) -> str:
    if not data.headers and not data.rows:
        return "_empty sheet_"
    if not data.headers:
        return "_no header row_"

    def _cell(v: str) -> str:
        return v.replace("|", "\\|").replace("\n", " ").strip()

    lines: list[str] = []
    lines.append("| " + " | ".join(_cell(h) for h in data.headers) + " |")
    lines.append("| " + " | ".join("---" for _ in data.headers) + " |")

    for row in data.rows[:max_rows]:
        lines.append("| " + " | ".join(_cell(v) for v in row) + " |")

    if len(data.rows) > max_rows:
        lines.append(f"_Showing {max_rows} of {len(data.rows)} rows._")

    return "\n".join(lines)
