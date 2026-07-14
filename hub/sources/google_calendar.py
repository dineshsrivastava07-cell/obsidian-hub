"""Google Calendar source — reads today's events from Google Calendar API v3.

Requires google-api-python-client and a valid token (see google_auth.py).
Degrades gracefully: if credentials are absent or the API errors, returns [].
"""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

log = logging.getLogger("hub.gcal")


@dataclass
class CalendarEvent:
    id: str
    title: str
    start: str          # ISO datetime or date string
    end: str
    attendees: list[str] = field(default_factory=list)
    description: str = ""
    location: str = ""
    meet_url: str = ""  # Google Meet link, if any
    all_day: bool = False


def _parse_dt(entry: dict, tz: str) -> str:
    """Return ISO string from a Calendar dateTime or date entry."""
    if "dateTime" in entry:
        return entry["dateTime"]
    # all-day event
    return entry.get("date", "")


class GoogleCalendar:
    def __init__(
        self,
        credentials_file: str = "/credentials/credentials.json",
        token_file: str = "/credentials/token.json",
        calendar_id: str = "primary",
        timezone: str = "Asia/Kolkata",
    ) -> None:
        self.credentials_file = credentials_file
        self.token_file = token_file
        self.calendar_id = calendar_id
        self.timezone = timezone

    def _service(self):  # type: ignore[return]
        from .google_auth import build_service
        return build_service(
            "calendar", "v3",
            credentials_file=self.credentials_file,
            token_file=self.token_file,
        )

    def events_on(self, date: dt.date, max_results: int = 20) -> list[CalendarEvent]:
        """Return all calendar events on `date` (IST by default)."""
        try:
            svc = self._service()
        except Exception as exc:
            log.warning("Google Calendar unavailable: %s", exc)
            return []

        tz = ZoneInfo(self.timezone)
        day_start = dt.datetime.combine(date, dt.time.min, tzinfo=tz).isoformat()
        day_end = dt.datetime.combine(date, dt.time.max, tzinfo=tz).isoformat()

        try:
            resp = (
                svc.events()
                .list(
                    calendarId=self.calendar_id,
                    timeMin=day_start,
                    timeMax=day_end,
                    maxResults=max_results,
                    singleEvents=True,
                    orderBy="startTime",
                )
                .execute()
            )
        except Exception as exc:
            log.warning("Google Calendar list error: %s", exc)
            return []

        events: list[CalendarEvent] = []
        for item in resp.get("items", []):
            start_entry = item.get("start", {})
            end_entry = item.get("end", {})
            all_day = "date" in start_entry and "dateTime" not in start_entry

            attendees = [
                a.get("displayName") or a.get("email", "")
                for a in item.get("attendees", [])
                if not a.get("self")   # exclude yourself from the list
            ]

            # Google Meet link lives in conferenceData
            meet_url = ""
            conf = item.get("conferenceData") or {}
            for ep in conf.get("entryPoints", []):
                if ep.get("entryPointType") == "video":
                    meet_url = ep.get("uri", "")
                    break

            events.append(CalendarEvent(
                id=item.get("id", ""),
                title=item.get("summary", "Untitled"),
                start=_parse_dt(start_entry, self.timezone),
                end=_parse_dt(end_entry, self.timezone),
                attendees=[a for a in attendees if a],
                description=item.get("description") or "",
                location=item.get("location") or "",
                meet_url=meet_url,
                all_day=all_day,
            ))

        return events


def render_events_md(events: list[CalendarEvent]) -> str:
    """Render a list of CalendarEvents as a markdown bullet list."""
    if not events:
        return "_no events_"
    lines: list[str] = []
    for e in events:
        # Format time
        if e.all_day:
            time_str = "All day"
        else:
            try:
                t = dt.datetime.fromisoformat(e.start)
                time_str = t.strftime("%H:%M")
                t2 = dt.datetime.fromisoformat(e.end)
                time_str += f"–{t2.strftime('%H:%M')}"
            except ValueError:
                time_str = e.start

        title = f"[{e.title}]({e.meet_url})" if e.meet_url else e.title
        with_part = f" — {', '.join(e.attendees)}" if e.attendees else ""
        loc_part = f" 📍 {e.location}" if e.location else ""
        lines.append(f"- **{time_str}** {title}{with_part}{loc_part}")
    return "\n".join(lines)
