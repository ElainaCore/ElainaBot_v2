"""在后台更新机器人数据库中的全部群资料，并保存每轮进度。"""

import asyncio
import contextlib
import json
import logging
import os
import tempfile
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from core.base.tasks import finish_before_cancel

log = logging.getLogger('ElainaBot.group_info_refresh')

_INTERVAL_SECONDS = 6 * 60 * 60
_RESUME_DELAY_SECONDS = 20
_GROUPS_PER_MINUTE = 20
_BETWEEN_GROUPS_SECONDS = 60 / _GROUPS_PER_MINUTE


@dataclass(frozen=True)
class _RefreshProgress:
    started_at: float = field(default_factory=time.time)
    finished_at: float = 0
    groups: dict[str, dict[str, str]] = field(default_factory=dict)


class GroupInfoRefreshService:
    def __init__(self, application, state_path):
        self._application = application
        self._state_path = Path(state_path)
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._state_lock = asyncio.Lock()
        self.group_update_lock = asyncio.Lock()
        self._enabled = False
        self._running = False
        self._error = ''
        self._progress: _RefreshProgress | None = None
        self._resume_at = 0.0
        self._next_group_at = 0.0

    async def start(self):
        if self._task:
            return
        try:
            self._enabled, self._progress = await asyncio.to_thread(self._read_state)
        except (OSError, ValueError) as exc:
            log.warning('读取群资料更新设置或进度失败: %s', exc)
            self._error = '读取群资料更新进度失败，请查看框架日志'
        if self._enabled and self._progress and not self._progress.finished_at:
            self._resume_at = asyncio.get_running_loop().time() + _RESUME_DELAY_SECONDS
        self._task = asyncio.create_task(self._run(), name='group-info-refresh')

    async def stop(self):
        if not self._task:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    def snapshot(self):
        progress = self._progress
        statuses = [status for groups in progress.groups.values() for status in groups.values()] if progress else []
        return {
            'enabled': self._enabled,
            'running': self._running,
            'has_history': progress is not None,
            'resume_pending': bool(self._resume_at),
            'total': len(statuses),
            'completed': len(statuses) - statuses.count('pending'),
            'updated': statuses.count('updated'),
            'failed': statuses.count('failed'),
            'error': self._error,
            'last_started': datetime.fromtimestamp(progress.started_at).isoformat(sep=' ', timespec='milliseconds') if progress else '',
            'last_completed': datetime.fromtimestamp(progress.finished_at).isoformat(sep=' ', timespec='milliseconds')
            if progress and progress.finished_at
            else '',
            'interval_seconds': _INTERVAL_SECONDS,
            'groups_per_minute': _GROUPS_PER_MINUTE,
        }

    async def set_enabled(self, enabled, action=None):
        async with self._state_lock:
            if enabled == self._enabled and action is None:
                return self.snapshot()
            progress = self._progress
            if enabled:
                if action == 'restart' or progress is None:
                    progress = _RefreshProgress()
                elif progress.finished_at:
                    progress = replace(progress, finished_at=0)
                elif self._enabled and self._running and not self._wake.is_set():
                    return self.snapshot()
            await finish_before_cancel(asyncio.create_task(self._apply_request(enabled, progress)))
            return self.snapshot()

    async def _apply_request(self, enabled, progress):
        await self._save_state(enabled, progress)
        self._resume_at = 0.0
        self._error = ''
        self._wake.set()

    async def _save_state(self, enabled, progress):
        await asyncio.to_thread(self._write_state, enabled, progress)
        self._enabled = enabled
        self._progress = progress

    async def _save_progress(self, previous, progress):
        async with self._state_lock:
            # 重新开始后，上一轮仍在返回的群更新结果不能覆盖新进度。
            if self._progress is not previous:
                return False
            await finish_before_cancel(asyncio.create_task(self._save_state(self._enabled, progress)))
            return not self._wake.is_set()

    async def _wait_for_wake(self, delay):
        if delay > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
        return self._wake.is_set()

    async def _run(self):
        loop = asyncio.get_running_loop()
        while True:
            self._wake.clear()
            if not self._enabled:
                await self._wake.wait()
                continue

            progress = self._progress
            delay = 0.0
            if self._resume_at:
                delay = self._resume_at - loop.time()
            elif progress and progress.finished_at:
                delay = progress.finished_at + _INTERVAL_SECONDS - time.time()
            if await self._wait_for_wake(delay):
                continue

            self._resume_at = 0.0
            self._running = True
            self._error = ''
            try:
                await self._refresh_all_groups(progress)
            except OSError:
                log.exception('保存群资料更新进度失败')
                self._error = '保存群资料更新进度失败，请查看框架日志'
            else:
                continue
            finally:
                self._running = False
            await self._wait_for_wake(_RESUME_DELAY_SECONDS)

    async def _refresh_all_groups(self, progress):
        if progress is None or progress.finished_at:
            current = _RefreshProgress()
            if not await self._save_progress(progress, current):
                return
            progress = current

        bots = dict(self._application._bots)
        groups = {
            appid: {group_id: 'pending' if status == 'failed' else status for group_id, status in results.items()} for appid, results in progress.groups.items()
        }
        for appid, bot in bots.items():
            try:
                rows = await bot.log_service.db_fetch_all("SELECT group_id FROM groups_users WHERE group_id<>'' ORDER BY group_id")
            except Exception:
                log.exception('[%s] 读取群列表失败', appid)
                self._error = '部分机器人群列表读取失败，请查看框架日志'
                continue
            if self._wake.is_set():
                return
            results = groups.setdefault(appid, {})
            for row in rows:
                group_id = str(row['group_id'])
                if results.get(group_id) != 'updated':
                    results[group_id] = 'pending'

        current = replace(progress, groups=groups)
        if self._wake.is_set() or not await self._save_progress(progress, current):
            return
        progress = current
        loop = asyncio.get_running_loop()
        for appid, results in groups.items():
            for group_id, status in results.items():
                if status != 'pending':
                    continue
                if await self._wait_for_wake(self._next_group_at - loop.time()):
                    return
                async with self.group_update_lock:
                    if self._wake.is_set():
                        return
                    status = await self._refresh_group(appid, group_id)
                current = replace(
                    progress,
                    groups={
                        **progress.groups,
                        appid: {**progress.groups[appid], group_id: status},
                    },
                )
                if not await self._save_progress(progress, current):
                    return
                progress = current

        await self._save_progress(progress, replace(progress, finished_at=time.time()))

    async def _refresh_group(self, appid, group_id):
        bot = self._application._bots.get(appid)
        if bot is None:
            return 'failed'
        try:
            exists = await bot.log_service.db_fetch_value('SELECT 1 FROM groups_users WHERE group_id=?', (group_id,))
            if not exists:
                return 'skipped'
            self._next_group_at = asyncio.get_running_loop().time() + _BETWEEN_GROUPS_SECONDS
            result = await bot.sender.refresh_group_info(group_id)
            if result.get('group_info') is not None or result.get('bot_state') is not None:
                return 'updated'
            return 'skipped' if result.get('removed') else 'failed'
        except Exception:
            log.exception('[%s] 更新群资料失败', appid)
            return 'failed'

    def _read_state(self):
        try:
            value = json.loads(self._state_path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return False, None
        if not isinstance(value, dict):
            raise ValueError('群资料更新配置必须为对象')
        enabled = bool(value.get('enabled'))
        progress = value.get('progress')
        if progress is None:
            return enabled, None
        if not isinstance(progress, dict):
            raise ValueError('群资料更新进度必须为对象')
        started_at = progress.get('started_at')
        finished_at = progress.get('finished_at')
        groups = progress.get('groups')
        if (
            type(started_at) not in (int, float)
            or not 0 < started_at < 253402214400
            or type(finished_at) not in (int, float)
            or not 0 <= finished_at < 253402214400
            or not isinstance(groups, dict)
            or any(
                not isinstance(results, dict) or any(status not in ('pending', 'updated', 'failed', 'skipped') for status in results.values())
                for results in groups.values()
            )
        ):
            raise ValueError('群资料更新进度格式无效')
        return enabled, _RefreshProgress(started_at, finished_at, groups)

    def _write_state(self, enabled, progress):
        state = {'enabled': enabled}
        if progress is not None:
            state['progress'] = {
                'started_at': progress.started_at,
                'finished_at': progress.finished_at,
                'groups': progress.groups,
            }
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode='w',
                encoding='utf-8',
                dir=self._state_path.parent,
                prefix='group-info-refresh-',
                suffix='.tmp',
                delete=False,
            ) as file:
                temporary = file.name
                json.dump(state, file, ensure_ascii=False)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self._state_path)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
