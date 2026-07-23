# Architecture — DSR AI Lab + Obsidian Hub

> Last updated: 2026-07-23  
> Node: MacBook Pro M5 (32 GB unified memory)

---

## 1. System Overview

```
╔══════════════════════════════════════════════════════════════════════════════╗
║                         DSR AI Lab — Full Stack                            ║
╠══════════════════════════════════════════════════════════════════════════════╣
║                                                                              ║
║   KNOWLEDGE LAYER                                                            ║
║   ┌─────────────────────────────────────────────────────────────┐           ║
║   │  DSR-Vault (Obsidian)   ~/DSR-Vault/                        │           ║
║   │  PARA structure · 63 indexed nodes · git-tracked            │           ║
║   └─────────────────────────────────────────────────────────────┘           ║
║            ▲ writes                              ▲ reads                     ║
║            │                                      │                          ║
║   SYNC LAYER                              GRAPH LAYER                        ║
║   ┌──────────────────┐              ┌─────────────────────────┐             ║
║   │  obsidian-hub    │              │  vault-graph-api        │             ║
║   │  :8000           │              │  :8088 (FastAPI)        │             ║
║   │                  │──sync-all──▶│                          │             ║
║   │  Google Calendar │              │  pgvector cosine search │             ║
║   │  Gmail           │              │  watchdog live watcher  │             ║
║   │  Drive / Sheets  │              │  nomic-embed-text 768d  │             ║
║   │  Granola/Linear  │              └────────────┬────────────┘             ║
║   │  Ollama daily AI │                           │                           ║
║   └──────────────────┘                    ┌──────┴──────┐                   ║
║                                            │  pgvector   │                   ║
║   AUTOMATION LAYER                         │  :5433      │                   ║
║   ┌──────────────────┐                    └─────────────┘                   ║
║   │  n8n  :5678      │                                                       ║
║   │                  │──GET /hub/context──▶ obsidian-hub OAuth               ║
║   │  6 workflows:    │                                                       ║
║   │  Daily  09:30    │──POST /write_note──▶ DSR-Vault                       ║
║   │  EOD    15:00    │                                                       ║
║   │  Weekly Fri 14   │                                                       ║
║   │  Fortnight 14:30 │                                                       ║
║   │  Monthly  09:30  │                                                       ║
║   │  Auto-Sync 9-16  │                                                       ║
║   └──────────────────┘                                                       ║
║                                                                              ║
║   INTELLIGENCE LAYER                                                         ║
║   ┌─────────────────────────────────────────────────────────────┐           ║
║   │  Claude (T0 Brain) — Sonnet 4.6 via Anthropic OAuth        │           ║
║   │                                                              │           ║
║   │  vault-mcp · graph-mcp · tier-enforcer · dsr-memory        │           ║
║   │  dsr-planner · dsr-agent · dsr-coder · dsr-integrator      │           ║
║   │                                                              │           ║
║   │  intercept.py hard gate                                      │           ║
║   │       │                                                      │           ║
║   │  ┌────▼──────────────────────────────────────┐             │           ║
║   │  │  tier-enforcer  score 1–10                │             │           ║
║   │  │  T1 gemma4:e4b  (score 1-3, ~8s)          │             │           ║
║   │  │  T2 gemma4:26b  (score 4-6, ~90s)         │             │           ║
║   │  │  T3 26b+think   (score 7-8, ~107s)        │             │           ║
║   │  │  T-CLOUD qwen3:480b (score 9-10)          │             │           ║
║   │  └───────────────────────────────────────────┘             │           ║
║   └─────────────────────────────────────────────────────────────┘           ║
║                                                                              ║
╚══════════════════════════════════════════════════════════════════════════════╝
```

---

## 2. Data Flow — Daily Intelligence

```
09:30 IST (weekdays)
     │
     ▼
┌─────────────┐
│  n8n        │
│  Daily      │
│  Briefing   │
└──────┬──────┘
       │ parallel fan-out
       ├──────────────────────────────────────────────────────┐
       │                                                       │
       ▼                                                       ▼
┌─────────────────────┐                             ┌─────────────────────┐
│ GET /hub/context    │                             │ GET /query          │
│ (graph-api :8088)   │                             │ node_type=kpi       │
│                     │                             │ node_type=project   │
│ → POST sync_calendar│                             └──────────┬──────────┘
│   POST sync_gmail   │                                        │
│   (hub :8000)       │                                        │
│                     │                                        │
│ ← calendar: 7 events│                                        │
│ ← gmail: 20 threads │                                        │
└──────────┬──────────┘                                        │
           │                                                    │
           └────────────────────┬───────────────────────────────┘
                                ▼
                    ┌─────────────────────┐
                    │  Compose Prompt     │
                    │  (Code node JS)     │
                    │                     │
                    │  cadence + date +   │
                    │  calendar text +    │
                    │  gmail text +       │
                    │  kpis_at_risk       │
                    └──────────┬──────────┘
                               ▼
                    ┌─────────────────────┐
                    │  LLM Generate       │
                    │  POST Ollama :11434 │
                    │  model: gemma4:e4b  │
                    └──────────┬──────────┘
                               ▼
                    ┌─────────────────────┐
                    │  Write to Vault     │
                    │  POST /write_note   │
                    │  graph-api :8088    │
                    └──────────┬──────────┘
                               ▼
                Briefings/Daily/2026-07-22.md
                (frontmatter + AI content)
```

---

## 3. Auto-Sync Flow (every 30 min, 09:00–15:59 IST weekdays)

```
n8n Auto-Sync Hub workflow
     │
     ▼
POST localhost:8088/hub/sync-all
     │
     ▼
vault-graph-api (sequential)
     │
     ├─▶ POST hub:8000/run/sync_calendar    → hub:gcal:start/end in daily note
     ├─▶ POST hub:8000/run/sync_gmail       → hub:gmail:start/end in daily note
     ├─▶ POST hub:8000/run/sync_drive       → hub:gdrive:start/end + Dashboard
     ├─▶ POST hub:8000/run/sync_vmart_projects → V-Mart IT Projects Dashboard
     ├─▶ POST hub:8000/run/sync_meetings    → Meetings/ folder notes
     ├─▶ POST hub:8000/run/build_daily      → 01-Daily/YYYY-MM-DD.md
     ├─▶ POST hub:8000/run/daily_brief      → hub:dashboard-brief:start/end
     ├─▶ POST hub:8000/run/build_dashboard  → Dashboard.md (full rewrite)
     │
     └─▶ asyncio.create_task(_rebuild_graph())
              │
              └─▶ Re-index changed notes → pgvector upsert
                  UPDATE graph nodes + edges
```

---

## 4. Google OAuth Proxy

```
┌──────────────────────────────────────────────────────────────┐
│  Problem: n8n public API rejects raw OAuth token injection   │
│  Solution: obsidian-hub acts as Google OAuth proxy           │
└──────────────────────────────────────────────────────────────┘

n8n workflow node
  "Hub Context"
  GET http://host.docker.internal:8088/hub/context
       │
       ▼
vault-graph-api /hub/context
       │
       ├─▶ POST hub:8000/run/sync_calendar
       │         │
       │         ▼
       │   obsidian-hub reads ~/.config/obsidian-hub/token.json
       │   → Google Calendar API (dinesh.srivastava@vmart.co.in)
       │   → writes hub:gcal:start/end to 01-Daily/YYYY-MM-DD.md
       │
       ├─▶ POST hub:8000/run/sync_gmail
       │         │
       │         ▼
       │   → Gmail API (dinesh.srivastava@vmart.co.in)
       │   → writes hub:gmail:start/end to daily note
       │
       ├─▶ reads 01-Daily/YYYY-MM-DD.md
       │   regex extract <!-- hub:gcal:start --> ... <!-- hub:gcal:end -->
       │   regex extract <!-- hub:gmail:start --> ... <!-- hub:gmail:end -->
       │
       └─▶ returns { calendar: "...", gmail: "...", kpis_at_risk: [...] }

Google Identity Rule:
  dinesh.srivastava@vmart.co.in  → ALL cadences (Calendar, Gmail, Drive, Sheets)
  dineshsrivastava07@gmail.com   → Claude OAuth + GitHub ONLY
```

---

## 5. Knowledge Graph (vault-graph-api)

```
DSR-Vault/ (mounted read-only at /vault in Docker)
     │
     ▼
┌──────────────────────────────────────────────┐
│  watchdog Observer (live watcher)            │
│  FileSystemEventHandler → asyncio Queue      │
│  debounce 2s → _upsert_note / _delete_note   │
└──────────────┬───────────────────────────────┘
               │
               ▼
┌──────────────────────────────────────────────┐
│  Per-note processing                         │
│  1. Parse YAML frontmatter (type, title, ...) │
│  2. Extract body text (strip frontmatter)    │
│  3. Extract [[wikilinks]] → edges            │
│  4. Truncate to 3000 chars                   │
│  5. POST Ollama nomic-embed-text → 768-dim   │
│  6. Upsert pgvector node row                 │
│  7. Upsert edges table (wikilink graph)      │
└──────────────┬───────────────────────────────┘
               │
               ▼
┌──────────────────────────────────────────────┐
│  PostgreSQL 16 + pgvector (port :5433)       │
│                                              │
│  nodes(id, title, type, frontmatter,         │
│         embedding vector(768), updated_at)   │
│                                              │
│  edges(src_path, dst_path, link_type)        │
└──────────────────────────────────────────────┘
               │
               ▼
┌──────────────────────────────────────────────┐
│  API endpoints                               │
│  GET /semantic-search?q=cloud+data           │
│    → cosine similarity over 768-dim vectors  │
│  GET /query?node_type=kpi&key=status         │
│    → filter by frontmatter JSON              │
│  GET /neighbors/{path}                       │
│    → one-hop wikilink traversal              │
└──────────────────────────────────────────────┘

Current stats: 63 nodes · 10 KPI nodes · live watchdog
```

---

## 6. Claude Tier System — Neural Wiring

```
┌───────────────────────────────────────────────────────────────────┐
│  Claude Code / Claude Desktop (Brain — T0)                       │
│  Model: claude-sonnet-4-6  Auth: Anthropic OAuth (macOS Keychain) │
│  Role: plan · decide · verify · orchestrate                       │
└──────────────────────────┬────────────────────────────────────────┘
                           │  Edit / Write / MultiEdit
                           │
                           ▼
┌───────────────────────────────────────────────────────────────────┐
│  intercept.py  (PreToolUse hook)                                  │
│  Intercepts ALL file-mutation tool calls                          │
│  → Calls tier-enforcer.classify(task, context) → score 1–10      │
└──────────────────────────┬────────────────────────────────────────┘
                           │
          ┌────────────────┼────────────────┬───────────────┐
          ▼                ▼                ▼               ▼
   score 1–3        score 4–6        score 7–8        score 9–10
┌──────────┐    ┌──────────────┐  ┌───────────────┐  ┌──────────────┐
│ T1       │    │ T2           │  │ T3            │  │ T-CLOUD      │
│ gemma4   │    │ gemma4:26b   │  │ gemma4:26b    │  │ qwen3-coder  │
│ :e4b     │    │ always warm  │  │ + <|think|>   │  │ :480b-cloud  │
│ ~3 GB    │    │ ~16 GB       │  │ same weights  │  │ → fallback:  │
│ ~8s      │    │ ~90s         │  │ ~107s         │  │ gemma4:31b   │
└────┬─────┘    └──────┬───────┘  └───────┬───────┘  └──────┬───────┘
     │                 │                   │                  │
     └─────────────────┴───────────────────┴──────────────────┘
                                │
                                ▼
                  Ollama  localhost:11434
                  (/v1/messages compatible)
                                │
                                ▼
              Generated content returned to Brain
              Brain reads file → verifies → tests
                                │
                                ▼
              ~/.dsr-ai-lab/audit.db
              routing_log: ts, tier, model, score,
                           latency_ms, success
                                │
                                ▼
              GET localhost:8088/neural
              → 20-Areas/AI-Engineering/Neural-Wiring.md
                 (live Dataview JS tables in Obsidian)

Today's stats: 271 total · T1: 38 calls (avg 18s) · T2: 14 (avg 90s) · T3: 3 (avg 107s)
```

---

## 7. KPI Graph — FY27

```
99-Meta/Graph-Navigator.md  (central connector)
         │
         ├── KPIs/FY27/
         │     ├── Hybrid-Cloud-Data-Lake.md    [VM9.1  AT-RISK]
         │     ├── ERP-WMS-Infor.md            [VM9.2  on-track]
         │     ├── Cybersecurity-DLP.md        [VM9.3  on-track]
         │     ├── NSO-Store-IT-Activation.md  [VM9.4  AT-RISK]
         │     ├── TMS-Digital-Initiatives.md  [VM9.5  on-track]
         │     ├── Stackbox-WOS.md             [VM9.6  AT-RISK]
         │     ├── TIMA-Legal-Automation.md    [VM9.7  on-track]
         │     ├── SIEM-Security-Monitoring.md [VM9.8  AT-RISK]
         │     ├── VEP-Vendor-Early-Payment.md [VM9.9  on-track]
         │     └── Google-Workspace-Enterprise [VM9.10 on-track]
         │
         ├── 10-Projects/V-Mart/
         │     ├── V-Mart-IT-KPI-FY27.md
         │     ├── V-Mart-IT-Projects-Dashboard.md  ← synced from Google Sheets
         │     └── V-Mart-Strategic-Portfolio-FY27.md
         │
         ├── 20-Areas/
         │     ├── AI-Engineering/Neural-Wiring.md   ← Claude tier live data
         │     ├── AI-Engineering/AI-Systems.md      ← all live systems + endpoints
         │     ├── ML-Research/ML-Research.md        ← ML workstreams
         │     └── Deep-Learning/Deep-Learning.md   ← LLM stack + architecture
         │
         └── Architecture/dsrailab-stack.md  ← self-documenting system map

Graph API query: GET http://localhost:8088/query?node_type=kpi&key=status&value=at-risk
At-risk KPIs now surfaced in every n8n briefing via /hub/context
```

---

## 8. Deployed Services Summary

| Service | Container | Port | Restart | Data |
|---------|-----------|------|---------|------|
| obsidian-hub | obsidian-hub-hub-1 | :8000 | unless-stopped | stateless |
| vault-postgres | vault-postgres | :5433 | unless-stopped | dsrailab_vault_pg_data volume |
| vault-graph-api | vault-graph-api | :8088 | unless-stopped | reads /vault (ro), /audit (ro) |
| n8n | n8n | :5678 | unless-stopped | ~/.n8n/database.sqlite |
| Ollama | host process | :11434 | launchd | model files in ~/.ollama |

## 9. Secrets & Credentials

| Secret | Location | Used by |
|--------|----------|---------|
| Google OAuth | `~/.config/obsidian-hub/credentials.json` + `token.json` | obsidian-hub, /hub/context |
| Postgres password | `~/code/dsrailab/secrets/pg_password.txt` | vault-graph-api |
| n8n API key (JWT) | n8n UI → Settings → API | create_n8n_workflows.py, patch scripts |
| Anthropic OAuth | macOS Keychain `Claude Code-credentials` | Claude Brain (T0) |
| GitHub | `gh` CLI (dineshsrivastava07@gmail.com) | git operations only |

**Identity rule:** `dinesh.srivastava@vmart.co.in` for all Google data cadences. `dineshsrivastava07@gmail.com` for Claude OAuth + GitHub only. Never cross these.

---

## 10. End-to-End Flow Diagram

```
╔══════════════════════════════════════════════════════════════════════════════════════╗
║              DSR AI Lab — End-to-End Automation Flow (IST Window: 09:30–16:00)      ║
╚══════════════════════════════════════════════════════════════════════════════════════╝

  EXTERNAL SOURCES                  SYNC LAYER                    KNOWLEDGE STORE
  ─────────────                  ──────────────                  ───────────────
  Google Calendar ──────────────▶┐
  Gmail           ──────────────▶│  obsidian-hub :8000           DSR-Vault
  Google Drive    ──────────────▶│  (Docker · restart: always)   ~/DSR-Vault/
  Google Sheets   ──────────────▶│                               │
  Granola cache   ──────────────▶│  OAuth: dinesh@vmart.co.in    │  01-Daily/
  Linear / Notion ──────────────▶│                               │  Meetings/
  Git commits     ──────────────▶│  cron jobs (IST):             │  Briefings/
                                  │  09:30 morning scaffold ──────▶│  KPIs/FY27/
  Ollama :11434                   │  15:00 evening rollup  ──────▶│  Dashboard.md
  gemma4:e4b ◀───────────────────│  14:00 Fri weekly      ──────▶│
  (summaries / AI)                │  +30min calendar/gmail        │
                                  └───────────────────────────────┘
                                           │  POST /hub/sync-all
                                           ▼
                                  GRAPH LAYER
                                  ──────────
                                  vault-graph-api :8088
                                  (FastAPI · Docker)
                                  │
                                  │  watchdog → asyncio queue
                                  │  nomic-embed-text 768d
                                  │  pgvector upsert
                                  │
                                  ▼
                                  PostgreSQL+pgvector :5433
                                  nodes(path, type, embedding)
                                  edges(src, dst, wikilink)
                                  65 indexed notes (excl. _meta/)
                                  │
                          ┌───────┴────────────────────────┐
                          │                                │
                          ▼                                ▼
                  GET /hub/context                GET /query?node_type=kpi
                  (calendar+gmail+KPIs JSON)      (at-risk KPIs for briefing)

  AUTOMATION LAYER                                       SCHEDULE (IST)
  ────────────────                                       ──────────────
  n8n :5678
  │
  ├── Daily Briefing ──▶ /hub/context + Ollama ──▶ Briefings/Daily/   09:30 Mon–Fri
  ├── EOD Summary   ──▶ /hub/context + Ollama ──▶ Briefings/EOD/     15:00 Mon–Fri
  ├── Weekly Digest ──▶ /hub/context + Ollama ──▶ Briefings/Weekly/  14:00 Fri
  ├── Fortnightly   ──▶ /hub/context + Ollama ──▶ Briefings/Fortnight 14:30 Fri (alt)
  ├── Monthly       ──▶ /hub/context + Ollama ──▶ Briefings/Monthly/  09:30 1st
  └── Auto-Sync     ──▶ POST /hub/sync-all    ──▶ Dashboard refresh   */30 09–15 M–F

  INTELLIGENCE LAYER (Claude Tier System)
  ───────────────────────────────────────
  Claude Brain T0 (Sonnet 4.6 · Anthropic OAuth)
       │  Edit/Write/MultiEdit
       ▼
  intercept.py (PreToolUse hook)
       │  tier-enforcer.classify() → score 1–10
       │
       ├── score 1–3  ──▶ T1  gemma4:e4b   (on-demand, ~8s)
       ├── score 4–6  ──▶ T2  gemma4:26b   (always warm, ~90s)
       ├── score 7–8  ──▶ T3  gemma4:26b + <|think|>  (~107s)
       └── score 9–10 ──▶ T-CLOUD  qwen3-coder:480b-cloud
                                   → fallback gemma4:31b-cloud
       │
       └──▶ audit.db ──▶ GET :8088/neural ──▶ Neural-Wiring.md (live Dataview)

  MCP SERVERS (Claude Code · Claude Desktop)
  ──────────────────────────────────────────
  vault-mcp    ──  read/write/search vault notes
  graph-mcp    ──  semantic search, graph neighbors, KPI queries
  tier-enforcer──  task scoring, tier health, session start
  dsr-memory   ──  long-term decisions + error fixes across sessions
  dsr-planner  ──  architecture planning, phase decomposition
  dsr-agent    ──  multi-agent orchestration
  dsr-coder    ──  code scaffold, review checklist
  dsr-integrator── E2E verification, QA review, RCA

  CREDENTIAL MAP
  ──────────────
  dinesh.srivastava@vmart.co.in  →  Google OAuth (Calendar/Gmail/Drive/Sheets)
  dineshsrivastava07@gmail.com   →  n8n login · Claude OAuth · GitHub
  Anthropic OAuth                →  macOS Keychain (Claude Code-credentials)
  Postgres                       →  ~/code/dsrailab/secrets/pg_password.txt
```
