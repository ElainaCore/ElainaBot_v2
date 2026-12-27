"""面板重启优先走框架生命周期，没有应用实例时由外部脚本接管。"""

import os
import subprocess
import sys
import threading
from pathlib import Path

from aiohttp import web

from core.application import close_console_window, get_app, request_restart
from core.base.restart import stop_child_processes

_base_dir: Path | None = None
_IS_WINDOWS = sys.platform == 'win32'


def set_context(base_dir: str):
    global _base_dir
    _base_dir = Path(base_dir).resolve()


# 使用命令行参数传入入口路径，避免将路径拼接进 Python 源码。
_RESTARTER = """import os, subprocess, sys, time

command = [sys.executable, sys.argv[1]]
if sys.platform == 'win32':
    time.sleep(3)
    subprocess.Popen(command, creationflags=subprocess.CREATE_NEW_CONSOLE)
    time.sleep(1)
else:
    time.sleep(1)
try:
    os.remove(__file__)
except OSError:
    pass
if sys.platform != 'win32':
    os.execv(sys.executable, command)
"""


def _exit_windows():
    close_console_window()
    os._exit(0)


def _restart_without_app(base_dir: Path):
    script = base_dir / 'data' / 'bot_restarter.py'
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(_RESTARTER, encoding='utf-8')
    stop_child_processes()
    command = [sys.executable, str(script), str(base_dir / 'main.py')]
    if _IS_WINDOWS:
        subprocess.Popen(command, cwd=base_dir, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        threading.Timer(1, _exit_windows).start()
    else:
        subprocess.Popen(command, cwd=base_dir, start_new_session=True)


async def handle_restart(request: web.Request):
    if not request_restart():
        if get_app() is not None:
            return web.json_response({'success': False, 'message': '框架正在关闭，无法重启'}, status=503)
        if _base_dir is None or not (_base_dir / 'main.py').is_file():
            return web.json_response({'success': False, 'error': 'main.py 不存在'})
        try:
            _restart_without_app(_base_dir)
        except Exception as exc:
            return web.json_response({'success': False, 'error': str(exc)})
    return web.json_response({'success': True, 'message': '正在重启...'})
