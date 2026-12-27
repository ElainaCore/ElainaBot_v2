"""手动更新框架依赖。只发布通过独立解释器检查的新目录。"""

import asyncio
import importlib.metadata as metadata
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from uuid import uuid4

from packaging.version import Version

from core.base import pip_helper as pip

log = logging.getLogger('ElainaBot.web.dependencies')

# -I -S 排除用户环境、PYTHONPATH 和原有 site-packages，避免缺包时误用运行中的版本。
_PROBE = """
import sys
sys.path.insert(0, sys.argv[1])
import httpx, packaging.requirements, psutil, websockets, yaml
from aiohttp import BodyPartReader, ClientPayloadError, ClientSession, ClientTimeout, WSMsgType, web
from aiohttp.helpers import get_env_proxy_for_url
from aiohttp.http_exceptions import BadHttpMessage
from aiohttp.web import AppRunner, TCPSite
from aiohttp.web_request import FileField
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from dotenv import load_dotenv
from yarl import URL
"""


class DependencyUpdateError(Exception):
    """可以直接展示给面板的错误。"""


def _install(root: Path, stage: Path, cancel: threading.Event) -> Path:
    manifest = root / 'requirements.txt'
    if not manifest.is_file():
        raise DependencyUpdateError('未找到框架 requirements.txt')
    for index, mirror in enumerate(pip._mirror_attempts()):
        # 每次尝试使用空目录，失败的镜像可能已写入部分文件。
        target = stage / str(index)
        args = ['--upgrade', '--no-compile', '-r', str(manifest)]
        cmd = pip._build_cmd(args, mirror, False, target=str(target))
        code, reason = pip._pip_install_sync(cmd, '框架依赖更新', '准备独立环境', cancel=cancel)
        if code == 0:
            return target
        log.warning('依赖更新失败 (pip %s): %s', code, re.sub(r'https?://\S+', '[源地址]', reason)[-500:])
    raise DependencyUpdateError('依赖安装失败，请检查镜像源和安装日志后重试。当前环境未改变。')


def _verify(target: Path) -> bool:
    """返回是否有版本变化。先验证独立目录，再与当前进程实际可见的版本比较。"""
    probe = subprocess.run(
        [sys.executable, '-I', '-B', '-S', '-c', _PROBE, str(target)],
        capture_output=True, encoding='utf-8', errors='replace', timeout=30,
    )
    if probe.returncode:
        log.warning('依赖导入检查失败: %s', probe.stderr[-600:])
        raise DependencyUpdateError('新版依赖未通过导入检查，已保留原环境。')
    changed = False
    for dist in metadata.distributions(path=[str(target)]):
        try:
            installed = Version(metadata.version(dist.name))
        except metadata.PackageNotFoundError:
            changed = True
            continue
        candidate = Version(dist.version)
        if candidate < installed:
            raise DependencyUpdateError(f'{dist.name} 将从 {installed} 降至 {candidate}，已取消更新。请检查镜像源。')
        changed |= candidate > installed
    return changed


def prepare_dependencies(root: Path, cancel: threading.Event) -> bool:
    """新目录及版本标记均在同一卷上切换，任何失败都不会覆盖原有环境。"""
    directory = pip.framework_env_root(root)
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory, prefix='prepare-', ignore_cleanup_errors=True) as sample:
        stage = Path(sample)
        target = _install(root, stage, cancel)
        if cancel.is_set():
            raise asyncio.CancelledError
        changed = _verify(target)
        if cancel.is_set():
            raise asyncio.CancelledError
        current = directory / 'current'
        if not changed and not current.exists():
            return False
        # 再次更新时以最后一次校验结果为准，包括撤回此前尚未生效的版本。
        destination = directory / f'env-{uuid4().hex}' if changed else pip._ACTIVE_ENV
        if destination is None:
            current.unlink(missing_ok=True)
        else:
            marker = stage / 'current'
            marker.write_text(destination.name, encoding='ascii')
            if changed:
                target.rename(destination)
            try:
                os.replace(marker, current)
            except OSError:
                if changed:
                    shutil.rmtree(destination, ignore_errors=True)
                raise

    # 保留当前运行版和待启用版，旧目录只在手动更新时回收，避免增加启动耗时。
    for previous in directory.glob('env-*'):
        if previous not in (destination, pip._ACTIVE_ENV) and re.fullmatch(r'env-[0-9a-f]{32}', previous.name):
            shutil.rmtree(previous, ignore_errors=True)
    return changed


class DependencyUpdate:
    def __init__(self, root: Path):
        self.root = root
        self._cancel = threading.Event()
        self._job: asyncio.Future | None = None
        self._report('idle', '', False)

    def _report(self, stage, message, restart_required):
        self.status = {
            'stage': stage, 'message': message,
            'is_updating': stage == 'running', 'restart_required': restart_required,
        }

    def start(self, reservation):
        self._cancel.clear()
        pending = self.status['restart_required']
        self._report('running', '正在后台安装并校验依赖，机器人照常运行。', pending)
        try:
            self._job = asyncio.get_running_loop().run_in_executor(None, self._run, reservation, pending)
        except BaseException:
            reservation.close()
            self._report('failed', '依赖更新任务启动失败', pending)
            raise

    def _run(self, reservation, pending):
        with reservation:
            try:
                changed = prepare_dependencies(self.root, self._cancel)
            except asyncio.CancelledError:
                self._report('failed', '依赖更新已取消', pending)
            except DependencyUpdateError as exc:
                self._report('failed', str(exc), pending)
            except Exception:
                log.exception('准备框架依赖失败')
                self._report('failed', '依赖更新失败，请查看框架日志。当前环境未改变。', pending)
            else:
                message = '框架依赖已更新，下次重启时生效。' if changed else '框架依赖已是最新版本。'
                self._report('completed', message, changed)

    async def stop(self, app):
        if self._job and not self._job.done():
            self._cancel.set()
            await asyncio.shield(self._job)
