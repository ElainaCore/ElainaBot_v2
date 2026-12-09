"""可在后台自动更新机器人数据库中的全部群资料。"""

import asyncio
import contextlib
import json
import logging
import os
import tempfile
from pathlib import Path

from core.base.logger import now_str
from core.base.tasks import finish_before_cancel

log = logging.getLogger('ElainaBot.group_info_refresh')

_INTERVAL_SECONDS = 6 * 60 * 60
_GROUPS_PER_MINUTE = 20
_BETWEEN_GROUPS_SECONDS = 60 / _GROUPS_PER_MINUTE


class GroupInfoRefreshService:
    def __init__(self, application, state_path):
        self._application = application
        self._state_path = Path(state_path)
        self._task = None
        self._wake = asyncio.Event()
        self._settings_lock = asyncio.Lock()
        self.group_update_lock = asyncio.Lock()
        self._next_group_at = 0.0
        self._state = {
            'enabled': False,
            'running': False,
            'total': 0,
            'completed': 0,
            'failed': 0,
            'error': '',
            'last_started': '',
            'last_completed': '',
            'interval_seconds': _INTERVAL_SECONDS,
            'groups_per_minute': _GROUPS_PER_MINUTE,
        }

    async def start(self):
        if self._task:
            return
        try:
            settings = await asyncio.to_thread(self._read_settings)
            self._state['enabled'] = bool(settings.get('enabled'))
        except (OSError, ValueError) as exc:
            log.warning('读取群资料定时更新设置失败: %s', exc)
        self._task = asyncio.create_task(self._run(), name='group-info-refresh')

    async def stop(self):
        if not self._task:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    def snapshot(self):
        return dict(self._state)

    async def set_enabled(self, enabled):
        async with self._settings_lock:
            if enabled == self._state['enabled']:
                return self.snapshot()
            await finish_before_cancel(asyncio.create_task(self._save_enabled(enabled)))
            return self.snapshot()

    async def _save_enabled(self, enabled):
        await asyncio.to_thread(self._write_settings, enabled)
        self._state['enabled'] = enabled
        self._wake.set()

    async def _run(self):
        while True:
            self._wake.clear()
            if not self._state['enabled']:
                await self._wake.wait()
                continue
            await self._refresh_all_groups()
            if self._state['enabled']:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=_INTERVAL_SECONDS)

    async def _refresh_all_groups(self):
        self._state.update({
            'running': True,
            'total': 0,
            'completed': 0,
            'failed': 0,
            'error': '',
            'last_started': now_str(),
        })
        try:
            targets = []
            for appid, bot in tuple(self._application._bots.items()):
                try:
                    rows = await bot.log_service.db_fetch_all(
                        "SELECT group_id FROM groups_users WHERE group_id<>'' ORDER BY group_id"
                    )
                except Exception:
                    log.exception('[%s] 读取群列表失败', appid)
                    self._state['error'] = '部分机器人群列表读取失败，请查看框架日志'
                    continue
                targets.append((appid, bot, [row['group_id'] for row in rows]))
            self._state['total'] = sum(len(groups) for _, _, groups in targets)

            loop = asyncio.get_running_loop()
            for appid, bot, groups in targets:
                for index, group_id in enumerate(groups):
                    if not self._state['enabled'] or self._wake.is_set():
                        return
                    if self._application._bots.get(appid) is not bot:
                        self._state['failed'] += len(groups) - index
                        self._state['completed'] += len(groups) - index
                        break
                    delay = self._next_group_at - loop.time()
                    if delay > 0:
                        try:
                            await asyncio.wait_for(self._wake.wait(), timeout=delay)
                            return
                        except TimeoutError:
                            pass
                    try:
                        async with self.group_update_lock:
                            if not self._state['enabled'] or self._wake.is_set():
                                return
                            exists = await bot.log_service.db_fetch_value(
                                'SELECT 1 FROM groups_users WHERE group_id=?', (group_id,)
                            )
                            if exists:
                                self._next_group_at = loop.time() + _BETWEEN_GROUPS_SECONDS
                                result = await bot.sender.refresh_group_info(group_id)
                                if result.get('group_info') is None and result.get('bot_state') is None:
                                    self._state['failed'] += 1
                    except Exception:
                        self._state['failed'] += 1
                        log.exception('[%s] 更新群资料失败', appid)
                    self._state['completed'] += 1
        finally:
            self._state['running'] = False
            self._state['last_completed'] = now_str()

    def _read_settings(self):
        try:
            value = json.loads(self._state_path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {}
        if not isinstance(value, dict):
            raise ValueError('定时更新配置必须为对象')
        return value

    def _write_settings(self, enabled):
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
                json.dump({'enabled': enabled}, file, ensure_ascii=False, indent=2)
            os.replace(temporary, self._state_path)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
