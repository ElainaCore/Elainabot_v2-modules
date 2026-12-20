"""在创建任务前施加背压，关闭时唤醒等待者并回收在途任务。"""

import asyncio
import logging

log = logging.getLogger(__name__)


class BoundedTasks:
    def __init__(self, limit: int):
        self._slots = asyncio.Semaphore(limit)
        self._running: set[asyncio.Task] = set()
        self._closed = False

    async def submit(self, callback, *args):
        if self._closed:
            return
        await self._slots.acquire()
        if self._closed:
            self._slots.release()
            return
        try:
            task = asyncio.create_task(callback(*args))
        except BaseException:
            self._slots.release()
            raise
        self._running.add(task)
        task.add_done_callback(self._done)

    def _done(self, task):
        self._running.discard(task)
        self._slots.release()
        if not task.cancelled() and (error := task.exception()) is not None:
            log.error('OneBot 后台任务出错', exc_info=error)

    async def close(self, grace: float = 0):
        self._closed = True
        tasks = self._running - {asyncio.current_task()}
        if not tasks:
            return
        try:
            if grace:
                await asyncio.wait(tasks, timeout=grace)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
