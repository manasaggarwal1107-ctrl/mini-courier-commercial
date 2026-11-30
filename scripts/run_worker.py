"""Process queued background jobs (notifications, webhook deliveries).

    python scripts/run_worker.py --once          # one pass, then exit
    python scripts/run_worker.py --interval 10   # poll until SIGTERM/SIGINT
    python scripts/run_worker.py --health        # exit 0 if the heartbeat is fresh and the queue healthy
    python scripts/run_worker.py --stop-file F   # also stop gracefully when file F appears (Windows has no SIGTERM)

Reliability (Phase 12):
* SIGTERM / SIGINT stop the loop gracefully: the current job finishes, jobs
  claimed but not started are released back to ``queued``.
* Every job runs in its own transaction bound to its own organization (RLS);
  claiming uses the ``courier_claim_jobs`` SECURITY DEFINER function.
* Stale ``running`` jobs (worker crashed) are reclaimed after 15 minutes.
* A heartbeat file (``COURIER_WORKER_HEARTBEAT``, default ``.worker-heartbeat``)
  is written after every pass for process supervisors (systemd, container
  health checks, a platform's worker health probe).
* Startup preflight (app/services/worker_preflight.py): no job is claimed unless the
  database, runtime role, privileges, configuration, queue and heartbeat path are OK
  (exit code 3 otherwise).
* Structured JSON logs; never prints credentials.

Supervise it with the platform's process manager (restart on failure); see
docs/operations/RUNBOOK.md. Safe to run as several processes (SKIP LOCKED).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.observability import configure_logging  # noqa: E402
from app.core.settings import AppSettings  # noqa: E402
from app.db.engine import build_engine, build_session_factory  # noqa: E402
from app.services.email import build_mailer  # noqa: E402
from app.services.jobs import queue_health, run_once  # noqa: E402
from app.services.worker_preflight import preflight  # noqa: E402

log = logging.getLogger("courier.worker")
HEARTBEAT = Path(os.getenv("COURIER_WORKER_HEARTBEAT", Path(__file__).resolve().parents[1] / ".worker-heartbeat"))


def health(max_age_s: float) -> int:
    try:
        data = json.loads(HEARTBEAT.read_text())
    except (OSError, ValueError):
        print("unhealthy: no heartbeat")
        return 1
    age = time.time() - float(data.get("ts", 0))
    if age > max_age_s:
        print(f"unhealthy: heartbeat {int(age)}s old")
        return 1
    queue = data.get("queue") or {}
    if queue.get("stale_running", 0) > 0:
        print("degraded: stale running jobs present")
        return 1
    print(f"healthy: heartbeat {int(age)}s old, queue {queue}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=float, default=10.0)
    parser.add_argument("--health", action="store_true")
    parser.add_argument("--max-heartbeat-age", type=float, default=120.0)
    parser.add_argument("--stop-file", type=Path, default=None,
                        help="stop gracefully when this file exists (used by scripts/worker-supervisor.ps1)")
    args = parser.parse_args()
    if args.health:
        return health(args.max_heartbeat_age)
    configure_logging(os.getenv("COURIER_LOG_LEVEL", "INFO"))
    try:
        settings = AppSettings.from_env()
    except ValueError as exc:            # configuration error: message names variables, never values
        log.error("worker preflight failed", extra={"check": str(exc)})
        return 2
    if not settings.database_url:
        log.error("worker preflight failed", extra={"check": "COURIER_DATABASE_URL is not set"})
        return 2
    try:
        engine = build_engine(settings.database_url, settings.environment)
    except ValueError as exc:
        log.error("worker preflight failed", extra={"check": str(exc)})
        return 2
    check = preflight(settings, engine, HEARTBEAT)
    for warning in check.warnings:
        log.warning("worker preflight warning", extra={"check": warning})
    if not check.ok:
        for error in check.errors:
            log.error("worker preflight failed", extra={"check": error})
        engine.dispose()
        return 3                      # nothing was claimed; supervisors should alert, not hot-loop
    log.info("worker preflight passed", extra={"facts": check.facts})
    sessions = build_session_factory(engine)
    mailer = build_mailer(settings.smtp, dev_outbox_dir=settings.dev_outbox_dir)
    stop = {"requested": False}

    def stopping() -> bool:
        if not stop["requested"] and args.stop_file is not None and args.stop_file.exists():
            stop["requested"] = True
            log.info("shutdown requested", extra={"signal": "stop-file"})
        return stop["requested"]

    def request_stop(signum, _frame):
        stop["requested"] = True
        log.info("shutdown requested", extra={"signal": signum})
    signal.signal(signal.SIGINT, request_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_stop)
    try:
        while not stopping():
            try:
                counts = run_once(sessions, mailer, base_url=settings.public_base_url or "",
                                  should_stop=stopping)
                queue = queue_health(sessions)
                log.info("worker pass", extra={"counts": counts, "queue": queue})
                HEARTBEAT.write_text(json.dumps({"ts": time.time(), "counts": counts, "queue": queue}))
            except Exception as exc:     # database outage etc.: log, back off, keep supervising
                log.error("worker pass failed", extra={"error_class": type(exc).__name__})
            if args.once:
                return 0
            deadline = time.monotonic() + args.interval
            while not stopping() and time.monotonic() < deadline:
                time.sleep(0.2)
        log.info("worker stopped gracefully")
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
