"""后台任务管理 — 持有 fire-and-forget 任务的强引用, 防止被 GC 提前回收"""

import asyncio
import threading
from collections.abc import Coroutine
from concurrent.futures import Future
from contextvars import copy_context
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


def shutdown_thread(operation):
    """停机专用。超时的同步回调不能占用退出时必须等待的默认线程池。"""
    result = Future()
    context = copy_context()

    def invoke():
        if not result.set_running_or_notify_cancel():
            return
        try:
            value = context.run(operation)
        except BaseException as exc:
            result.set_exception(exc)
        else:
            result.set_result(value)

    threading.Thread(target=invoke, name='shutdown-hook', daemon=True).start()
    return asyncio.wrap_future(result)


async def wait_for_cleanup(work, timeout):
    """将回调取消与调用方取消隔离。外层取消或超时仍传给回调。"""
    worker = asyncio.ensure_future(work)
    try:
        async with asyncio.timeout(timeout):
            await asyncio.wait((worker,))
    except (asyncio.CancelledError, TimeoutError):
        worker.cancel()
        # 超时任务可能自行处理取消后再抛异常，取回结果避免遗留未观察的异常。
        if isinstance(worker, asyncio.Task):
            _background_tasks.add(worker)
            worker.add_done_callback(_background_tasks.discard)
        worker.add_done_callback(_observe_cleanup)
        if not worker.done():
            await asyncio.sleep(0)  # 先让协作取消的回调执行 finally，再清理其注册信息。
        raise
    try:
        return worker.result()
    except asyncio.CancelledError as exc:
        raise RuntimeError('卸载回调内部的任务被取消') from exc


def _observe_cleanup(worker):
    if not worker.cancelled():
        worker.exception()
