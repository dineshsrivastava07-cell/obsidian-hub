# CLAUDE.md — implementation brief for this repo

You are driving the setup of **Obsidian Hub** on this machine. Read the README
first for architecture; this file is the operating brief: sequence, constraints,
and the one thing you must validate by hand.

## Where you are

- Machine: **MacBook Pro M5 (Node 2)**, user `dsr-ai-lab`, host
  `Dineshs-MacBook-Pro-M5`, 32 GB. This is where the vault, the Granola cache,
  and Ollama all live — the daemon must run **here**, not on Node 1 (Mac Mini).
- Files were downloaded to: **`/Users/dsr-ai-lab/Downloads/Obsidian Automation`**
  (note the space in the path).

### Step 0 — relocate out of Downloads

The path has a space, which is a nuisance for Docker bind mounts and scripts.
Move the repo to a clean, space-free directory before anything else:

```bash
mkdir -p ~/code
cp -R "/Users/dsr-ai-lab/Downloads/Obsidian Automation" ~/code/obsidian-hub
cd ~/code/obsidian-hub
```

Work from `~/code/obsidian-hub` for the rest of this brief.

## Hard constraints (do not violate)

- **OAuth-only for Claude Code.** No `ANTHROPIC_API_KEY` anywhere in this setup.
  This does **not** apply to third-party keys — Linear and Notion still use
  their own API keys/tokens; those are not Anthropic credentials and are fine.
  Enrichment is local Ollama, so no cloud LLM key is needed at all.
- **No launchd / LaunchAgent / plist** for the daemon. Persistence is the
  container's `restart: unless-stopped` policy plus Docker Desktop's
  start-on-login. Do not add a plist.
- **Docker Desktop is the engine on this machine** (installed locally). Use
  `docker compose`. Make sure Docker Desktop is set to start on login
  (Settings → General) so the container comes back after a reboot.
- **Timezone is IST (Asia/Kolkata).** Already set in `config.example.yaml`;
  keep it. All cron schedules are IST.
- **Ollama runs natively on the host**, not in a container. The daemon reaches
  it via `host.docker.internal:11434`. The **only** local model on this machine
  is **`gemma4:e4b`** (9.6 GB); `config.yaml` is already pinned to it. Do not
  pull or reference any other model.

## Sequence

### 1. Config

```bash
cp .env.example .env
cp config.example.yaml config.yaml
```

Fill `.env`:
- `VAULT_PATH` — absolute host path to the Obsidian vault on this MBP (the
  source-of-truth vault on Node 2).
- `CODE_ROOT` — parent dir of the git repos you want in the dev log
  (e.g. `/Users/dsr-ai-lab/code`).
- `LINEAR_API_KEY`, `NOTION_TOKEN` — leave blank to skip that source; the
  daemon degrades gracefully if a source is absent.

Edit `config.yaml`: set `git.repos` to the container-side paths under `/code`,
adjust `vault.*` folder names to match the vault, and set `ollama.model`.

### 2. Ollama model — confirm, do not change

The only model on this machine is `gemma4:e4b`, and `config.yaml` is already
pinned to it. Just confirm it is present; do not pull anything else:

```bash
ollama list | grep gemma4:e4b     # expect: gemma4:e4b  c6eb396dbd59  9.6 GB
```

It is a small (effective-4B) model, so summaries and rollups come out terse —
fine for a daily log. If JSON action-extraction is ever flaky, that is the
model's ceiling, not a bug; leave the model as-is per the constraint.

### 3. VALIDATE THE GRANOLA PARSE FIRST — before Docker

This is the only part that could not be tested against a real file. The Granola
cache schema (`~/Library/Application Support/Granola/cache-v3.json`,
double-encoded JSON) is **reverse-engineered** and Granola may have shifted
keys. Validate on the host in a throwaway venv, not in a container (faster
iteration):

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# point config at the real cache for this host-side test:
#   granola.cache_file: "/Users/dsr-ai-lab/Library/Application Support/Granola/cache-v3.json"
#   vault.path: "<absolute host vault path>"
# (use a temp config or edit config.yaml, then revert the paths to the
#  container-side /granola and /vault values before docker compose up)

HUB_CONFIG=config.yaml python -m cli sync-meetings
```

Inspect the meeting notes it writes into the vault. If notes/transcripts/
attendees come out empty or wrong, open `hub/sources/granola.py` and adjust
`_find_documents`, `_extract_notes_md`, `_extract_transcript`, and
`_attendees` to match the actual keys in the file. To see the real structure:

```bash
python3 -c "import json,os; p=os.path.expanduser('~/Library/Application Support/Granola/cache-v3.json'); \
o=json.load(open(p)); c=o.get('cache',o); i=json.loads(c) if isinstance(c,str) else c; \
s=i.get('state',i); print(list(s.keys()));"
```

Iterate here until `sync-meetings` produces correct meeting notes. **Then revert
`config.yaml` paths to the container-side `/granola/cache-v3.json` and `/vault`**
(the compose file mounts them there), and deactivate the venv.

### 4. Bring up the daemon

```bash
docker compose up -d --build
curl -s localhost:8000/health          # {"ok":true,"jobs":[...]}
curl -XPOST localhost:8000/run/build_daily
curl -XPOST localhost:8000/run/build_dashboard
curl -XPOST localhost:8000/run/sync_meetings
```

Confirm the daily note gets managed Tasks / Meetings / Action Items / Dev Log /
Rollup sections and that hand-written text outside the `<!-- hub:*:start/end -->`
markers is untouched on re-runs.

### 4a. Pieces work summary (optional)

Pieces feeds the **Work Summary** section from local Pieces OS long-term memory,
summarised on-device by `gemma4:e4b` (nothing goes to Pieces' cloud). Enable it
only if Pieces OS is installed and running here.

- Require **PiecesOS ≥ 12.4.0** (older versions lost Chat/Work Summaries on
  2026-06-05). Confirm it's up: `curl -s http://localhost:1000/.well-known/health`
  should return `ok`.
- In `.env` set `WITH_PIECES=true` (installs the SDK in the image) and in
  `config.yaml` set `pieces.enabled: true`.
- **Validate the LTM query**, same posture as Granola — the Pieces copilot
  method name varies by SDK version. Test on the host first:

  ```bash
  source .venv/bin/activate && pip install pieces_os_client
  python -c "from hub.sources.pieces import Pieces; p=Pieces('http://localhost:1000'); \
  print('health', p.health()); import datetime as dt; \
  print(p.workstream_context(dt.date.today())[:500])"
  ```

  If health is true but the text is empty, open `hub/sources/pieces.py` and pin
  `workstream_context` to the exact copilot call your installed
  `pieces_os_client` exposes (the probe list is a starting point, not a
  guarantee). Then `docker compose build --build-arg WITH_PIECES=true`.
- **Alternative — skip the daemon integration** and use Pieces via MCP in this
  Claude Code session instead: connect the Pieces MCP alongside the Obsidian MCP
  and generate the work summary on demand. Prefer that if the SDK query is
  fiddly; leave `pieces.enabled: false`.

### 4b. Obsidian dashboard (required)

The daemon writes `Dashboard.md` (a live Dataview dashboard: today, open tasks,
recent meetings, this week, weekly reviews). For it to render:

1. Install and enable the **Dataview** community plugin in Obsidian. (Install
   **Tasks** too if you want due-date filtering on the checklist items.)
2. `curl -XPOST localhost:8000/run/build_dashboard` (or it is created on the
   next morning run). It is written once and then left alone, so any manual
   tweaks you make survive daemon runs; re-run `build_dashboard` to force a
   regenerate.
3. Open `Dashboard.md` — the queries evaluate live against the notes the
   automation feeds.

### 5. Real-time Linear (optional)

If wiring the Linear webhook, expose `/webhook/linear` through the existing
Cloudflare Tunnel (no port-forwarding), set `LINEAR_WEBHOOK_SECRET`, and point
the Linear webhook there. Without it, tasks still poll every 30 min.

### 6. Agentic layer (separate from the daemon)

Register the Obsidian Local REST API MCP so this same Claude Code session can
read/write the vault interactively:

```bash
claude mcp add --transport http obsidian https://127.0.0.1:27124/mcp/ \
  --header "Authorization: Bearer <local-rest-api-key>"
```

(Requires the *Local REST API* community plugin enabled in Obsidian; copy its
key from the plugin settings.)

## Division of labor to preserve

- **Daemon** owns marker-delimited managed sections and runs on a clock/webhook.
- **You (agent) + the MCP** handle judgment work — querying, restructuring,
  drafting — and write everything *outside* the managed markers.
- They don't collide because they touch different regions of each note. Keep it
  that way; don't have the agent rewrite managed blocks.

## Definition of done

- `docker compose ps` shows the container up with `restart: unless-stopped`.
- `/health` lists jobs: `morning`, `tasks`, `granola`, `evening`, `weekly`.
- A real Granola meeting appears correctly in today's daily note and as a note
  under `Meetings/`.
- `Dashboard.md` renders with Dataview showing today, open tasks, and recent
  meetings.
- Re-running any `/run/*` op is idempotent and never clobbers hand-written text.
- No plist created; no `ANTHROPIC_API_KEY` set; Ollama (`gemma4:e4b`) reached on
  the host.
