# Obsidian Hub

Autonomous daily-note daemon that turns an Obsidian vault into the real-time source-of-truth for your day — wired to Google Calendar, Gmail, Google Drive, Granola, Linear, Notion, Git, Pieces, and Ollama. Runs fully local-first in a single Docker container on macOS.

---

## What it does

Every morning the hub scaffolds a dated daily note and populates it automatically. Through the day it keeps sections fresh. In the evening it writes a rollup. On Fridays it generates a weekly review. You never touch the structure — only your free-text areas.

```
Dashboard.md            ← live Dataview overview (Calendar · Inbox · Drive · Tasks · Meetings)
01-Daily/2026-07-14.md  ← auto-sections + your hand-written notes (never clobbered)
Meetings/2026-07-14 Planning.md
Reviews/2026-07-14 Weekly.md
```

---

## Architecture

```
┌─────────────────────────────────────────────────────┐
│  Docker container  (restart: unless-stopped)        │
│                                                     │
│  APScheduler jobs                                   │
│    06:30 IST  morning  → Calendar · Gmail · Tasks   │
│    every 15 min        → Calendar refresh           │
│    every 30 min        → Tasks (Linear / Notion)    │
│    every 90 sec        → Granola poll               │
│    18:30 IST  evening  → Dev Log · Drive · Rollup   │
│    Fri 17:00 IST       → Weekly review              │
│                                                     │
│  FastAPI  /health  /run/{op}  /webhook/linear       │
└──────────────┬──────────────────────────────────────┘
               │  filesystem writes (atomic tmp→replace)
               ▼
        Obsidian Vault (mounted read-write)
```

Two invariants keep automation from ever fighting hand-written text:

1. **Frontmatter is merged, never overwritten.**
2. **Automation only touches managed sections** delimited by HTML-comment markers:

```markdown
## Calendar
<!-- hub:gcal:start -->
- **09:30–12:30** [BRM + RP Planning](https://meet.google.com/...) — attendees…
<!-- hub:gcal:end -->
```

Everything outside the markers is preserved on every re-run. `upsert_section` is idempotent — replacing the block in place, no duplicates.

---

## Integrations

| Source | What lands in the vault | Schedule |
|--------|------------------------|----------|
| **Google Calendar** | Today's events with Meet links + attendees → `## Calendar` in daily note + Dashboard | Every 15 min |
| **Gmail** | Important inbox digest → `## Inbox` in daily note + Dashboard | Morning · on-demand |
| **Google Drive** | Files changed today with links → `## Drive` in daily note + Dashboard | Evening · on-demand |
| **Granola** | Meeting notes + transcript → `## Meetings` + `Meetings/` folder | Polls every 90 sec |
| **Linear** | Assigned issues → `## Tasks` checklist | Every 30 min + webhook |
| **Notion** | Task database pages → `## Tasks` checklist | Every 30 min |
| **Git** | Your commits since midnight → `## Dev Log` | Evening |
| **Pieces OS** | Workstream context → `## Work Summary` (on-device via LTM) | Evening (optional) |
| **Ollama** | Meeting summaries, action extraction, daily rollup, weekly review | Per-event |

Ollama model: `gemma4:e4b` running natively on host (`host.docker.internal:11434`). Everything stays on-device.

---

## Dashboard

`Dashboard.md` is written once and kept live by the daemon. Open it in Obsidian with the **Dataview** plugin enabled:

- **Today's Calendar** — auto-updated every 15 min by the calendar job
- **Inbox** — morning Gmail digest, refreshable on-demand
- **Drive Activity** — files touched today
- **Daily Note link** — Dataview query to today's note
- **Open Tasks** — all incomplete tasks across daily notes
- **Recent Meetings** — last 15 meeting notes from `Meetings/`
- **This Week** — daily notes from the last 7 days
- **Weekly Reviews** — from `Reviews/`

Required Obsidian plugins: **Dataview** (required) · **Tasks** (optional, for due-date filtering).

---

## Daily Note Structure

```markdown
# Tuesday, 14 July 2026

## Focus
[hand-written — never touched by automation]

## Calendar
<!-- hub:gcal:start --> … <!-- hub:gcal:end -->

## Inbox
<!-- hub:gmail:start --> … <!-- hub:gmail:end -->

## Tasks
<!-- hub:tasks:start --> … <!-- hub:tasks:end -->

## Meetings
<!-- hub:meetings:start --> … <!-- hub:meetings:end -->

## Work Summary
<!-- hub:worklog:start --> … <!-- hub:worklog:end -->

## Dev Log
<!-- hub:devlog:start --> … <!-- hub:devlog:end -->

## Drive
<!-- hub:gdrive:start --> … <!-- hub:gdrive:end -->

## Notes
[hand-written]

## Rollup
<!-- hub:rollup:start --> … <!-- hub:rollup:end -->
```

---

## Setup

### 1. Configure

```bash
cp .env.example .env
cp config.example.yaml config.yaml
```

Fill `.env`:
```
VAULT_PATH=/path/to/your/ObsidianVault
CODE_ROOT=/path/to/your/code
LINEAR_API_KEY=lin_api_...      # leave blank to skip
NOTION_TOKEN=ntn_...            # leave blank to skip
```

Edit `config.yaml` to match your vault folder names, timezone, and git repos.

### 2. Google OAuth (one-time)

Enable Gmail API, Google Calendar API, and Google Drive API in [Google Cloud Console](https://console.cloud.google.com/). Create a Desktop OAuth 2.0 client, download `credentials.json`, and save to `~/.config/obsidian-hub/credentials.json`. Then:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python setup_google_auth.py      # opens browser for consent
```

Token is saved to `~/.config/obsidian-hub/token.json` and auto-refreshes.

### 3. Ollama

```bash
ollama list | grep gemma4:e4b   # confirm model is present
```

The container reaches it via `host.docker.internal:11434`. Only `gemma4:e4b` is used.

### 4. Start the daemon

```bash
docker compose up -d --build
curl -s localhost:8000/health           # {"ok":true,"jobs":[...]}
curl -XPOST localhost:8000/run/build_dashboard
curl -XPOST localhost:8000/run/build_daily
curl -XPOST localhost:8000/run/sync_calendar
curl -XPOST localhost:8000/run/sync_gmail
```

Container auto-restarts on reboot via `restart: unless-stopped` + Docker Desktop start-on-login. No launchd / plist needed.

### 5. Obsidian plugins

Install and enable in Obsidian → Settings → Community plugins:
- **Dataview** ← required for Dashboard.md
- **Tasks** ← optional, enables due-date filtering

---

## On-demand operations

```bash
# via HTTP (from host)
curl -XPOST localhost:8000/run/build_daily
curl -XPOST localhost:8000/run/sync_calendar
curl -XPOST localhost:8000/run/sync_gmail
curl -XPOST localhost:8000/run/sync_drive
curl -XPOST localhost:8000/run/sync_meetings
curl -XPOST localhost:8000/run/sync_tasks
curl -XPOST localhost:8000/run/dev_log
curl -XPOST localhost:8000/run/rollup
curl -XPOST localhost:8000/run/weekly_review

# via CLI (activate venv first)
python -m cli build-daily
python -m cli sync-meetings --date 2026-07-14
python -m cli weekly-review
```

---

## Credentials

| Service | How to get | Where |
|---------|-----------|-------|
| **Google** (Gmail · Calendar · Drive) | Cloud Console → OAuth 2.0 Desktop client | `~/.config/obsidian-hub/credentials.json` |
| **Linear** | Settings → API → Personal API keys | `LINEAR_API_KEY` in `.env` |
| **Notion** | notion.so/my-integrations → Internal integration | `NOTION_TOKEN` in `.env` |
| **Granola** | None — reads local cache directly | Auto (`~/Library/Application Support/Granola/cache-v6.json`) |
| **Pieces** | Pieces OS running on host ≥ 12.4.0 | `pieces.enabled: true` in `config.yaml` + `WITH_PIECES=true` in `.env` |

---

## Agentic layer (MCP + Claude Code)

For interactive work on top of the vault, install the **Local REST API** community plugin in Obsidian, then:

```bash
claude mcp add --transport http obsidian https://127.0.0.1:27124/mcp/ \
  --header "Authorization: Bearer <api-key>"
```

Division of labor: **daemon** owns managed sections and runs on a clock; **agent** handles judgment work (querying, drafting, restructuring) in free-text areas. They don't collide.

---

## Extending

- **Webhook** — expose `/webhook/linear` through Cloudflare Tunnel for real-time Linear task updates
- **Write-back** — `Linear.create_issue` turns a `- [ ] ... #task` line into a Linear issue
- **More repos** — add paths under `CODE_ROOT` to `git.repos` in `config.yaml`
- **Pieces** — set `WITH_PIECES=true` + `pieces.enabled: true` and rebuild

---

## Caveats

- Granola cache schema is reverse-engineered (v6). If Granola shifts keys, adjust `hub/sources/granola.py`.
- Google OAuth token auto-refreshes; re-run `setup_google_auth.py` only if the refresh token is revoked.
- The container mounts the credentials directory read-write so the OAuth library can persist token refreshes.
- If the vault syncs across machines, avoid editing managed sections on two machines simultaneously.
