"""
graph-api: typed knowledge graph over DSR-Vault (Obsidian).

Endpoints:
  POST /rebuild                        full re-parse → nodes/edges/embeddings
  POST /write_note                     create/overwrite a vault note (for n8n)
  POST /append_note                    append to a vault note (for n8n)
  GET  /query?node_type=&key=&value=   filter nodes by type + frontmatter
  GET  /neighbors/{node_id}            one-hop graph neighbors
  GET  /semantic-search?q=&limit=      pgvector cosine search
  GET  /health                         liveness + live-watcher status

Live watcher: watchdog Observer watches VAULT_PATH for .md changes and
incrementally upserts/deletes nodes without a full rebuild (debounced 2 s).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import asyncpg
import httpx
import yaml
from datetime import date, datetime


class _DateEncoder(json.JSONEncoder):
    """Coerce YAML-parsed date/datetime objects to ISO strings."""
    def default(self, obj):
        if isinstance(obj, (date, datetime)):
            return obj.isoformat()
        return super().default(obj)
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
DATABASE_URL = os.environ["DATABASE_URL"]
VAULT_PATH = Path(os.environ.get("VAULT_PATH", "/vault"))
EMBEDDING_ENDPOINT = os.environ.get(
    "EMBEDDING_ENDPOINT", "http://host.docker.internal:11434"
)
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "nomic-embed-text")

log = logging.getLogger("graph-api")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# ---------------------------------------------------------------------------
# DB schema
# ---------------------------------------------------------------------------
DDL = """
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS nodes (
    id          TEXT PRIMARY KEY,
    type        TEXT NOT NULL,
    path        TEXT NOT NULL,
    title       TEXT,
    frontmatter JSONB,
    body        TEXT,
    embedding   VECTOR(768)
);

CREATE TABLE IF NOT EXISTS edges (
    src      TEXT NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    dst      TEXT NOT NULL,
    relation TEXT NOT NULL DEFAULT 'links_to',
    PRIMARY KEY (src, dst, relation)
);

CREATE INDEX IF NOT EXISTS idx_nodes_type        ON nodes(type);
CREATE INDEX IF NOT EXISTS idx_nodes_frontmatter ON nodes USING GIN (frontmatter);
CREATE INDEX IF NOT EXISTS idx_embed_cosine      ON nodes
    USING ivfflat (embedding vector_cosine_ops) WITH (lists = 50);
"""

FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n", re.DOTALL)
WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)")

# Vault top-level folders excluded from indexing — scaffolding, inbox, archive,
# binaries, and Obsidian internals should not pollute semantic search results.
_EXCLUDE_PREFIXES: frozenset[str] = frozenset([
    "_meta", "_attachments", ".obsidian",
    "00-inbox", "00-Inbox",
    "90-archive", "90-Archive",
])

def _is_excluded(path: Path) -> bool:
    """Return True if path falls under any excluded top-level folder."""
    try:
        parts = path.relative_to(VAULT_PATH).parts
        return bool(parts) and parts[0] in _EXCLUDE_PREFIXES
    except ValueError:
        return False

pool: Optional[asyncpg.Pool] = None

# ---------------------------------------------------------------------------
# Live-watcher state (shared between watcher thread and async loop)
# ---------------------------------------------------------------------------
_watcher_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
_watcher_status: dict[str, Any] = {"running": False, "last_event": None, "pending": 0}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
async def get_pool() -> asyncpg.Pool:
    global pool
    if pool is None:
        pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5)
        async with pool.acquire() as conn:
            await conn.execute(DDL)
    return pool


async def embed(text: str) -> list[float]:
    prompt = (text or "empty note").strip()[:3000] or "empty note"
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(
            f"{EMBEDDING_ENDPOINT}/api/embeddings",
            json={"model": EMBEDDING_MODEL, "prompt": prompt},
        )
        resp.raise_for_status()
        vec = resp.json()["embedding"]
        if not vec:
            raise ValueError("Ollama returned empty embedding vector")
        return vec


def parse_note(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8", errors="ignore")
    frontmatter: dict = {}
    m = FRONTMATTER_RE.match(raw)
    body = raw
    if m:
        try:
            frontmatter = yaml.safe_load(m.group(1)) or {}
        except yaml.YAMLError:
            frontmatter = {}
        body = raw[m.end():]
    links = list(dict.fromkeys(WIKILINK_RE.findall(body)))
    return {
        "id": str(path.relative_to(VAULT_PATH)),
        "type": frontmatter.get("type", "note"),
        "path": str(path),
        "title": frontmatter.get("title") or path.stem,
        "frontmatter": frontmatter,
        "body": body,
        "links": links,
    }


def _safe_vault_path(relative: str) -> Path:
    target = (VAULT_PATH / relative).resolve()
    if not str(target).startswith(str(VAULT_PATH.resolve())):
        raise ValueError("path escapes vault root")
    return target


# ---------------------------------------------------------------------------
# Incremental upsert / delete for live watcher
# ---------------------------------------------------------------------------
async def _upsert_note(abs_path: str) -> None:
    p = Path(abs_path)
    if not p.exists() or not p.suffix == ".md":
        return
    try:
        note = parse_note(p)
        vec = await embed(note["body"])
        db = await get_pool()
        async with db.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """INSERT INTO nodes (id, type, path, title, frontmatter, body, embedding)
                       VALUES ($1,$2,$3,$4,$5::jsonb,$6,$7::vector)
                       ON CONFLICT (id) DO UPDATE SET
                         type=EXCLUDED.type, path=EXCLUDED.path, title=EXCLUDED.title,
                         frontmatter=EXCLUDED.frontmatter, body=EXCLUDED.body,
                         embedding=EXCLUDED.embedding""",
                    note["id"], note["type"], note["path"], note["title"],
                    json.dumps(note["frontmatter"], cls=_DateEncoder), note["body"], str(vec),
                )
                # refresh outbound edges for this note
                await conn.execute("DELETE FROM edges WHERE src = $1", note["id"])
                rows = await conn.fetch("SELECT id FROM nodes")
                by_id = {r["id"] for r in rows}
                for link_title in note["links"]:
                    # match by stem
                    candidates = [nid for nid in by_id if Path(nid).stem == link_title]
                    for dst in candidates:
                        await conn.execute(
                            "INSERT INTO edges (src,dst,relation) VALUES ($1,$2,'links_to') ON CONFLICT DO NOTHING",
                            note["id"], dst,
                        )
        _watcher_status["last_event"] = f"upsert:{note['id']}"
        log.info("live upsert: %s", note["id"])
    except Exception as exc:
        log.warning("live upsert failed %s: %s", abs_path, exc)


async def _delete_note(abs_path: str) -> None:
    try:
        node_id = str(Path(abs_path).relative_to(VAULT_PATH))
        db = await get_pool()
        async with db.acquire() as conn:
            await conn.execute("DELETE FROM nodes WHERE id=$1", node_id)
        _watcher_status["last_event"] = f"delete:{node_id}"
        log.info("live delete: %s", node_id)
    except Exception as exc:
        log.warning("live delete failed %s: %s", abs_path, exc)


# ---------------------------------------------------------------------------
# Watchdog bridge — thread → asyncio queue
# ---------------------------------------------------------------------------
class _VaultHandler(FileSystemEventHandler):
    def __init__(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue) -> None:
        self._loop = loop
        self._queue = queue

    def _push(self, kind: str, path: str) -> None:
        if path.endswith(".md") and not _is_excluded(Path(path)):
            asyncio.run_coroutine_threadsafe(self._queue.put((kind, path)), self._loop)

    def on_created(self, event):  # noqa: D401
        if not event.is_directory:
            self._push("upsert", event.src_path)

    def on_modified(self, event):
        if not event.is_directory:
            self._push("upsert", event.src_path)

    def on_deleted(self, event):
        if not event.is_directory:
            self._push("delete", event.src_path)

    def on_moved(self, event):
        if not event.is_directory:
            self._push("delete", event.src_path)
            self._push("upsert", event.dest_path)


# ---------------------------------------------------------------------------
# Background async task: debounced queue consumer (2 s window)
# ---------------------------------------------------------------------------
async def _watch_loop() -> None:
    _watcher_status["running"] = True
    # debounce: coalesce rapid edits within 2 s per file
    pending: dict[str, str] = {}  # path → kind
    DEBOUNCE = 2.0

    while True:
        try:
            kind, path = await asyncio.wait_for(_watcher_queue.get(), timeout=DEBOUNCE)
            pending[path] = kind
            _watcher_status["pending"] = len(pending)
        except asyncio.TimeoutError:
            if pending:
                snapshot, pending = pending, {}
                _watcher_status["pending"] = 0
                for path, kind in snapshot.items():
                    if kind == "upsert":
                        await _upsert_note(path)
                    else:
                        await _delete_note(path)
        except asyncio.CancelledError:
            break


# ---------------------------------------------------------------------------
# FastAPI lifespan: start pool + watchdog on boot, clean up on shutdown
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(application: FastAPI):
    # boot
    await get_pool()
    loop = asyncio.get_event_loop()
    handler = _VaultHandler(loop, _watcher_queue)
    observer = Observer()
    observer.schedule(handler, str(VAULT_PATH), recursive=True)
    observer.start()
    log.info("vault watcher started on %s", VAULT_PATH)
    watch_task = asyncio.create_task(_watch_loop())

    yield  # app runs

    # shutdown
    watch_task.cancel()
    observer.stop()
    observer.join()
    if pool:
        await pool.close()
    log.info("graph-api shut down cleanly")


app = FastAPI(title="vault-graph-api", lifespan=lifespan)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@app.post("/rebuild")
async def rebuild():
    """Full re-parse of every .md in the vault → nodes + edges + embeddings."""
    notes = [parse_note(f) for f in VAULT_PATH.rglob("*.md") if not _is_excluded(f)]
    p = await get_pool()
    async with p.acquire() as conn:
        async with conn.transaction():
            await conn.execute("TRUNCATE edges")
            await conn.execute("TRUNCATE nodes CASCADE")
            for note in notes:
                vec = await embed(note["body"])
                await conn.execute(
                    """INSERT INTO nodes (id, type, path, title, frontmatter, body, embedding)
                       VALUES ($1,$2,$3,$4,$5::jsonb,$6,$7::vector)""",
                    note["id"], note["type"], note["path"], note["title"],
                    json.dumps(note["frontmatter"], cls=_DateEncoder), note["body"], str(vec),
                )
            by_title: dict[str, str] = {n["title"]: n["id"] for n in notes}
            for note in notes:
                for link_title in note["links"]:
                    dst = by_title.get(link_title)
                    if dst:
                        await conn.execute(
                            "INSERT INTO edges (src,dst,relation) VALUES ($1,$2,'links_to') ON CONFLICT DO NOTHING",
                            note["id"], dst,
                        )
    log.info("rebuild complete: %d notes", len(notes))
    return {"nodes": len(notes)}


@app.post("/write_note")
async def write_note(request: Request, relative_path: str, overwrite: bool = False, content: Optional[str] = None):
    """Create or overwrite a vault note. Used by n8n workflows to write briefings.
    Content can be supplied as a query param or as the plain-text request body."""
    if content is None:
        content = (await request.body()).decode("utf-8")
    target = _safe_vault_path(relative_path)
    if target.exists() and not overwrite:
        return JSONResponse(
            status_code=409,
            content={"error": f"exists (pass overwrite=true to replace): {relative_path}"},
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    # queue live upsert so graph stays in sync without a full rebuild
    await _watcher_queue.put(("upsert", str(target)))
    return {"written": relative_path, "bytes": len(content)}


@app.post("/append_note")
async def append_note(relative_path: str, content: str):
    """Append content to a vault note, creating it if missing."""
    target = _safe_vault_path(relative_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as f:
        f.write(("\n" if target.exists() else "") + content)
    await _watcher_queue.put(("upsert", str(target)))
    return {"appended": relative_path, "bytes": len(content)}


@app.get("/query")
async def query(
    node_type: Optional[str] = None,
    key: Optional[str] = None,
    value: Optional[str] = None,
):
    p = await get_pool()
    clauses, args = [], []
    if node_type:
        args.append(node_type)
        clauses.append(f"type = ${len(args)}")
    if key and value:
        args.append(key)
        args.append(value)
        clauses.append(f"frontmatter ->> ${len(args)-1} = ${len(args)}")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = await p.fetch(
        f"SELECT id, type, title, frontmatter FROM nodes {where} ORDER BY title", *args
    )
    return [dict(r) | {"frontmatter": json.loads(r["frontmatter"])} for r in rows]


@app.get("/neighbors/{node_id:path}")
async def neighbors(node_id: str):
    p = await get_pool()
    rows = await p.fetch(
        """SELECT n.id, n.type, n.title, e.relation, 'out' AS direction
           FROM edges e JOIN nodes n ON n.id = e.dst WHERE e.src = $1
           UNION ALL
           SELECT n.id, n.type, n.title, e.relation, 'in' AS direction
           FROM edges e JOIN nodes n ON n.id = e.src WHERE e.dst = $1""",
        node_id,
    )
    return [dict(r) for r in rows]


@app.get("/semantic-search")
async def semantic_search(q: str = Query(...), limit: int = 10):
    p = await get_pool()
    vec = await embed(q)
    rows = await p.fetch(
        """SELECT id, type, title, 1 - (embedding <=> $1::vector) AS score
           FROM nodes ORDER BY embedding <=> $1::vector LIMIT $2""",
        str(vec), limit,
    )
    return [dict(r) for r in rows]


HUB_URL = os.environ.get("HUB_URL", "http://host.docker.internal:8000")


@app.get("/hub/context")
async def hub_context():
    """
    Trigger obsidian-hub calendar + gmail sync, then return today's context
    (calendar events, inbox digest, at-risk KPIs) as structured JSON for n8n workflows.
    This lets n8n get Google data without needing its own OAuth credentials.
    """
    import datetime
    today = datetime.datetime.now().strftime("%Y-%m-%d")

    # Trigger hub syncs (fire-and-forget style — hub writes to vault)
    results: dict = {"synced": [], "errors": []}
    for op in ("sync_calendar", "sync_gmail"):
        try:
            async with httpx.AsyncClient(timeout=30) as c:
                r = await c.post(f"{HUB_URL}/run/{op}")
                results["synced"].append(op)
        except Exception as exc:
            results["errors"].append(f"{op}: {exc}")

    # Read today's daily note from vault (hub writes calendar/gmail there)
    import re as _re
    daily_note = ""
    for candidate in [
        VAULT_PATH / "01-Daily" / f"{today}.md",
        VAULT_PATH / "01-Daily" / today[:4] / f"{today}.md",
    ]:
        if candidate.exists():
            daily_note = candidate.read_text(encoding="utf-8", errors="ignore")
            break

    # Also pull at-risk KPIs from graph
    kpis: list = []
    try:
        p = await get_pool()
        rows = await p.fetch(
            "SELECT id, title, frontmatter FROM nodes WHERE type='kpi' "
            "AND frontmatter->>'status' IN ('at-risk','off-track') ORDER BY title"
        )
        kpis = [{"id": r["id"], "title": r["title"],
                 "frontmatter": json.loads(r["frontmatter"])} for r in rows]
    except Exception:
        pass

    # Extract calendar section — hub uses <!-- hub:gcal:start/end --> markers
    cal_section = ""
    m = _re.search(r"<!-- hub:gcal:start -->(.*?)<!-- hub:gcal:end -->",
                   daily_note, _re.DOTALL)
    if m:
        cal_section = m.group(1).strip()

    gmail_section = ""
    m = _re.search(r"<!-- hub:gmail:start -->(.*?)<!-- hub:gmail:end -->",
                   daily_note, _re.DOTALL)
    if m:
        gmail_section = m.group(1).strip()

    return {
        "date": today,
        "calendar": cal_section or "(calendar sync pending — check hub)",
        "gmail": gmail_section or "(gmail sync pending — check hub)",
        "kpis_at_risk": kpis,
        "sync": results,
    }


@app.post("/hub/sync-all")
async def hub_sync_all():
    """
    Full hub sync: calendar → gmail → drive → vmart_projects → meetings →
    build_daily → daily_brief → build_dashboard.
    Called by the auto-sync n8n workflow every 30 min during work hours.
    """
    ops = [
        "sync_calendar", "sync_gmail", "sync_drive",
        "sync_vmart_projects", "sync_meetings",
        "build_daily", "daily_brief", "build_dashboard",
    ]
    results: dict[str, str] = {}
    async with httpx.AsyncClient(timeout=60) as c:
        for op in ops:
            try:
                r = await c.post(f"{HUB_URL}/run/{op}")
                results[op] = "ok"
            except Exception as exc:
                results[op] = f"error: {exc}"
    # Rebuild graph after vault changes
    asyncio.create_task(_rebuild_graph())
    return {"synced": results}


async def _rebuild_graph():
    """Trigger incremental rebuild after hub writes new vault content."""
    await asyncio.sleep(3)  # let hub finish writing
    try:
        await _build_graph()
    except Exception:
        pass


@app.get("/neural")
async def neural_activity():
    """
    Return Claude tier-system activity from audit.db — tier routing decisions,
    model usage, latency stats. Powers the Neural Wiring note in the vault.
    """
    import sqlite3
    audit_path = os.environ.get("AUDIT_DB_PATH", os.path.expanduser("~/.dsr-ai-lab/audit.db"))
    if not os.path.exists(audit_path):
        return {"error": "audit.db not found", "entries": []}

    conn = sqlite3.connect(audit_path)
    conn.row_factory = sqlite3.Row
    try:
        # Last 50 routing decisions
        rows = conn.execute(
            "SELECT ts, session_id, tool_name, file_path, classify_score, "
            "tier, model, thinking, latency_ms, success, error_msg "
            "FROM routing_log ORDER BY id DESC LIMIT 50"
        ).fetchall()

        # 24h tier distribution
        tier_dist = conn.execute(
            "SELECT tier, model, COUNT(*) as cnt, AVG(latency_ms) as avg_ms, "
            "SUM(CASE WHEN success=0 THEN 1 ELSE 0 END) as errors "
            "FROM routing_log "
            "WHERE ts >= datetime('now', '-24 hours') "
            "GROUP BY tier, model ORDER BY cnt DESC"
        ).fetchall()

        # Total stats
        total = conn.execute("SELECT COUNT(*) FROM routing_log").fetchone()[0]

        return {
            "total_executions": total,
            "tier_distribution_24h": [dict(r) for r in tier_dist],
            "recent": [dict(r) for r in rows],
        }
    finally:
        conn.close()


@app.get("/health")
async def health():
    try:
        p = await get_pool()
        count = await p.fetchval("SELECT COUNT(*) FROM nodes")
        return {
            "status": "ok",
            "nodes": count,
            "watcher": _watcher_status,
            "vault": str(VAULT_PATH),
            "model": EMBEDDING_MODEL,
        }
    except Exception as exc:
        return JSONResponse(status_code=503, content={"status": "down", "error": str(exc)})
