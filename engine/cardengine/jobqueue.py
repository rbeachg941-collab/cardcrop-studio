from __future__ import annotations

import logging
import os
import socket
import threading
import time
import traceback
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update

from .config import get_settings
from .db import Job, is_postgres, session_scope, utcnow

log = logging.getLogger("cardengine.queue")

Handler = Callable[[Job, Callable[[str], None]], dict[str, Any] | None]


class PermanentError(Exception):
    """Raised by a handler when retrying cannot succeed."""


def enqueue(
    kind: str,
    payload: dict[str, Any],
    batch_id: str | None = None,
    priority: int = 100,
    max_attempts: int | None = None,
) -> int:
    with session_scope() as session:
        job = Job(
            kind=kind,
            payload=payload,
            batch_id=batch_id,
            priority=priority,
            max_attempts=max_attempts or get_settings().max_attempts,
        )
        session.add(job)
        session.flush()
        return job.id


def claim(worker_id: str, kinds: list[str] | None = None) -> Job | None:
    """Atomically move one runnable job to `running` and return it."""
    now = utcnow()
    stale = now - timedelta(seconds=get_settings().lock_timeout_s)
    runnable = or_(
        and_(Job.status == "queued", Job.run_after <= now),
        and_(Job.status == "running", Job.locked_at < stale),
    )
    with session_scope() as session:
        query = select(Job.id).where(runnable)
        if kinds:
            query = query.where(Job.kind.in_(kinds))
        query = query.order_by(Job.priority, Job.id).limit(1)
        if is_postgres():
            job_id = session.scalar(query.with_for_update(skip_locked=True))
            if job_id is None:
                return None
            session.execute(
                update(Job).where(Job.id == job_id).values(status="running", locked_by=worker_id, locked_at=now, attempts=Job.attempts + 1)
            )
        else:
            job_id = session.scalar(query)
            if job_id is None:
                return None
            claimed = session.execute(
                update(Job)
                .where(Job.id == job_id, runnable)
                .values(status="running", locked_by=worker_id, locked_at=now, attempts=Job.attempts + 1)
            )
            if claimed.rowcount != 1:
                return None
        job = session.get(Job, job_id)
        assert job is not None
        session.expunge(job)
        return job


def _set_stage(job_id: int, worker_id: str, stage: str) -> None:
    with session_scope() as session:
        session.execute(update(Job).where(Job.id == job_id, Job.locked_by == worker_id).values(stage=stage, locked_at=utcnow()))


def complete(job_id: int, worker_id: str, result: dict[str, Any] | None) -> None:
    with session_scope() as session:
        session.execute(
            update(Job)
            .where(Job.id == job_id, Job.locked_by == worker_id)
            .values(status="done", result=result or {}, finished_at=utcnow(), error=None, stage="done")
        )


def fail(job: Job, worker_id: str, error: str, permanent: bool) -> None:
    retry = not permanent and job.attempts < job.max_attempts
    delay = timedelta(seconds=min(300, 5 * 2 ** max(0, job.attempts - 1)))
    with session_scope() as session:
        session.execute(
            update(Job)
            .where(Job.id == job.id, Job.locked_by == worker_id)
            .values(
                status="queued" if retry else "failed",
                run_after=utcnow() + delay if retry else Job.run_after,
                locked_by=None,
                locked_at=None,
                error=error[-4000:],
                finished_at=None if retry else utcnow(),
            )
        )


def run_one(worker_id: str, handlers: dict[str, Handler]) -> bool:
    job = claim(worker_id, list(handlers))
    if job is None:
        return False
    handler = handlers[job.kind]
    log.info("job %s %s attempt %s", job.id, job.kind, job.attempts)
    try:
        result = handler(job, lambda stage: _set_stage(job.id, worker_id, stage))
        complete(job.id, worker_id, result)
    except PermanentError as error:
        fail(job, worker_id, str(error), permanent=True)
    except Exception as error:  # noqa: BLE001 - failure is recorded on the job row
        log.exception("job %s failed", job.id)
        fail(job, worker_id, f"{error}\n{traceback.format_exc(limit=6)}", permanent=False)
    return True


def drain(handlers: dict[str, Handler], budget_s: float) -> int:
    """Run queued jobs in the calling request until the queue empties or the time budget is spent."""
    worker_id = f"inline:{os.getpid()}:{threading.get_ident()}"
    deadline = time.monotonic() + budget_s
    processed = 0
    while time.monotonic() < deadline and run_one(worker_id, handlers):
        processed += 1
    return processed


class WorkerPool:
    def __init__(self, handlers: dict[str, Handler], size: int, poll_s: float = 1.0) -> None:
        self.handlers = handlers
        self.size = size
        self.poll_s = poll_s
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def _loop(self, worker_id: str) -> None:
        while not self._stop.is_set():
            try:
                worked = run_one(worker_id, self.handlers)
            except Exception:  # noqa: BLE001 - keep the worker alive across DB hiccups
                log.exception("worker %s loop error", worker_id)
                worked = False
            if not worked:
                self._stop.wait(self.poll_s)

    def start(self) -> None:
        base = f"{socket.gethostname()}:{os.getpid()}"
        for index in range(self.size):
            thread = threading.Thread(target=self._loop, args=(f"{base}:{index}",), daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout)
        self._threads.clear()
