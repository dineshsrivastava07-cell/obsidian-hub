"""Obsidian vault writer.

The vault is plain markdown on disk, so the reliable substrate is filesystem I/O
with two safety properties:

1. Frontmatter is *merged*, never overwritten wholesale.
2. Automation only ever touches *managed sections* delimited by HTML-comment
   markers, so anything you type by hand is never clobbered:

       ## Meetings
       <!-- hub:meetings:start -->
       ...generated content, replaced on every run...
       <!-- hub:meetings:end -->

For live edits while Obsidian is open you can instead PATCH through the Local
REST API plugin (see rest_patch_section); direct file writes are used for
scaffolding and batch generation.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Iterable

import yaml

_FM_RE = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.DOTALL)


def _split_frontmatter(text: str) -> tuple[dict, str]:
    m = _FM_RE.match(text)
    if not m:
        return {}, text
    try:
        fm = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError:
        fm = {}
    return fm, m.group(2)


def _join_frontmatter(fm: dict, body: str) -> str:
    if not fm:
        return body
    dumped = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{dumped}\n---\n{body}"


class Vault:
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser()

    # ------------------------------------------------------------------ paths
    def path(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if self.root.resolve() not in p.parents and p != self.root.resolve():
            raise ValueError(f"Refusing to write outside vault: {rel}")
        return p

    def read(self, rel: str) -> str:
        p = self.path(rel)
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def write(self, rel: str, text: str) -> Path:
        p = self.path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(p)  # atomic on POSIX
        return p

    # ------------------------------------------------------------- frontmatter
    def merge_frontmatter(self, rel: str, updates: dict) -> None:
        fm, body = _split_frontmatter(self.read(rel))
        for k, v in updates.items():
            if isinstance(v, list) and isinstance(fm.get(k), list):
                fm[k] = sorted({*fm[k], *v})
            else:
                fm[k] = v
        self.write(rel, _join_frontmatter(fm, body))

    # -------------------------------------------------------- managed sections
    def upsert_section(self, rel: str, section_id: str, content: str,
                       heading: str | None = None, heading_level: int = 2) -> None:
        """Replace the content between hub markers for section_id.

        If the markers do not exist yet, they are appended (under `heading`
        if given). Existing hand-written content elsewhere is preserved.
        """
        start = f"<!-- hub:{section_id}:start -->"
        end = f"<!-- hub:{section_id}:end -->"
        text = self.read(rel)
        fm, body = _split_frontmatter(text)
        block = f"{start}\n{content.rstrip()}\n{end}"

        pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
        if pattern.search(body):
            body = pattern.sub(block, body)
        elif heading:
            head_re = re.compile(
                rf"^{'#' * heading_level}\s+{re.escape(heading)}\s*$", re.MULTILINE)
            m = head_re.search(body)
            if m:
                # insert right after the heading line, before the next content
                insert_at = m.end()
                body = body[:insert_at] + f"\n{block}\n" + body[insert_at:]
            else:
                body = body.rstrip() + f"\n\n{'#' * heading_level} {heading}\n{block}\n"
        else:
            body = body.rstrip() + f"\n\n{block}\n"
        self.write(rel, _join_frontmatter(fm, body))

    # ---------------------------------------------------------------- tasks
    @staticmethod
    def render_tasks(tasks: Iterable[dict]) -> str:
        """tasks: [{id, title, url, done, due, priority}] -> markdown checklist.

        A stable block ref (^src-id) lets you re-sync the same task without
        creating duplicates and lets Dataview query them.
        """
        lines: list[str] = []
        for t in tasks:
            box = "x" if t.get("done") else " "
            meta = []
            if t.get("due"):
                meta.append(f"\U0001F4C5 {t['due']}")
            if t.get("priority"):
                meta.append(f"\u26A1 {t['priority']}")
            link = f"[{t['title']}]({t['url']})" if t.get("url") else t["title"]
            suffix = ("  " + " ".join(meta)) if meta else ""
            lines.append(f"- [{box}] {link}{suffix} ^{t['id']}")
        return "\n".join(lines) if lines else "_none_"

    # ------------------------------------------------------------ daily note
    def daily_note_rel(self, date: dt.date, folder: str = "Daily",
                       fmt: str = "%Y-%m-%d") -> str:
        return f"{folder}/{date.strftime(fmt)}.md"

    def ensure_daily_note(self, date: dt.date, folder: str = "Daily") -> str:
        rel = self.daily_note_rel(date, folder)
        if not self.path(rel).exists():
            scaffold = (
                f"# {date.strftime('%A, %d %B %Y')}\n\n"
                "## Daily Brief\n\n<!-- hub:daily-brief:start -->\n_run daily-brief to populate_\n<!-- hub:daily-brief:end -->\n\n"
                "## Focus\n\n\n"
                "## Calendar\n\n<!-- hub:gcal:start -->\n_syncing…_\n<!-- hub:gcal:end -->\n\n"
                "## Inbox\n\n<!-- hub:gmail:start -->\n_syncing…_\n<!-- hub:gmail:end -->\n\n"
                "## Tasks\n\n<!-- hub:tasks:start -->\n_none_\n<!-- hub:tasks:end -->\n\n"
                "## Meetings\n\n"
                "## Work Summary\n\n"
                "## Dev Log\n\n<!-- hub:devlog:start -->\n_no commits_\n<!-- hub:devlog:end -->\n\n"
                "## Drive\n\n<!-- hub:gdrive:start -->\n_syncing…_\n<!-- hub:gdrive:end -->\n\n"
                "## Notes\n\n"
                "## Rollup\n\n"
            )
            self.write(rel, scaffold)
            self.merge_frontmatter(rel, {
                "date": date.isoformat(),
                "type": "daily",
                "tags": ["daily"],
            })
        return rel
