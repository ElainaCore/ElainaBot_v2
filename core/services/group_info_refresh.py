"""在后台执行一次全量群资料更新，并保存进度以便续跑。"""

import asyncio
import contextlib
import json
import logging
import os
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from core.base.retry import ExponentialBackoff
from core.base.tasks import finish_before_cancel, finish_in_thread

log = logging.getLogger('ElainaBot.group_info_refresh')

_RESUME_DELAY_SECONDS = 20
_GROUPS_PER_SECOND = 25
_BETWEEN_GROUPS_SECONDS = 1 / _GROUPS_PER_SECOND
_RESULTS_PER_SYNC = 25
_RESULTS = ('updated', 'failed', 'skipped')


@dataclass(frozen=True)
class _RefreshProgress:
    started_at: float = field(default_factory=time.time)
    finished_at: float = 0
    groups: dict[str, dict[str, str]] = field(default_factory=dict)
    checkpoint: str = field(default_factory=lambda: uuid4().hex, init=False, compare=False)
    counts: Counter[str] = field(default_factory=Counter, init=False, compare=False)

    def __post_init__(self):
        for results in self.groups.values():
            self.counts.update(results.values())

    def record(self, appid, group_id, status):
        results = self.groups[appid]
        self.counts[results[group_id]] -= 1
        results[group_id] = status
        self.counts[status] += 1


class GroupInfoRefreshService:
    def __init__(self, application, state_path):
        self._application = application
        self._state_path = Path(state_path)
        self._journal_path = self._state_path.with_suffix('.progress.jsonl')
        self._journal_entries = 0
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
        async with self._state_lock:
            if self._journal_entries:
                try:
                    await finish_before_cancel(asyncio.create_task(self._save_state(self._enabled, self._progress)))
                except OSError:
                    log.exception('合并群资料更新进度失败，保留增量记录供下次启动恢复')

    def snapshot(self):
        progress = self._progress
        counts = progress.counts if progress else Counter()
        total = counts.total()
        return {
            'enabled': self._enabled,
            'running': self._running,
            'has_history': progress is not None,
            'resume_pending': bool(self._resume_at),
            'total': total,
            'completed': total - counts['pending'],
            'updated': counts['updated'],
            'failed': counts['failed'],
            'error': self._error,
            'last_started': datetime.fromtimestamp(progress.started_at).isoformat(sep=' ', timespec='milliseconds') if progress else '',
            'last_completed': datetime.fromtimestamp(progress.finished_at).isoformat(sep=' ', timespec='milliseconds')
            if progress and progress.finished_at
            else '',
            'groups_per_second': _GROUPS_PER_SECOND,
            'groups_per_minute': _GROUPS_PER_SECOND * 60,  # 兼容旧版面板
        }

    async def set_enabled(self, enabled, action=None):
        async with self._state_lock:
            if enabled == self._enabled and action is None:
                return self.snapshot()
            progress = self._progress
            if enabled:
                if action == 'restart' or progress is None or (progress.finished_at and action is None):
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
        self._journal_entries = 0
        self._enabled = enabled
        self._progress = progress

    async def _record_result(self, progress, appid, group_id, status):
        async with self._state_lock:
            if self._progress is not progress:
                return False
            # 同一把锁保护进度字典和后台写盘。暂停时保留最后一个在途请求的结果。
            progress.record(appid, group_id, status)
            if self._wake.is_set():
                await finish_before_cancel(asyncio.create_task(self._save_state(self._enabled, progress)))
                return False
            self._journal_entries += 1
            await finish_in_thread(self._append_result, progress.checkpoint, appid, group_id, status)
            return True

    async def _save_progress(self, previous, progress):
        async with self._state_lock:
            # 重新开始后，上一轮仍在返回的群更新结果不能覆盖新进度。
            if self._progress is not previous:
                return False
            # 完成时间和停止状态一起落盘，重启后只续跑未完成的任务。
            enabled = self._enabled and not progress.finished_at
            await finish_before_cancel(asyncio.create_task(self._save_state(enabled, progress)))
            return not self._wake.is_set()

    async def _wait_for_wake(self, delay):
        if delay > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
        return self._wake.is_set()

    async def _run(self):
        loop = asyncio.get_running_loop()
        retry = ExponentialBackoff(_RESUME_DELAY_SECONDS)
        while True:
            self._wake.clear()
            if not self._enabled:
                await self._wake.wait()
                continue

            if self._resume_at and await self._wait_for_wake(self._resume_at - loop.time()):
                continue

            self._resume_at = 0.0
            self._running = True
            self._error = ''
            try:
                await self._refresh_all_groups(self._progress)
            except OSError:
                log.exception('保存群资料更新进度失败')
                self._error = '保存群资料更新进度失败，请查看框架日志'
            else:
                retry.reset()
                continue
            finally:
                self._running = False
            if await self._wait_for_wake(retry.next_delay()):
                retry.reset()

    async def _refresh_all_groups(self, progress):
        if progress is None:
            current = _RefreshProgress()
            if not await self._save_progress(progress, current):
                return
            progress = current

        bots = dict(self._application._bots)
        groups = progress.groups.copy()
        for appid, bot in bots.items():
            try:
                rows = await bot.log_service.db_fetch_all("SELECT group_id FROM groups_users WHERE in_group=1 AND group_id<>'' ORDER BY group_id")
            except Exception:
                log.exception('[%s] 读取群列表失败', appid)
                self._error = '部分机器人群列表读取失败，请查看框架日志'
                continue
            if self._wake.is_set():
                return
            # 续跑时按当前在群名单重建队列，避免旧进度把已退群的群带回来。
            previous = progress.groups.get(appid, {})
            results = {}
            for row in rows:
                group_id = str(row['group_id'])
                results[group_id] = 'updated' if previous.get(group_id) == 'updated' else 'pending'
            groups[appid] = results

        current = replace(progress, groups=groups)
        if self._wake.is_set() or not await self._save_progress(progress, current):
            return
        progress = current
        for appid, results in groups.items():
            for group_id, status in results.items():
                if status != 'pending':
                    continue
                # Windows 上事件循环的定时器可能提前唤醒，按实际经过的时间复核间隔。
                while (delay := self._next_group_at - time.perf_counter()) > 0:
                    if await self._wait_for_wake(delay):
                        return
                async with self.group_update_lock:
                    if self._wake.is_set():
                        return
                    status = await self._refresh_group(appid, group_id)
                if not await self._record_result(progress, appid, group_id, status):
                    return

        await self._save_progress(progress, replace(progress, finished_at=time.time()))

    async def _refresh_group(self, appid, group_id):
        bot = self._application._bots.get(appid)
        if bot is None:
            return 'failed'
        try:
            # 排队期间可能已退群或被覆盖导入移除。
            in_group = await bot.log_service.db_fetch_value('SELECT 1 FROM groups_users WHERE group_id=? AND in_group=1', (group_id,))
            if not in_group:
                return 'skipped'
            self._next_group_at = time.perf_counter() + _BETWEEN_GROUPS_SECONDS
            result = await bot.sender.refresh_group_info(group_id)
            if result.get('left_group') or result.get('removed'):
                return 'skipped'
            if result.get('group_info') is not None or result.get('bot_state') is not None:
                return 'updated'
            return 'failed'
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
                not isinstance(results, dict) or any(status != 'pending' and status not in _RESULTS for status in results.values())
                for results in groups.values()
            )
        ):
            raise ValueError('群资料更新进度格式无效')
        if not finished_at and progress.get('checkpoint'):
            self._replay_results(progress['checkpoint'], groups)
        # 旧版定时任务在完成后仍会保留 enabled=true，仅保留其历史进度。
        return enabled and not finished_at, _RefreshProgress(started_at, finished_at, groups)

    def _append_result(self, checkpoint, appid, group_id, status):
        # 每群追加一行，进程中断后可重放。批量同步磁盘，避免每个群重写整个快照。
        with self._journal_path.open('a', encoding='utf-8') as file:
            file.write(json.dumps([checkpoint, appid, group_id, status], ensure_ascii=False) + '\n')
            if self._journal_entries % _RESULTS_PER_SYNC == 0:
                file.flush()
                os.fsync(file.fileno())

    def _replay_results(self, checkpoint, groups):
        with contextlib.suppress(FileNotFoundError), self._journal_path.open('rb') as file:
            for line in file:
                try:
                    entry = json.loads(line)
                except (ValueError, RecursionError):
                    # 异常关机可能只写入了最后一行的前半部分。
                    continue
                if not isinstance(entry, list) or len(entry) != 4 or entry[0] != checkpoint:
                    continue
                _, appid, group_id, status = entry
                if isinstance(appid, str) and isinstance(group_id, str) and group_id in groups.get(appid, {}) and status in _RESULTS:
                    groups[appid][group_id] = status

    def _write_state(self, enabled, progress):
        state = {'enabled': enabled}
        if progress is not None:
            state['progress'] = {
                'started_at': progress.started_at,
                'finished_at': progress.finished_at,
                'groups': progress.groups,
                'checkpoint': progress.checkpoint,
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
            # 先发布新快照。即使此时中断，旧日志也不会污染新一轮。
            with contextlib.suppress(OSError):
                self._journal_path.unlink()
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
