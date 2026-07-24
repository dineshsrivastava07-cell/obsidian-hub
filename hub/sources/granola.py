"""Granola meeting-notes source.

Granola stores everything locally on macOS at:
    ~/Library/Application Support/Granola/cache-v3.json

The file is *double-encoded* JSON: a JSON object whose `cache` key holds a
JSON string that must be parsed again. Inside is a `state` object with a
`documents` map (id -> note) and transcript data. Reading this directly is
local-first, works on any Granola plan, and avoids the paid API tier — it is
also undocumented and reverse-engineered, so the reader is deliberately
defensive and falls back gracefully.

If you are on a Granola Business/Enterprise plan and prefer the supported path,
set GRANOLA_API_KEY and use GranolaAPI instead; the normalized document shape
is identical so the rest of the pipeline does not change.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

DEFAULT_CACHE = "~/Library/Application Support/Granola/cache-v6.json"


@dataclass
class Meeting:
    id: str
    title: str
    created_at: str
    updated_at: str
    notes_md: str
    transcript: str
    attendees: list[str]

    @property
    def created_date(self) -> dt.date | None:
        try:
            return dt.datetime.fromisoformat(
                self.created_at.replace("Z", "+00:00")
            ).date()
        except (ValueError, AttributeError):
            return None


# --------------------------------------------------------------- ProseMirror
def prosemirror_to_markdown(node: Any, depth: int = 0) -> str:
    """Flatten a ProseMirror/TipTap document node to markdown. Best-effort."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(prosemirror_to_markdown(n, depth) for n in node)

    ntype = node.get("type")
    content = node.get("content", [])

    if ntype == "text":
        text = node.get("text", "")
        for mark in node.get("marks", []):
            mt = mark.get("type")
            if mt in ("bold", "strong"):
                text = f"**{text}**"
            elif mt in ("italic", "em"):
                text = f"*{text}*"
            elif mt == "code":
                text = f"`{text}`"
        return text

    inner = prosemirror_to_markdown(content, depth)

    if ntype in ("paragraph", "doc"):
        return inner + "\n\n"
    if ntype == "heading":
        level = node.get("attrs", {}).get("level", 2)
        return f"{'#' * int(level)} {inner}\n\n"
    if ntype in ("bulletList", "orderedList"):
        return inner
    if ntype == "listItem":
        prefix = "  " * depth + "- "
        return prefix + inner.strip() + "\n"
    if ntype == "blockquote":
        return "> " + inner.strip() + "\n\n"
    if ntype == "codeBlock":
        return f"```\n{inner}```\n\n"
    if ntype == "hardBreak":
        return "\n"
    return inner


# ------------------------------------------------------------- cache reading
def _double_decode(text: str) -> dict:
    outer = json.loads(text)
    # v3 shape: {"cache": "<stringified json>"}  (double-encoded)
    # v6 shape: {"cache": {"state": {...}, "version": 8}}  (single dict)
    if isinstance(outer, dict) and isinstance(outer.get("cache"), str):
        inner = json.loads(outer["cache"])
    elif isinstance(outer, dict) and isinstance(outer.get("cache"), dict):
        inner = outer["cache"]
    elif isinstance(outer, str):
        inner = json.loads(outer)
    else:
        inner = outer
    return inner.get("state", inner) if isinstance(inner, dict) else {}


def _find_documents(state: dict) -> dict[str, dict]:
    for key in ("documents", "documentsById", "notes"):
        node = state.get(key)
        if isinstance(node, dict) and node:
            # skip maps that are clearly not documents
            sample = next(iter(node.values()))
            if isinstance(sample, dict):
                return node
    return {}


def _extract_notes_md(doc: dict) -> str:
    for key in ("notes_markdown", "notesMarkdown", "notes_plain"):
        if isinstance(doc.get(key), str) and doc[key].strip():
            return doc[key]
    for key in ("notes", "content", "last_viewed_panel", "overview"):
        node = doc.get(key)
        if isinstance(node, dict):
            md = prosemirror_to_markdown(node).strip()
            if md:
                return md
    if isinstance(doc.get("summary"), str):
        return doc["summary"]
    return ""


def _extract_transcript(state: dict, doc_id: str, doc: dict) -> str:
    # transcripts sometimes live on the doc, sometimes in a sibling map
    candidates: list[Any] = []
    for key in ("transcript", "transcripts"):
        if key in doc:
            candidates.append(doc[key])
    tmap = state.get("transcripts") or state.get("transcriptsById")
    if isinstance(tmap, dict) and doc_id in tmap:
        candidates.append(tmap[doc_id])

    segments: list[str] = []
    for cand in candidates:
        if isinstance(cand, str):
            segments.append(cand)
        elif isinstance(cand, list):
            for seg in cand:
                if isinstance(seg, dict):
                    who = seg.get("source") or seg.get("speaker") or ""
                    txt = seg.get("text") or seg.get("value") or ""
                    segments.append(f"{who}: {txt}".strip(": ").strip())
                elif isinstance(seg, str):
                    segments.append(seg)
    return "\n".join(s for s in segments if s)


def _attendees(doc: dict) -> list[str]:
    people = doc.get("people") or {}
    out: list[str] = []
    for a in (people.get("attendees") or []):
        if isinstance(a, dict):
            out.append(a.get("name") or a.get("email") or "")
    return [a for a in out if a]


class GranolaCache:
    def __init__(self, cache_file: str | None = None):
        self.path = Path(os.path.expanduser(cache_file or DEFAULT_CACHE))

    def mtime(self) -> float:
        return self.path.stat().st_mtime if self.path.exists() else 0.0

    def iter_meetings(self) -> Iterator[Meeting]:
        if not self.path.exists():
            return
        state = _double_decode(self.path.read_text(encoding="utf-8"))
        for doc_id, doc in _find_documents(state).items():
            if not isinstance(doc, dict):
                continue
            yield Meeting(
                id=str(doc.get("id", doc_id)),
                title=doc.get("title") or "Untitled meeting",
                created_at=doc.get("created_at") or doc.get("createdAt") or "",
                updated_at=doc.get("updated_at") or doc.get("updatedAt") or "",
                notes_md=_extract_notes_md(doc),
                transcript=_extract_transcript(state, doc_id, doc),
                attendees=_attendees(doc),
            )

    def meetings_on(self, date: dt.date) -> list[Meeting]:
        return [m for m in self.iter_meetings() if m.created_date == date]


# ======================================================= Granola Cloud API v1
import logging as _logging
import time as _time
import urllib.request as _urllib_request
from typing import Any as _Any

_log = _logging.getLogger("hub.granola")

_WORKOS_AUTH_URL = "https://auth.granola.ai/user_management/authenticate"
_WORKOS_CLIENT_ID = "client_01JZJ0XBDAT8PHJWQY09Y0VD61"
_API_BASE = "https://api.granola.ai/v1"
_APP_VERSION = "7.255.6"
_DEFAULT_WORKSPACE = "70e9acc0-98f2-4755-92ad-c4134ef237dd"


def _jwt_expiry(token: str) -> float:
    """Return JWT exp timestamp, or 0 on any parse failure."""
    try:
        import base64 as _b64
        payload = json.loads(_b64.b64decode(token.split(".")[1] + "=="))
        return float(payload.get("exp", 0))
    except Exception:
        return 0.0


def _attendees_api(doc: dict) -> list[str]:
    """Extract attendee names from a Granola API document's 'people' field."""
    people = doc.get("people") or {}
    out: list[str] = []
    for a in (people.get("attendees") or []):
        if isinstance(a, dict):
            out.append(a.get("name") or a.get("email") or "")
    return [a for a in out if a]


def _notes_api(doc: dict) -> str:
    """Extract best available notes text from a Granola API document."""
    # 1. Plain text (fastest path)
    if isinstance(doc.get("notes_plain"), str) and doc["notes_plain"].strip():
        return doc["notes_plain"]
    # 2. ProseMirror/Y.js JSON in 'notes'
    if isinstance(doc.get("notes"), dict):
        md = prosemirror_to_markdown(doc["notes"]).strip()
        if md:
            return md
    # 3. AI 'overview' (ProseMirror or plain string)
    overview = doc.get("overview")
    if isinstance(overview, dict):
        md = prosemirror_to_markdown(overview).strip()
        if md:
            return md
    if isinstance(overview, str) and overview.strip():
        return overview
    return ""


class GranolaAPI:
    """Fetch Granola meeting notes via the cloud API (api.granola.ai).

    Handles WorkOS token refresh automatically.  New tokens are persisted to
    *token_cache_file* (must be a writable path) so subsequent runs reuse them.
    On first run the initial tokens are read from *supabase_file* (the Granola
    app's auth file, typically read-only inside the container).

    Interface is identical to GranolaCache so callers can swap transparently.
    """

    def __init__(
        self,
        supabase_file: str | None = None,
        token_cache_file: str | None = None,
        workspace_id: str | None = None,
    ) -> None:
        self._supabase = Path(os.path.expanduser(
            supabase_file or "~/Library/Application Support/Granola/supabase.json"
        ))
        self._cache_path = Path(os.path.expanduser(token_cache_file)) if token_cache_file else None
        self._workspace_id = workspace_id or _DEFAULT_WORKSPACE
        self._access_token: str | None = None
        self._refresh_token: str | None = None

    # ——————————————————————— token management ————————————————————————

    def _load_tokens(self) -> bool:
        """Populate _access_token / _refresh_token.  Returns True if loaded."""
        # Prefer writable token cache (contains most-recently-refreshed tokens)
        if self._cache_path and self._cache_path.exists():
            try:
                d = json.loads(self._cache_path.read_text())
                self._access_token = d.get("access_token", "")
                self._refresh_token = d.get("refresh_token", "")
                if self._access_token:
                    return True
            except Exception:
                pass
        # Fall back to the Granola app's own auth file
        if self._supabase.exists():
            try:
                outer = json.loads(self._supabase.read_text())
                tokens = json.loads(outer.get("workos_tokens", "{}"))
                self._access_token = tokens.get("access_token", "")
                self._refresh_token = tokens.get("refresh_token", "")
                return bool(self._access_token)
            except Exception:
                pass
        return False

    def _save_tokens(self) -> None:
        """Write refreshed tokens to the writable cache file."""
        if not self._cache_path:
            return
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            self._cache_path.write_text(json.dumps({
                "access_token": self._access_token,
                "refresh_token": self._refresh_token,
                "saved_at": dt.datetime.utcnow().isoformat(),
            }))
        except Exception as exc:
            _log.warning("granola: could not save token cache: %s", exc)

    def _do_refresh(self) -> bool:
        """Call WorkOS refresh endpoint.  Returns True on success."""
        if not self._refresh_token:
            return False
        req = _urllib_request.Request(
            _WORKOS_AUTH_URL,
            data=json.dumps({
                "client_id": _WORKOS_CLIENT_ID,
                "grant_type": "refresh_token",
                "refresh_token": self._refresh_token,
            }).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            resp = _urllib_request.urlopen(req, timeout=10)
            new = json.loads(resp.read())
            self._access_token = new["access_token"]
            self._refresh_token = new.get("refresh_token", self._refresh_token)
            self._save_tokens()
            _log.info("granola: token refreshed")
            return True
        except Exception as exc:
            _log.warning("granola: token refresh failed: %s", exc)
            return False

    def _get_token(self) -> str | None:
        """Return a valid access token, refreshing if expired (60 s buffer)."""
        if not self._access_token:
            if not self._load_tokens():
                _log.warning("granola: no credentials found (open Granola app to re-auth)")
                return None

        if _jwt_expiry(self._access_token or "") < _time.time() + 60:
            # Token expired — try refresh
            if not self._do_refresh():
                # Refresh token also stale.  Drop cache and reload from supabase.json
                # (Granola app may have updated it since container started).
                self._access_token = None
                self._refresh_token = None
                if self._cache_path and self._cache_path.exists():
                    try:
                        self._cache_path.unlink()
                    except Exception:
                        pass
                if not self._load_tokens() or not self._do_refresh():
                    _log.warning(
                        "granola: all tokens expired — open Granola app to re-auth"
                    )
                    return None

        return self._access_token

    # ——————————————————————— API call ————————————————————————

    def _post(self, endpoint: str, payload: dict) -> _Any:
        token = self._get_token()
        if not token:
            return None
        req = _urllib_request.Request(
            f"{_API_BASE}/{endpoint}",
            data=json.dumps(payload).encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "User-Agent": f"Granola/{_APP_VERSION} (darwin; arm64)",
                "X-Client-Version": _APP_VERSION,
                "X-Granola-Platform": "darwin",
                "X-Granola-Workspace-Id": self._workspace_id,
            },
            method="POST",
        )
        try:
            resp = _urllib_request.urlopen(req, timeout=15)
            return json.loads(resp.read())
        except Exception as exc:
            _log.warning("granola API %s error: %s", endpoint, exc)
            return None

    # ——————————————————————— public interface ————————————————————————

    def meetings_on(self, date: dt.date) -> list[Meeting]:
        """Return Meeting objects whose created_at date matches *date*."""
        docs = self._post("get-documents", {"limit": 100})
        if not isinstance(docs, list):
            return []
        meetings: list[Meeting] = []
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            try:
                created_date = dt.datetime.fromisoformat(
                    doc.get("created_at", "").replace("Z", "+00:00")
                ).date()
            except (ValueError, AttributeError):
                continue
            if created_date != date:
                continue
            meetings.append(Meeting(
                id=str(doc.get("id", "")),
                title=doc.get("title") or "Untitled meeting",
                created_at=doc.get("created_at", ""),
                updated_at=doc.get("updated_at", ""),
                notes_md=_notes_api(doc),
                transcript="",
                attendees=_attendees_api(doc),
            ))
        return meetings
