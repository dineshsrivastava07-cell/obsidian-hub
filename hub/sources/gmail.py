"""Gmail source — pulls today's inbox messages from Gmail API v1.

Reads messages for the configured email account (diensh.srivastava@vmart.co.in).
Only metadata is fetched (subject, sender, snippet) — no full message bodies.
Degrades gracefully if credentials are absent.
"""
from __future__ import annotations

import base64
import datetime as dt
import logging
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

log = logging.getLogger("hub.gmail")


@dataclass
class EmailMessage:
    id: str
    thread_id: str
    subject: str
    sender: str
    snippet: str
    date: str       # ISO date string
    labels: list[str] = field(default_factory=list)
    unread: bool = True


class Gmail:
    def __init__(
        self,
        credentials_file: str = "/credentials/credentials.json",
        token_file: str = "/credentials/token.json",
        email: str = "diensh.srivastava@vmart.co.in",
        timezone: str = "Asia/Kolkata",
    ) -> None:
        self.credentials_file = credentials_file
        self.token_file = token_file
        self.email = email
        self.timezone = timezone

    def _service(self):  # type: ignore[return]
        from .google_auth import build_service
        return build_service(
            "gmail", "v1",
            credentials_file=self.credentials_file,
            token_file=self.token_file,
        )

    def messages_for_date(
        self,
        date: dt.date,
        max_results: int = 20,
        important_only: bool = True,
    ) -> list[EmailMessage]:
        """Return inbox messages received on `date`."""
        try:
            svc = self._service()
        except Exception as exc:
            log.warning("Gmail unavailable: %s", exc)
            return []

        # Gmail search query: date filter + inbox
        after_ts = int(dt.datetime.combine(date, dt.time.min,
                                           tzinfo=ZoneInfo(self.timezone)).timestamp())
        before_ts = int(dt.datetime.combine(date, dt.time.max,
                                            tzinfo=ZoneInfo(self.timezone)).timestamp())
        query = f"in:inbox after:{after_ts} before:{before_ts}"
        if important_only:
            query += " is:important"

        try:
            resp = (
                svc.users()
                .messages()
                .list(userId="me", q=query, maxResults=max_results)
                .execute()
            )
        except Exception as exc:
            log.warning("Gmail list error: %s", exc)
            return []

        messages: list[EmailMessage] = []
        for item in resp.get("messages", []):
            try:
                msg = (
                    svc.users()
                    .messages()
                    .get(userId="me", id=item["id"], format="metadata",
                         metadataHeaders=["Subject", "From", "Date"])
                    .execute()
                )
            except Exception as exc:
                log.debug("Gmail message fetch failed %s: %s", item["id"], exc)
                continue

            headers = {h["name"]: h["value"]
                       for h in msg.get("payload", {}).get("headers", [])}
            subject = headers.get("Subject", "(no subject)")
            sender = headers.get("From", "")
            raw_date = headers.get("Date", "")
            try:
                date_str = parsedate_to_datetime(raw_date).date().isoformat()
            except Exception:
                date_str = date.isoformat()

            labels = msg.get("labelIds", [])
            unread = "UNREAD" in labels

            messages.append(EmailMessage(
                id=msg["id"],
                thread_id=msg.get("threadId", ""),
                subject=subject,
                sender=sender,
                snippet=msg.get("snippet", ""),
                date=date_str,
                labels=labels,
                unread=unread,
            ))

        return messages


def render_messages_md(messages: list[EmailMessage], email: str) -> str:
    """Render a list of EmailMessages as a markdown table."""
    if not messages:
        return "_no messages_"
    lines = [f"> Inbox digest for **{email}**\n"]
    for m in messages:
        unread_marker = "**" if m.unread else ""
        subject = m.subject.replace("|", "\\|")
        sender = m.sender.split("<")[0].strip().strip('"') or m.sender
        lines.append(f"- {unread_marker}{subject}{unread_marker}  \n"
                     f"  From: {sender} — _{m.snippet[:120]}_")
    return "\n".join(lines)
