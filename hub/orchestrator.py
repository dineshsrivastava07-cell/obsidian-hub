"""Orchestrator: schedules the pipeline and receives real-time webhooks.

Runs as one long-lived container (OrbStack, restart: unless-stopped) so it
survives reboots without a launchd/LaunchAgent. macOS file-system events do
not cross the OrbStack VM boundary reliably, so Granola is picked up by polling
the cache file's mtime rather than fsevents.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from fastapi import FastAPI, Header, HTTPException, Request

from . import tasks
from .config import Config
from .sources.granola import GranolaCache
from .sources.linear import Linear

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("hub.orchestrator")

CONFIG_PATH = os.environ.get("HUB_CONFIG", "/app/config.yaml")
cfg = Config.load(CONFIG_PATH)

app = FastAPI(title="Obsidian Hub")
scheduler = BackgroundScheduler(timezone=cfg.timezone)

_granola = GranolaCache(cfg.get("granola.cache_file"))
_last_mtime = {"v": 0.0}


def _poll_granola() -> None:
    mt = _granola.mtime()
    if mt > _last_mtime["v"]:
        _last_mtime["v"] = mt
        try:
            tasks.sync_meetings(cfg)
        except Exception as e:  # noqa: BLE001
            log.exception("granola sync error: %s", e)


def _schedule() -> None:
    s = cfg.get("schedule", {})
    # morning scaffold + task pull + dashboard + Google sources
    scheduler.add_job(
        lambda: (tasks.build_daily(cfg), tasks.sync_calendar(cfg), tasks.sync_gmail(cfg), tasks.daily_brief(cfg)),
        CronTrigger.from_crontab(s.get("morning", "30 6 * * *"), timezone=cfg.timezone),
        id="morning", replace_existing=True,
    )
    # periodic task refresh
    scheduler.add_job(lambda: tasks.sync_tasks(cfg),
                      IntervalTrigger(minutes=int(s.get("tasks_interval_min", 30))),
                      id="tasks", replace_existing=True)
    # granola cache polling
    scheduler.add_job(_poll_granola,
                      IntervalTrigger(seconds=int(s.get("granola_poll_sec", 90))),
                      id="granola", replace_existing=True)
    # Google Calendar refresh every 15 min
    scheduler.add_job(lambda: tasks.sync_calendar(cfg),
                      IntervalTrigger(minutes=int(s.get("calendar_interval_min", 15))),
                      id="calendar", replace_existing=True)
    # evening dev log + Drive activity + work summary + rollup
    scheduler.add_job(
        lambda: (
            tasks.dev_log(cfg),
            tasks.sync_drive(cfg),
            tasks.work_summary(cfg),
            tasks.rollup(cfg),
        ),
        CronTrigger.from_crontab(s.get("evening", "30 18 * * *"), timezone=cfg.timezone),
        id="evening", replace_existing=True,
    )
    # weekly review
    scheduler.add_job(lambda: tasks.weekly_review(cfg),
                      CronTrigger.from_crontab(s.get("weekly", "0 17 * * 5"),
                                               timezone=cfg.timezone),
                      id="weekly", replace_existing=True)
    # DSR AI Lab: Ollama model inventory — hourly
    scheduler.add_job(lambda: tasks.sync_dsr_lab(cfg),
                      IntervalTrigger(minutes=int(s.get("dsr_lab_interval_min", 60))),
                      id="dsr_lab", replace_existing=True)
    # Decisions: sync from dsr-memory DB — every 6 hours
    scheduler.add_job(lambda: tasks.sync_decisions(cfg),
                      IntervalTrigger(minutes=int(s.get("decisions_interval_min", 360))),
                      id="decisions", replace_existing=True)
    # V-Mart IT Projects: Google Sheets sync — hourly
    scheduler.add_job(lambda: tasks.sync_vmart_projects(cfg),
                      IntervalTrigger(minutes=int(s.get("sheets_interval_min", 60))),
                      id="vmart_projects", replace_existing=True)


@app.on_event("startup")
def _startup() -> None:
    _schedule()
    scheduler.start()
    _last_mtime["v"] = _granola.mtime()  # avoid reprocessing on boot
    log.info("scheduler started (tz=%s)", cfg.timezone)
    # Seed on-startup so dashboards populate immediately after container restart
    try:
        tasks.sync_dsr_lab(cfg)
    except Exception as e:
        log.warning("startup sync_dsr_lab failed: %s", e)
    try:
        tasks.sync_decisions(cfg)
    except Exception as e:
        log.warning("startup sync_decisions failed: %s", e)
    try:
        tasks.sync_vmart_projects(cfg)
    except Exception as e:
        log.warning("startup sync_vmart_projects failed: %s", e)


@app.get("/health")
def health() -> dict:
    return {"ok": True, "jobs": [j.id for j in scheduler.get_jobs()]}


@app.post("/webhook/linear")
async def linear_webhook(request: Request,
                         linear_signature: str | None = Header(None)) -> dict:
    body = await request.body()
    secret = cfg.get("linear.webhook_secret")
    if secret:
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        if not linear_signature or not hmac.compare_digest(expected, linear_signature):
            raise HTTPException(status_code=401, detail="bad signature")
    task = Linear.normalize_webhook(await request.json())
    if task:
        tasks.apply_task_webhook(cfg, task)
    return {"ok": True}


@app.post("/run/{op}")
def run_op(op: str) -> dict:
    """Manual trigger, e.g. curl -XPOST localhost:8000/run/sync_meetings."""
    fn = {
        "build_daily": tasks.build_daily,
        "build_dashboard": tasks.build_dashboard,
        "sync_tasks": tasks.sync_tasks,
        "sync_meetings": tasks.sync_meetings,
        "sync_calendar": tasks.sync_calendar,
        "sync_gmail": tasks.sync_gmail,
        "sync_drive": tasks.sync_drive,
        "dev_log": tasks.dev_log,
        "work_summary": tasks.work_summary,
        "rollup": tasks.rollup,
        "weekly_review": tasks.weekly_review,
        "daily_brief": tasks.daily_brief,
        "sync_dsr_lab": tasks.sync_dsr_lab,
        "sync_decisions": tasks.sync_decisions,
        "sync_vmart_projects": tasks.sync_vmart_projects,
    }.get(op)
    if not fn:
        raise HTTPException(status_code=404, detail="unknown op")
    result = fn(cfg)
    return {"ok": True, "result": str(result)}
