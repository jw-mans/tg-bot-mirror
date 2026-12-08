import asyncio
import logging

from app.jobs import JobStore
from app.sender import Outbound, Sender

log = logging.getLogger(__name__)


class DeliveryQueue:
    """Queue + worker pool. Replace with Redis/RabbitMQ for durability."""

    def __init__(self, sender: Sender, jobs: JobStore, workers: int) -> None:
        self._sender = sender
        self._jobs = jobs
        self._workers = workers
        self._queue: asyncio.Queue[tuple[str, Outbound]] = asyncio.Queue()
        self._tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        self._tasks = [
            asyncio.create_task(self._run(i), name=f"delivery-{i}")
            for i in range(self._workers)
        ]
        log.info("started %d delivery workers", self._workers)

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def submit(self, job_id: str, out: Outbound) -> None:
        await self._queue.put((job_id, out))

    @property
    def depth(self) -> int:
        return self._queue.qsize()

    async def _run(self, index: int) -> None:
        while True:
            job_id, out = await self._queue.get()
            try:
                await self._deliver(job_id, out)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("job %s crashed", job_id)
                await self._jobs.finish(job_id)
            finally:
                self._queue.task_done()

    async def _deliver(self, job_id: str, out: Outbound) -> None:
        await self._jobs.mark_running(job_id)
        chats = out.chats

        # First chat goes alone: its response carries the file_id that every
        # remaining chat reuses instead of re-uploading the image.
        if chats:
            first = await self._sender.send_to_chat(out, chats[0])
            await self._jobs.add_result(job_id, first)

        if len(chats) > 1:
            results = await asyncio.gather(
                *(self._sender.send_to_chat(out, chat) for chat in chats[1:])
            )
            for result in results:
                await self._jobs.add_result(job_id, result)

        await self._jobs.finish(job_id)
