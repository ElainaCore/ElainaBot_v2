"""重启流程共享工具。"""

import contextlib

import psutil

RESTART_RECOVERY_ENV = 'ELAINABOT_RESTART_RECOVERY'


def stop_child_processes(timeout: float = 3, *, parent_pid: int | None = None) -> list[int]:
    """停止指定进程的全部后代，默认以当前进程为根。"""
    try:
        parent = psutil.Process() if parent_pid is None else psutil.Process(parent_pid)
        children = parent.children(recursive=True)
    except psutil.Error:
        return []

    for process in reversed(children):
        with contextlib.suppress(psutil.Error):
            process.terminate()
    _, alive = psutil.wait_procs(children, timeout=timeout)
    for process in alive:
        with contextlib.suppress(psutil.Error):
            process.kill()
    if alive:
        psutil.wait_procs(alive, timeout=1)
    return [process.pid for process in children]
