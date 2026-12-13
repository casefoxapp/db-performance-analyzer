# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
"""Background collection. One thread checks every few seconds which servers are due and runs
their cycles in a small worker pool; the same server never runs twice at once."""
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from .storage import db, utcnow, get_setting
from .config import DEFAULT_RETENTION_DAYS, AUTO_ADVISE_HOURS
from . import service

log = logging.getLogger("dpa.scheduler")


class Scheduler:
    def __init__(self, workers=4):
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="dpa-collect")
        self.running: set[int] = set()
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.last_cleanup = 0.0
        self.thread = None

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._loop, name="dpa-scheduler", daemon=True)
            self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def submit(self, fn, key, *args):
        """Run fn(*args) in the pool unless the same key is already running."""
        with self.lock:
            if key in self.running:
                return False
            self.running.add(key)

        def run():
            try:
                fn(*args)
            except Exception as e:
                log.warning("task %s failed: %s", key, e)
            finally:
                with self.lock:
                    self.running.discard(key)
        self.pool.submit(run)
        return True

    def _loop(self):
        while not self.stop_event.wait(5):
            try:
                self._tick()
            except Exception:
                log.exception("scheduler tick failed")

    def _tick(self):
        now = utcnow()
        with db() as c:
            servers = [dict(r) for r in c.execute("SELECT id, collect_interval_sec, last_collected_at, last_error FROM servers WHERE enabled=1")]
        for s in servers:
            interval = max(int(s["collect_interval_sec"] or 60), 15)
            if s["last_error"]:
                interval = max(interval, 120)  # back off while a server is failing
            last = datetime.fromisoformat(s["last_collected_at"]) if s["last_collected_at"] else None
            if last is None or (now - last).total_seconds() >= interval:
                self.submit(service.collect_server, s["id"], s["id"])
            if get_setting("auto_advise", True) and last is not None:
                with db() as c:
                    run = c.execute("SELECT created_at FROM advisor_runs WHERE server_id=? ORDER BY id DESC LIMIT 1", (s["id"],)).fetchone()
                if run is None or datetime.fromisoformat(run["created_at"]) < now - timedelta(hours=AUTO_ADVISE_HOURS):
                    from .advisors.index_advisor import start_run
                    start_run(s["id"], use_ai=bool(get_setting("ai_auto_review", False)), scheduler=self)
        from . import reports
        if reports.due(now):
            self.submit(_send_report, "weekly-report")
        if time.time() - self.last_cleanup > 3600:
            self.last_cleanup = time.time()
            service.cleanup(int(get_setting("retention_days", DEFAULT_RETENTION_DAYS)))


def _send_report():
    from . import reports
    from .storage import set_setting
    from .storage import iso as _iso
    try:
        reports.send()
    except Exception as e:
        # don't retry every 5 seconds: mark this week as attempted and log the reason
        set_setting("report_last_sent", _iso())
        set_setting("report_last_error", f"{type(e).__name__}: {e}"[:500])
        log.warning("weekly report failed: %s", e)
    else:
        set_setting("report_last_error", None)


scheduler = Scheduler()
