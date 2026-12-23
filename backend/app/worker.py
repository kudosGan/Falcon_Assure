"""Background jobs: daily posture snapshots and reminders for reviews and due tasks.

    python -m app.worker          loop, running the daily jobs once per day
    python -m app.worker --once   run them now

With REDIS_URL set, a Redis key makes sure only one worker runs the day's jobs.
"""
import logging
import sys
import time
from datetime import date, timedelta

from sqlalchemy import create_engine, text, select

from .config import settings
from .db import T, rows, tenant
from .services import compliance

log = logging.getLogger("falcon.worker")


def organization_ids() -> list[int]:
    # Only ids are read with the owner account; all work below runs under RLS.
    engine = create_engine(settings.owner_database_url)
    with engine.connect() as conn:
        ids = [r[0] for r in conn.execute(text("SELECT id FROM organizations WHERE status = 'active'"))]
    engine.dispose()
    return ids


def run_daily(today: date | None = None) -> int:
    today = today or date.today()
    sent = 0
    for org_id in organization_ids():
        with tenant(org_id) as conn:
            compliance.take_snapshot(conn, org_id)
            p, t = T.policies, T.tasks
            due = today + timedelta(days=14)
            for policy in rows(conn, select(p).where(p.c.review_due.in_([due, today]), p.c.status != "retired")):
                compliance.notify(conn, org_id, policy["owner_id"],
                                  f"Policy review due {policy['review_due']}: {policy['name']}", "/app/policies")
                sent += policy["owner_id"] is not None
            for task in rows(conn, select(t).where(t.c.due_date == today + timedelta(days=3), t.c.status != "done")):
                compliance.notify(conn, org_id, task["assignee_id"],
                                  f"Task due in 3 days: {task['title']}", f"/app/plans/{task['plan_id']}")
                sent += task["assignee_id"] is not None
    return sent


def claim(day: date) -> bool:
    if not settings.redis_url:
        return True
    import redis
    return bool(redis.from_url(settings.redis_url).set(f"falcon:daily:{day}", "1", nx=True, ex=172800))


def main():
    logging.basicConfig(level=logging.INFO)
    if "--once" in sys.argv:
        log.info("sent %s reminders", run_daily())
        return
    done = None
    while True:
        try:
            today = date.today()
            if done != today and claim(today):
                log.info("daily jobs: %s reminders", run_daily(today))
            done = today
        except Exception:
            log.exception("daily jobs failed; retrying")
        time.sleep(600)


if __name__ == "__main__":
    main()
