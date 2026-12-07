"""后台任务管理 — 持有 fire-and-forget 任务的强引用, 防止被 GC 提前回收"""

import asyncio
from collections.abc import Coroutine
from typing import Any, TypeVar

_background_tasks: set[asyncio.Task] = set()
_Result = TypeVar('_Result')


def spawn(coro: Coroutine[Any, Any, Any]) -> asyncio.Task:
    """创建后台任务并持有强引用防止被 GC 提前回收 (事件循环仅持弱引用), 完成后自动释放"""
    task = asyncio.get_running_loop().create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


async def finish_before_cancel(worker: asyncio.Future[_Result]) -> _Result:
    """取消调用方时，等正在操作共享资源的工作完成后再传播取消。"""
    cancellation = None
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError as exc:
            cancellation = exc
        except Exception:
            break
    if cancellation is not None:
        try:
            worker.result()
        except Exception as error:
            raise cancellation from error
        raise cancellation
    return worker.result()


async def finish_in_thread(operation, *args):
    return await finish_before_cancel(asyncio.create_task(asyncio.to_thread(operation, *args)))
