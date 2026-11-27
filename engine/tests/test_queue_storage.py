from __future__ import annotations

import os
import threading
from datetime import timedelta

import numpy as np
import pytest
from sqlalchemy import update

from cardengine.db import Job, session_scope, utcnow
from cardengine.jobqueue import PermanentError, claim, enqueue, run_one
from cardengine.storage import load_bytes, store_bytes

from .conftest import encode_jpeg


def _job(job_id: int) -> Job:
    with session_scope() as session:
        job = session.get(Job, job_id)
        session.expunge(job)
        return job


def test_claim_is_exclusive_across_threads():
    ids = [enqueue("process", {"n": i}) for i in range(20)]
    claimed: list[int] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        while True:
            job = claim(f"w{index}")
            if job is None:
                return
            with lock:
                claimed.append(job.id)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(claimed) == ids


def test_priority_then_fifo():
    low = enqueue("comps", {}, priority=200)
    first = enqueue("process", {}, priority=100)
    second = enqueue("process", {}, priority=100)
    urgent = enqueue("publish", {}, priority=10)
    order = [claim("w").id for _ in range(4)]
    assert order == [urgent, first, second, low]


def test_transient_failure_retries_with_backoff_then_fails():
    job_id = enqueue("process", {}, max_attempts=2)
    calls = []

    def flaky(job, stage):
        calls.append(job.attempts)
        raise RuntimeError("network blip")

    assert run_one("w", {"process": flaky})
    job = _job(job_id)
    assert job.status == "queued" and job.attempts == 1 and "network blip" in job.error
    assert job.run_after.replace(tzinfo=None) > utcnow().replace(tzinfo=None)
    assert claim("w") is None
    with session_scope() as session:
        session.execute(update(Job).where(Job.id == job_id).values(run_after=utcnow() - timedelta(seconds=1)))
    assert run_one("w", {"process": flaky})
    assert _job(job_id).status == "failed"
    assert calls == [1, 2]


def test_permanent_error_does_not_retry():
    job_id = enqueue("process", {}, max_attempts=5)

    def broken(job, stage):
        raise PermanentError("bad input")

    run_one("w", {"process": broken})
    job = _job(job_id)
    assert job.status == "failed" and job.attempts == 1


def test_stale_running_job_is_reclaimed():
    job_id = enqueue("process", {})
    assert claim("crashed-worker").id == job_id
    assert claim("other") is None
    with session_scope() as session:
        session.execute(update(Job).where(Job.id == job_id).values(locked_at=utcnow() - timedelta(hours=1)))
    reclaimed = claim("other")
    assert reclaimed.id == job_id and reclaimed.locked_by == "other" and reclaimed.attempts == 2


def test_stage_and_result_are_recorded():
    job_id = enqueue("process", {})

    def handler(job, stage):
        stage("detect")
        assert _job(job.id).stage == "detect"
        return {"items": ["a"]}

    run_one("w", {"process": handler})
    job = _job(job_id)
    assert job.status == "done" and job.result == {"items": ["a"]} and job.stage == "done"


def test_originals_are_content_addressed_and_read_only(tmp_path):
    data = encode_jpeg(np.full((64, 48, 3), 200, np.uint8))
    with session_scope() as session:
        first = store_bytes(session, "original", data, "a.jpg")
        second = store_bytes(session, "original", data, "copy.jpg")
        assert first.created and not second.created
        assert first.asset.id == second.asset.id
        assert (first.asset.width, first.asset.height) == (48, 64)
        assert load_bytes(first.asset) == data
        path = tmp_path / "data" / "objects" / first.asset.storage_key
        assert path.exists() and not os.access(path, os.W_OK)


def test_rejects_non_images():
    with session_scope() as session, pytest.raises(ValueError):
        store_bytes(session, "original", b"%PDF-1.7 not an image")
