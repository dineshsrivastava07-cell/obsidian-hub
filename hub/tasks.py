"""Pipeline operations. Pure-ish functions the scheduler and CLI both call.

Each op is idempotent: re-running it refreshes managed sections without
duplicating content or clobbering hand-written text.
"""
from __future__ import annotations

import datetime as dt
import logging
import re as _re
from zoneinfo import ZoneInfo

from .config import Config
from .enrich import Ollama
from .sources import gitlog
from .sources.google_calendar import GoogleCalendar, render_events_md
from .sources.gmail import Gmail, render_messages_md
from .sources.google_drive import GoogleDrive, render_files_md
from .sources.granola import GranolaCache, GranolaAPI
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

## Daily Brief
<!-- hub:dashboard-brief:start -->
_run daily-brief to populate_
<!-- hub:dashboard-brief:end -->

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
    # Try cloud API first (v6+); fall back to local cache if it returns nothing
    api = GranolaAPI(
        supabase_file=cfg.get("granola.supabase_file"),
        token_cache_file=cfg.get("granola.token_cache_file"),
        workspace_id=cfg.get("granola.workspace_id"),
    )
    meetings = api.meetings_on(date)
    if not meetings:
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


_BRIEF_PLACEHOLDERS = frozenset({
    "_none_", "_no commits_", "_syncing…_", "_not yet synced_",
    "_run morning build to populate_", "_run evening build to populate_",
    "_run daily-brief to populate_",
})


def _read_section(v: Vault, rel: str, section_id: str) -> str:
    """Return managed section content, or '' if missing/placeholder."""
    text = v.read(rel)
    start = f"<!-- hub:{section_id}:start -->"
    end = f"<!-- hub:{section_id}:end -->"
    m = _re.compile(_re.escape(start) + r"\n?(.*?)\n?" + _re.escape(end), _re.DOTALL).search(text)
    if not m:
        return ""
    content = m.group(1).strip()
    return "" if content in _BRIEF_PLACEHOLDERS else content


# ---------------------------------------------------------------- daily brief
def daily_brief(cfg: Config, date: dt.date | None = None) -> str:
    """AI-synthesised Daily Brief from Calendar, Gmail, Drive, Tasks, Dev Log."""
    date = date or _today(cfg)
    v = _vault(cfg)
    rel = v.ensure_daily_note(date, cfg.get("vault.daily_folder", "Daily"))

    parts: list[str] = []
    cal = _read_section(v, rel, "gcal")
    if cal:
        parts.append(f"CALENDAR (today's meetings):\n{cal}")
    gmail = _read_section(v, rel, "gmail")
    if gmail:
        parts.append(f"INBOX (priority emails):\n{gmail}")
    drive = _read_section(v, rel, "gdrive")
    if drive:
        parts.append(f"DRIVE (files changed today):\n{drive}")
    task_text = _read_section(v, rel, "tasks")
    if task_text:
        parts.append(f"TASKS & PROJECTS:\n{task_text}")
    devlog = _read_section(v, rel, "devlog")
    if devlog:
        parts.append(f"DEVELOPMENT (git commits):\n{devlog}")

    if not parts:
        brief = "_no data yet — run sync_calendar, sync_gmail, sync_drive first_"
    elif cfg.get("ollama.enabled", True):
        enrich = Ollama(cfg.ollama_base, cfg.ollama_model)
        try:
            brief = enrich.daily_brief("\n\n".join(parts))
        except Exception as e:  # noqa: BLE001
            log.warning("daily_brief enrichment failed: %s", e)
            brief = "\n\n".join(f"**{p.split(chr(10))[0]}**\n" + "\n".join(p.split(chr(10))[1:]) for p in parts)
        finally:
            enrich.close()
    else:
        brief = "\n\n".join(f"**{p.split(chr(10))[0]}**\n" + "\n".join(p.split(chr(10))[1:]) for p in parts)

    v.upsert_section(rel, "daily-brief", brief, heading="Daily Brief", heading_level=2)
    dashboard_rel = cfg.get("vault.dashboard", "Dashboard.md")
    if v.path(dashboard_rel).exists():
        v.upsert_section(dashboard_rel, "dashboard-brief", brief,
                         heading="Daily Brief", heading_level=2)
    log.info("daily brief written")
    return rel


# ------------------------------------------------------- DSR AI Lab sync
def sync_dsr_lab(cfg: Config) -> int:
    """Sync DSR AI Lab model inventory from Ollama into vault model notes.

    Creates/updates one note per installed model under
    10-Projects/DSR-AI-Lab/Models/ with type:model frontmatter so the
    DSR-AI-Lab-Hub Dataview dashboard has live data.
    Returns count of models synced.
    """
    from .sources.ollama import OllamaModels

    base_url = cfg.get("ollama.base_url", "http://host.docker.internal:11434")
    node = cfg.get("dsr_lab.node", "Node-2-MBP-M5")
    models_folder = cfg.get("dsr_lab.models_folder", "10-Projects/DSR-AI-Lab/Models")

    client = OllamaModels(base_url)
    models = client.list_models()
    if not models:
        log.warning("sync_dsr_lab: no models returned from Ollama")
        return 0

    v = _vault(cfg)
    for m in models:
        safe_name = m["name"].replace(":", "-").replace("/", "-")
        rel = f"{models_folder}/{safe_name}.md"
        body = (
            f"# {m['name']}\n\n"
            f"Local model on **{node}**.\n\n"
            f"| Field | Value |\n"
            f"|-------|-------|\n"
            f"| Size | {m['size_gb']} GB |\n"
            f"| Family | {m['family']} |\n"
            f"| Role | {m['role']} |\n"
        )
        if not v.path(rel).exists():
            v.write(rel, body)
        v.merge_frontmatter(rel, {
            "type": "model",
            "name": m["name"],
            "node": node,
            "size": f"{m['size_gb']} GB",
            "role": m["role"],
            "family": m["family"],
            "tags": ["model", "ollama"],
        })
    log.info("sync_dsr_lab: synced %d models", len(models))
    return len(models)


# --------------------------------------------------------- Decisions sync
def sync_decisions(cfg: Config) -> int:
    """Sync decisions from dsr-memory SQLite DB into vault decision notes.

    Reads rows with category='decision' from the long_term.db (mounted
    read-only at memory.db_path) and writes one note per decision under
    99-Decisions/ with type:decision frontmatter so the Decisions Dataview
    dashboard has live data.
    Returns count of decisions synced.
    """
    import sqlite3
    from pathlib import Path as _Path

    db_path = cfg.get("memory.db_path", "")
    if not db_path:
        log.info("sync_decisions: memory.db_path not configured, skipping")
        return 0

    if not _Path(db_path).exists():
        log.warning("sync_decisions: DB not found at %s", db_path)
        return 0

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        rows = conn.execute(
            "SELECT key, value, project, tags, created_at FROM memories "
            "WHERE category='decision' ORDER BY created_at DESC"
        ).fetchall()
        conn.close()
    except Exception as exc:
        log.warning("sync_decisions: DB query failed: %s", exc)
        return 0

    if not rows:
        log.info("sync_decisions: no decision entries in DB")
        return 0

    v = _vault(cfg)
    decisions_folder = cfg.get("memory.decisions_folder", "99-Decisions")
    for key, value, project, tags, created_at in rows:
        safe = "".join(
            c if c.isalnum() or c in " -_" else "_" for c in key
        )[:60].strip()
        date_str = (created_at or "")[:10] or "unknown"
        rel = f"{decisions_folder}/{date_str}-{safe}.md"
        if not v.path(rel).exists():
            body = f"# {key.replace('_', ' ').title()}\n\n{value}\n"
            v.write(rel, body)
            v.merge_frontmatter(rel, {
                "type": "decision",
                "domain": project or "general",
                "project": project or "",
                "status": "accepted",
                "date": date_str,
                "tags": ["decision"] + (
                    [t.strip() for t in tags.split(",") if t.strip()] if tags else []
                ),
            })
    log.info("sync_decisions: synced %d decisions", len(rows))
    return len(rows)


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
    v = _vault(cfg)
    rel = v.ensure_daily_note(date, cfg.get("vault.daily_folder", "Daily"))
    if not messages:
        v.upsert_section(rel, "gmail", "_no messages today_",
                         heading="Inbox", heading_level=2)
        return 0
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
    v = _vault(cfg)
    rel = v.ensure_daily_note(date, cfg.get("vault.daily_folder", "Daily"))
    if not files:
        v.upsert_section(rel, "gdrive", "_no Drive activity today_",
                         heading="Drive", heading_level=2)
        return 0
    v.upsert_section(rel, "gdrive", render_files_md(files),
                     heading="Drive", heading_level=2)
    dashboard_rel = cfg.get("vault.dashboard", "Dashboard.md")
    if v.path(dashboard_rel).exists():
        v.upsert_section(dashboard_rel, "dashboard-gdrive", render_files_md(files),
                         heading="Drive Activity", heading_level=2)
    log.info("synced %d Drive files", len(files))
    return len(files)


# --------------------------------------------------------- V-Mart IT Projects
_VMART_PROJECTS_NOTE = "10-Projects/V-Mart/V-Mart-IT-Projects.md"
_VMART_DASHBOARD_NOTE = "10-Projects/V-Mart/V-Mart-IT-Projects-Dashboard.md"

_VMART_PROJECTS_SCAFFOLD = """---
type: project
tags: [vmart, it-projects, sheets]
---

# V-Mart IT Projects

> Auto-synced from Google Sheets every hour. Do not edit sections between `hub:` markers.

<!-- hub:vmart-meta:start -->
_not yet synced_
<!-- hub:vmart-meta:end -->
"""

_VMART_DASHBOARD_SCAFFOLD = """---
type: dashboard
tags: [vmart, it-projects, dashboard]
---

# V-Mart IT Projects — Dashboard

> Live view synced from Google Sheets every hour. Last sync shown below.

<!-- hub:vmart-meta:start -->
_not yet synced_
<!-- hub:vmart-meta:end -->
"""


def sync_vmart_projects(cfg: Config) -> int:
    """Sync V-Mart IT project data from configured Google Sheets into vault.

    Reads each spreadsheet tab listed under google.sheets.vmart_projects,
    renders it as a markdown table, and upserts a section per sheet into
    both the data note and the standalone dashboard note.
    Returns total rows synced across all sheets.
    """
    if not cfg.get("google.sheets.enabled", False):
        log.info("sync_vmart_projects: sheets not enabled, skipping")
        return 0

    sheet_entries = cfg.get("google.sheets.vmart_projects", []) or []
    if not sheet_entries:
        log.warning("sync_vmart_projects: no sheets configured")
        return 0

    from .sources.google_sheets import GoogleSheets, render_sheet_md

    creds, token = _google_cfg(cfg)
    gs = GoogleSheets(credentials_file=creds, token_file=token)
    v = _vault(cfg)

    # Ensure both notes exist before upserting sections
    if not v.path(_VMART_PROJECTS_NOTE).exists():
        v.write(_VMART_PROJECTS_NOTE, _VMART_PROJECTS_SCAFFOLD)
    if not v.path(_VMART_DASHBOARD_NOTE).exists():
        v.write(_VMART_DASHBOARD_NOTE, _VMART_DASHBOARD_SCAFFOLD)

    total_rows = 0
    synced: list[str] = []

    for entry in sheet_entries:
        sid = str(entry.get("id", "")).strip()
        gid = int(entry.get("gid", 0))
        if not sid:
            continue

        data = gs.read_sheet(sid, gid)
        if data is None:
            log.warning("sync_vmart_projects: could not read id=%s gid=%d", sid, gid)
            continue

        section_id = f"vmart-gid-{gid}"
        sheet_url = f"https://docs.google.com/spreadsheets/d/{sid}/edit#gid={gid}"
        table_md = render_sheet_md(data)
        content = f"[↗ Open sheet]({sheet_url})\n\n{table_md}"
        heading = data.sheet_name or f"Sheet (gid={gid})"

        v.upsert_section(_VMART_PROJECTS_NOTE, section_id, content,
                         heading=heading, heading_level=2)
        v.upsert_section(_VMART_DASHBOARD_NOTE, section_id, content,
                         heading=heading, heading_level=2)

        total_rows += len(data.rows)
        synced.append(f"{heading} ({len(data.rows)} rows)")

    ts = dt.datetime.now(ZoneInfo(cfg.timezone)).strftime("%Y-%m-%d %H:%M IST")
    meta = f"_Last synced: {ts} — {len(synced)} sheet(s), {total_rows} rows_"
    if synced:
        meta += "\n\n" + "\n".join(f"- {s}" for s in synced)
    v.upsert_section(_VMART_PROJECTS_NOTE, "vmart-meta", meta,
                     heading="Sync Status", heading_level=2)
    v.upsert_section(_VMART_DASHBOARD_NOTE, "vmart-meta", meta,
                     heading="Sync Status", heading_level=2)

    log.info("sync_vmart_projects: %d sheet(s), %d rows", len(synced), total_rows)
    return total_rows
