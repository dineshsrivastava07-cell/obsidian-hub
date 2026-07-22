"""CLI for on-demand runs and testing. Runs the same ops as the scheduler.

    python -m cli build-daily
    python -m cli sync-meetings --date 2026-07-14
    python -m cli weekly-review
"""
from __future__ import annotations

import argparse
import datetime as dt
import os

from hub import tasks
from hub.config import Config

OPS = {
    "build-daily": tasks.build_daily,
    "build-dashboard": tasks.build_dashboard,
    "sync-tasks": tasks.sync_tasks,
    "sync-meetings": tasks.sync_meetings,
    "sync-calendar": tasks.sync_calendar,
    "sync-gmail": tasks.sync_gmail,
    "sync-drive": tasks.sync_drive,
    "dev-log": tasks.dev_log,
    "work-summary": tasks.work_summary,
    "rollup": tasks.rollup,
    "weekly-review": tasks.weekly_review,
    "daily-brief": tasks.daily_brief,
}


def main() -> None:
    ap = argparse.ArgumentParser(description="Obsidian hub CLI")
    ap.add_argument("op", choices=OPS.keys())
    ap.add_argument("--config", default=os.environ.get("HUB_CONFIG", "config.yaml"))
    ap.add_argument("--date", help="YYYY-MM-DD (default: today)")
    args = ap.parse_args()

    cfg = Config.load(args.config)
    date = dt.date.fromisoformat(args.date) if args.date else None
    result = OPS[args.op](cfg, date)
    print(result if result is not None else "done")


if __name__ == "__main__":
    main()
