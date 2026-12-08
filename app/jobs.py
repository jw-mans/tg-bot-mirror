import asyncio
import time
import uuid

from app.schemas import ChatResult, JobStatus


class JobStore:
    """In-process job registry.

    Fine for a single instance. For multiple replicas or restart-durable
    delivery, swap this and the asyncio.Queue for Redis/RabbitMQ — the
    interface used by the routes and the worker is just create/get/update.
    """

    def __init__(self, ttl_seconds: int) -> None:
        self._ttl = ttl_seconds
        self._jobs: dict[str, JobStatus] = {}
        self._lock = asyncio.Lock()

    async def create(self, total: int) -> JobStatus:
        job = JobStatus(
            job_id=uuid.uuid4().hex,
            status="queued",
            created_at=time.time(),
            total=total,
            sent=0,
            failed=0,
            results=[],
        )
        async with self._lock:
            self._jobs[job.job_id] = job
            self._evict_expired()
        return job

    async def get(self, job_id: str) -> JobStatus | None:
        async with self._lock:
            return self._jobs.get(job_id)

    async def mark_running(self, job_id: str) -> None:
        async with self._lock:
            if job := self._jobs.get(job_id):
                job.status = "running"

    async def add_result(self, job_id: str, result: ChatResult) -> None:
        async with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job.results.append(result)
            if result.ok:
                job.sent += 1
            else:
                job.failed += 1

    async def finish(self, job_id: str) -> None:
        async with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job.finished_at = time.time()
            job.status = "failed" if job.sent == 0 and job.failed else "done"

    def _evict_expired(self) -> None:
        cutoff = time.time() - self._ttl
        stale = [
            jid
            for jid, job in self._jobs.items()
            if job.finished_at and job.finished_at < cutoff
        ]
        for jid in stale:
            del self._jobs[jid]
