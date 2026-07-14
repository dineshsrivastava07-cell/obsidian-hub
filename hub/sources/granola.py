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
