import asyncio
import time
from collections import defaultdict, deque


class RateLimiter:
    """Guards the two Telegram broadcast limits.

    * global: ~30 messages/second across all chats (token bucket)
    * per chat: ~20 messages/minute into one group chat (sliding window)

    Both are soft, undocumented limits; we stay slightly under them.
    """

    def __init__(self, global_per_sec: float, per_chat_per_minute: int) -> None:
        self._rate = global_per_sec
        self._tokens = global_per_sec
        self._updated = time.monotonic()
        self._global_lock = asyncio.Lock()

        self._per_chat = per_chat_per_minute
        self._windows: dict[str, deque[float]] = defaultdict(deque)
        self._chat_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def acquire(self, chat_key: str) -> None:
        await self._acquire_chat(chat_key)
        await self._acquire_global()

    async def _acquire_global(self) -> None:
        while True:
            async with self._global_lock:
                now = time.monotonic()
                self._tokens = min(
                    self._rate, self._tokens + (now - self._updated) * self._rate
                )
                self._updated = now
                if self._tokens >= 1:
                    self._tokens -= 1
                    return
                wait = (1 - self._tokens) / self._rate
            await asyncio.sleep(wait)

    async def _acquire_chat(self, chat_key: str) -> None:
        async with self._chat_locks[chat_key]:
            while True:
                now = time.monotonic()
                window = self._windows[chat_key]
                while window and now - window[0] >= 60:
                    window.popleft()
                if len(window) < self._per_chat:
                    window.append(now)
                    return
                await asyncio.sleep(60 - (now - window[0]) + 0.01)

    def penalize(self, chat_key: str, retry_after: float) -> None:
        """Called after a 429: block this chat for retry_after seconds."""
        now = time.monotonic()
        window = self._windows[chat_key]
        window.clear()
        # Fill the window with timestamps that expire once the penalty is over.
        stamp = now - 60 + retry_after
        for _ in range(self._per_chat):
            window.append(stamp)
