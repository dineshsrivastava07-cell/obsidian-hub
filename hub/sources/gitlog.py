"""Coding/dev activity source: local git across configured repos.

No extra dependency — shells out to `git`. Covers "coding and developments"
by collecting commits since a cutoff. Extend with the GitHub/GitLab API if you
want merged PRs and reviews (see README).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

_FMT = "%h\x1f%s\x1f%an\x1f%cI"  # hash, subject, author, committer ISO date


def commits_since(repo: Path, since: str, author: str | None = None) -> list[dict]:
    if not (repo / ".git").exists():
        return []
    cmd = ["git", "-C", str(repo), "log", f"--since={since}",
           f"--pretty=format:{_FMT}", "--no-merges"]
    if author:
        cmd += [f"--author={author}"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20,
                             check=True).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return []
    rows = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) == 4:
            h, subject, an, cI = parts
            rows.append({"hash": h, "subject": subject, "author": an, "date": cI})
    return rows


def collect(repos: list[str], since: str = "midnight",
            author: str | None = None) -> dict[str, list[dict]]:
    """Return {repo_name: [commits]} for repos with activity."""
    result: dict[str, list[dict]] = {}
    for r in repos:
        repo = Path(r).expanduser()
        commits = commits_since(repo, since, author)
        if commits:
            result[repo.name] = commits
    return result


def render_markdown(activity: dict[str, list[dict]]) -> str:
    if not activity:
        return "_no commits_"
    lines: list[str] = []
    for repo, commits in activity.items():
        lines.append(f"**{repo}**")
        for c in commits:
            lines.append(f"- `{c['hash']}` {c['subject']}")
        lines.append("")
    return "\n".join(lines).rstrip()
