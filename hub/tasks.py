"""Pipeline operations. Pure-ish functions the scheduler and CLI both call.

Each op is idempotent: re-running it refreshes managed sections without
duplicating content or clobbering hand-written text.
"""
from __future__ import annotations

import datetime as dt
import logging
from zoneinfo import ZoneInfo

from .config import Config
from .enrich import Ollama
from .sources import gitlog
from .sources.google_calendar import GoogleCalendar, render_events_md
from .sources.gmail import Gmail, render_messages_md
from .sources.google_drive import GoogleDrive, render_files_md
from .sources.granola import GranolaCache
from .sources.linear import Linear
from .sources.notion import Notion
from .vault import Vault

log = logging.getLogger("hub")


def _today(cfg: Config) -> dt.date:
    return dt.datetime.now(ZoneInfo(cfg.timezone)).date()


def _vault(cfg: Config) -> Vault:
    return Vault(cfg.vault_path)


# --------------------------------------------------------------- daily setup
def build_daily(cfg: Config, date: dt.date | None = None) -> str:
    date = date or _today(cfg)
    v = _vault(cfg)
    rel = v.ensure_daily_note(date, cfg.get("vault.daily_folder", "Daily"))
    ensure_dashboard(cfg)
    sync_tasks(cfg, date)
    log.info("daily note ready: %s", rel)
    return rel


# ---------------------------------------------------------------- dashboard
_DASHBOARD = """---
type: dashboard
tags: [dashboard]
csscalsses: [wide-page]
---
# Command Center

> [!info] Live dashboard — auto-updated by the hub daemon. Requires **Dataview**.

## Today's Calendar
<!-- hub:dashboard-gcal:start -->
_run morning build to populate_
<!-- hub:dashboard-gcal:end -->

## Inbox
<!-- hub:dashboard-gmail:start -->
_run morning build to populate_
<!-- hub:dashboard-gmail:end -->

## Drive Activity
<!-- hub:dashboard-gdrive:start -->
_run evening build to populate_
<!-- hub:dashboard-gdrive:end -->

## Daily Note
```dataview
LIST WITHOUT ID file.link
FROM "{daily}"
WHERE type = "daily" AND file.name = dateformat(date(today), "yyyy-MM-dd")
```

## Open Tasks
```dataview
TASK
FROM "{daily}"
WHERE !completed
SORT file.name DESC
```

## Recent Meetings
```dataview
TABLE WITHOUT ID file.link AS Meeting, dateformat(date, "yyyy-MM-dd") AS Date, attendees AS With
FROM "{meetings}"
WHERE type = "meeting"
SORT date DESC
LIMIT 15
```

## This Week
```dataview
LIST WITHOUT ID file.link
FROM "{daily}"
WHERE type = "daily" AND date >= date(today) - dur(7 days)
SORT date DESC
```

## Weekly Reviews
```dataview
LIST WITHOUT ID file.link
FROM "{reviews}"
SORT file.name DESC
LIMIT 8
```
"""


def render_dashboard(cfg: Config) -> str:
    return _DASHBOARD.format(
        daily=cfg.get("vault.daily_folder", "Daily"),
        meetings=cfg.get("vault.meetings_folder", "Meetings"),
        reviews=cfg.get("vault.reviews_folder", "Reviews"),
    )


def ensure_dashboard(cfg: Config, force: bool = False) -> str:
    """Write the Dataview dashboard. Written once unless force=True, so any
    manual tweaks you make to it are preserved across daemon runs."""
    v = _vault(cfg)
    rel = cfg.get("vault.dashboard", "Dashboard.md")
    if force or not v.path(rel).exists():
        v.write(rel, render_dashboard(cfg))
        log.info("dashboard written: %s", rel)
    return rel


def build_dashboard(cfg: Config, date: dt.date | None = None) -> str:
    """Force-rewrite the dashboard (op entry point for CLI / HTTP)."""
    return ensure_dashboard(cfg, force=True)


# ---------------------------------------------------------------- tasks sync
def sync_tasks(cfg: Config, date: dt.date | None = None) -> None:
    date = date or _today(cfg)
    v = _vault(cfg)
    rel = v.ensure_daily_note(date, cfg.get("vault.daily_folder", "Daily"))
    tasks: list[dict] = []

    if cfg.get("linear.api_key"):
        lin = Linear(cfg.get("linear.api_key"))
        try:
            tasks += lin.my_issues()
        except Exception as e:  # noqa: BLE001 - never let one source break the note
            log.warning("linear pull failed: %s", e)
        finally:
            lin.close()

    for db_id in cfg.get("notion.task_databases", []) or []:
        nz = Notion(cfg.get("notion.token"))
        try:
            for page in nz.query_database(db_id):
                tasks.append(Notion.normalize_page(page))
        except Exception as e:  # noqa: BLE001
            log.warning("notion pull failed for %s: %s", db_id, e)
        finally:
            nz.close()

    # open first, then by due date
    tasks.sort(key=lambda t: (t.get("done", False), t.get("due") or "9999"))
    v.upsert_section(rel, "tasks", Vault.render_tasks(tasks),
                     heading="Tasks", heading_level=2)
    log.info("synced %d tasks", len(tasks))


def apply_task_webhook(cfg: Config, task: dict) -> None:
    """Real-time single-task update from a Linear webhook -> refresh section."""
    # Simplest correct behaviour: re-pull the full task list so ordering and
    # completion stay consistent. Cheap enough for a personal workspace.
    sync_tasks(cfg)


# ------------------------------------------------------------- meetings sync
def sync_meetings(cfg: Config, date: dt.date | None = None) -> int:
    date = date or _today(cfg)
    v = _vault(cfg)
    cache = GranolaCache(cfg.get("granola.cache_file"))
    meetings = cache.meetings_on(date)
    if not meetings:
        return 0

    rel = v.ensure_daily_note(date, cfg.get("vault.daily_folder", "Daily"))
    enrich = None
    if cfg.get("ollama.enabled", True):
        enrich = Ollama(cfg.ollama_base, cfg.ollama_model)

    blocks: list[str] = []
    all_actions: list[dict] = []
    for m in meetings:
        summary = m.notes_md
        if enrich and (m.notes_md or m.transcript):
            try:
                summary = enrich.summarize_meeting(m.title, m.notes_md, m.transcript)
                all_actions += [
                    {**a, "meeting": m.title}
                    for a in enrich.extract_actions(m.title, m.notes_md, m.transcript)
                ]
            except Exception as e:  # noqa: BLE001
                log.warning("enrichment failed for %s: %s", m.title, e)

        people = f" — {', '.join(m.attendees)}" if m.attendees else ""
        blocks.append(f"### {m.title}{people}\n{summary or '_no notes_'}")

        # one durable meeting note per meeting, linked from the daily note
        note_rel = f"{cfg.get('vault.meetings_folder', 'Meetings')}/{date.isoformat()} {_safe(m.title)}.md"
        v.write(note_rel, f"# {m.title}\n\n{m.notes_md}\n")
        v.merge_frontmatter(note_rel, {
            "type": "meeting", "date": date.isoformat(),
            "attendees": m.attendees, "tags": ["meeting"],
        })

    v.upsert_section(rel, "meetings", "\n\n".join(blocks),
                     heading="Meetings", heading_level=2)

    if all_actions:
        lines = [
            f"- [ ] {a['task']}"
            + (f" (@{a['owner']})" if a.get("owner") else "")
            + (f" \U0001F4C5 {a['due']}" if a.get("due") else "")
            + f"  _{a['meeting']}_"
            for a in all_actions
        ]
        v.upsert_section(rel, "meeting-actions", "\n".join(lines),
                         heading="Action Items", heading_level=2)

    if enrich:
        enrich.close()
    log.info("synced %d meetings, %d actions", len(meetings), len(all_actions))
    return len(meetings)


# ----------------------------------------------------------------- dev log
def dev_log(cfg: Config, date: dt.date | None = None) -> None:
    date = date or _today(cfg)
    v = _vault(cfg)
    rel = v.ensure_daily_note(date, cfg.get("vault.daily_folder", "Daily"))
    activity = gitlog.collect(
        cfg.get("git.repos", []) or [],
        since=cfg.get("git.since", "midnight"),
        author=cfg.get("git.author"),
    )
    v.upsert_section(rel, "devlog", gitlog.render_markdown(activity),
                     heading="Dev Log", heading_level=2)


# ------------------------------------------------------- work summary (Pieces)
def work_summary(cfg: Config, date: dt.date | None = None) -> None:
    """Pull the day's workstream from local Pieces LTM, summarise with the
    hub's own local model (keeps it on-device), write the Work Summary section."""
    if not cfg.get("pieces.enabled", False):
        return
    date = date or _today(cfg)
    from .sources.pieces import Pieces  # optional dep, imported only if enabled
    pc = Pieces(cfg.get("pieces.host", "http://host.docker.internal:1000"))
    if not pc.health():
        log.warning("Pieces OS not reachable; skipping work summary")
        return
    ctx = pc.workstream_context(date)
    if not ctx:
        return

    text = ctx
    if cfg.get("ollama.enabled", True):
        enrich = Ollama(cfg.ollama_base, cfg.ollama_model)
        try:
            text = enrich.condense(
                "Condense this raw developer activity log into a terse daily "
                "work summary: projects touched, what changed, open threads. "
                "Bullets, no preamble.", ctx)
        except Exception as e:  # noqa: BLE001
            log.warning("work-summary condense failed: %s", e)
        finally:
            enrich.close()

    v = _vault(cfg)
    rel = v.ensure_daily_note(date, cfg.get("vault.daily_folder", "Daily"))
    v.upsert_section(rel, "worklog", text, heading="Work Summary", heading_level=2)
    log.info("work summary written")


# ----------------------------------------------------------------- rollups
def rollup(cfg: Config, date: dt.date | None = None) -> None:
    if not cfg.get("ollama.enabled", True):
        return
    date = date or _today(cfg)
    v = _vault(cfg)
    rel = v.ensure_daily_note(date, cfg.get("vault.daily_folder", "Daily"))
    enrich = Ollama(cfg.ollama_base, cfg.ollama_model)
    try:
        text = enrich.daily_rollup(v.read(rel))
        v.upsert_section(rel, "rollup", text, heading="Rollup", heading_level=2)
    finally:
        enrich.close()


def weekly_review(cfg: Config, date: dt.date | None = None) -> str:
    date = date or _today(cfg)
    v = _vault(cfg)
    folder = cfg.get("vault.daily_folder", "Daily")
    week = [date - dt.timedelta(days=i) for i in range(7)]
    dailies = "\n\n".join(
        v.read(v.daily_note_rel(d, folder)) for d in reversed(week)
    )
    enrich = Ollama(cfg.ollama_base, cfg.ollama_model)
    try:
        text = enrich.weekly_review(dailies)
    finally:
        enrich.close()
    rel = f"{cfg.get('vault.reviews_folder', 'Reviews')}/{date.isoformat()} Weekly.md"
    v.write(rel, f"# Weekly Review — {date.isoformat()}\n\n{text}\n")
    return rel


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in " -_" else "_" for c in name)[:80].strip()


def _google_cfg(cfg: Config) -> tuple[str, str]:
    """Return (credentials_file, token_file) from config."""
    return (
        cfg.get("google.credentials_file", "/credentials/credentials.json"),
        cfg.get("google.token_file", "/credentials/token.json"),
    )


# ------------------------------------------------------- Google Calendar
def sync_calendar(cfg: Config, date: dt.date | None = None) -> int:
    if not cfg.get("google.calendar.enabled", False):
        return 0
    date = date or _today(cfg)
    creds, token = _google_cfg(cfg)
    cal = GoogleCalendar(
        credentials_file=creds,
        token_file=token,
        calendar_id=cfg.get("google.calendar.calendar_id", "primary"),
        timezone=cfg.timezone,
    )
    events = cal.events_on(date, max_results=cfg.get("google.calendar.max_events", 20))
    if not events:
        return 0
    v = _vault(cfg)
    rel = v.ensure_daily_note(date, cfg.get("vault.daily_folder", "Daily"))
    v.upsert_section(rel, "gcal", render_events_md(events),
                     heading="Calendar", heading_level=2)
    dashboard_rel = cfg.get("vault.dashboard", "Dashboard.md")
    if v.path(dashboard_rel).exists():
        v.upsert_section(dashboard_rel, "dashboard-gcal", render_events_md(events),
                         heading="Today's Calendar", heading_level=2)
    log.info("synced %d calendar events", len(events))
    return len(events)


# ------------------------------------------------------------------ Gmail
def sync_gmail(cfg: Config, date: dt.date | None = None) -> int:
    if not cfg.get("google.gmail.enabled", False):
        return 0
    date = date or _today(cfg)
    creds, token = _google_cfg(cfg)
    email = cfg.get("google.gmail.email", "")
    gm = Gmail(
        credentials_file=creds,
        token_file=token,
        email=email,
        timezone=cfg.timezone,
    )
    messages = gm.messages_for_date(
        date,
        max_results=cfg.get("google.gmail.max_messages", 20),
        important_only=cfg.get("google.gmail.important_only", True),
    )
    if not messages:
        return 0
    v = _vault(cfg)
    rel = v.ensure_daily_note(date, cfg.get("vault.daily_folder", "Daily"))
    v.upsert_section(rel, "gmail", render_messages_md(messages, email),
                     heading="Inbox", heading_level=2)
    dashboard_rel = cfg.get("vault.dashboard", "Dashboard.md")
    if v.path(dashboard_rel).exists():
        v.upsert_section(dashboard_rel, "dashboard-gmail", render_messages_md(messages, email),
                         heading="Inbox", heading_level=2)
    log.info("synced %d emails", len(messages))
    return len(messages)


# ------------------------------------------------------------- Google Drive
def sync_drive(cfg: Config, date: dt.date | None = None) -> int:
    if not cfg.get("google.drive.enabled", False):
        return 0
    date = date or _today(cfg)
    creds, token = _google_cfg(cfg)
    gd = GoogleDrive(
        credentials_file=creds,
        token_file=token,
        timezone=cfg.timezone,
    )
    files = gd.changed_files(date, max_results=cfg.get("google.drive.max_files", 20))
    if not files:
        return 0
    v = _vault(cfg)
    rel = v.ensure_daily_note(date, cfg.get("vault.daily_folder", "Daily"))
    v.upsert_section(rel, "gdrive", render_files_md(files),
                     heading="Drive", heading_level=2)
    dashboard_rel = cfg.get("vault.dashboard", "Dashboard.md")
    if v.path(dashboard_rel).exists():
        v.upsert_section(dashboard_rel, "dashboard-gdrive", render_files_md(files),
                         heading="Drive Activity", heading_level=2)
    log.info("synced %d Drive files", len(files))
    return len(files)
