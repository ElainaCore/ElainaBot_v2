"""框架自动更新调度：通知和更新流程复用 FrameworkUpdater。"""

import asyncio
import json
import logging
import os
from pathlib import Path
from uuid import uuid4

from core.base.config import cfg
from core.message._http import MSG_TYPE_TEXT

log = logging.getLogger('ElainaBot.auto_update')
_DEFAULT_INTERVAL = 600


class AutoUpdateService:
    def __init__(self, base_dir, app):
        self._app = app
        self._task = None
        self._running = False
        self._check_error = None
        self._pending = Path(base_dir) / 'data' / 'auto_update_pending.json'

    def start(self):
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self())

    def stop(self):
        if self._task:
            self._task.cancel()
            self._task = None

    async def __call__(self):
        await self._notify_pending()
        while True:
            try:
                settings = cfg.get('settings', 'auto_update') or {}
                if not settings.get('enabled', False):
                    await asyncio.sleep(10)
                    continue
                await asyncio.sleep(self._interval(settings))
                if (cfg.get('settings', 'auto_update') or {}).get('enabled', False):
                    await self._update()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception('自动更新检查失败')
                await asyncio.sleep(10)

    @staticmethod
    def _interval(settings):
        try:
            return max(60, int(settings.get('interval_seconds', _DEFAULT_INTERVAL)))
        except (TypeError, ValueError):
            return _DEFAULT_INTERVAL

    def _owner_bot(self):
        bots = getattr(self._app, '_bots', {}) or {}
        first_id = next((str(b.get('appid')) for b in cfg.get_bot_configs() if b.get('appid') and b.get('enabled', True)), None)
        bot = bots.get(first_id) if first_id else None
        bot = bot or (next(iter(bots.values())) if bots else None)
        owner = next((str(x).strip() for x in (getattr(bot, 'owner_ids', []) or []) if str(x).strip()), '') if bot else ''
        return bot, owner

    async def _notify(self, text):
        bot, owner = self._owner_bot()
        if not bot or not owner:
            log.warning('自动更新通知跳过: 未找到第一个机器人的主人')
            return False
        try:
            delivered, response, _ = await bot.sender.send_to_user(owner, text, msg_type=MSG_TYPE_TEXT, skip_suffix=True)
            if not delivered:
                log.warning('自动更新通知未送达: %s', response)
            return delivered
        except Exception:
            log.exception('自动更新通知发送失败')
            return False

    async def _update(self):
        if self._running:
            return
        from web.tools._updater.handlers import _get_updater

        updater = _get_updater()
        if updater.get_progress().get('is_updating'):
            return
        self._running = True
        try:
            check = await updater.check_for_updates()
            error = check.get('error')
            if error and error != self._check_error:
                log.warning(f'自动更新检查失败: {error}')
            elif not error and self._check_error:
                log.info('自动更新检查已恢复')
            self._check_error = error
            if error or not check.get('has_update'):
                return
            latest = check.get('latest_version', '')
            changes = '\n'.join(
                f'- {((item.get("commit") or {}).get("message") or "").splitlines()[0]}'
                for item in (check.get('changelog') or [])[:5]
                if ((item.get('commit') or {}).get('message') or '').strip()
            ) or '暂无提交说明'
            await self._notify(f'发现框架更新：{check.get("current_version", "未知")} → {latest}\n更新内容：\n{changes}\n正在备份并更新。')
            result = await updater.update_to_version(latest, skip_backup=False, auto_restart=False)
            if not result.get('success'):
                await self._notify(f'框架自动更新失败：{result.get("message", "未知错误")}')
                return
            self._pending.parent.mkdir(parents=True, exist_ok=True)
            # 上一次重启通知可能仍待送达，每次更新都保留自己的记录。
            pending = self._pending
            if pending.exists():
                pending = pending.with_suffix(f'.{uuid4().hex}.json')
            temp = pending.with_suffix('.tmp')
            temp.write_text(json.dumps({'version': latest, 'updated': result.get('updated', 0)}, ensure_ascii=False), encoding='utf-8')
            os.replace(temp, pending)
            await self._notify(f'框架更新完成：{latest}，更新 {result.get("updated", 0)} 个文件，即将重启。')
            if not self._app.request_restart():
                log.warning('更新完成，当前应用无法自动重启，请手动重启')
        finally:
            self._running = False

    async def _notify_pending(self):
        records = self._pending.parent.glob(f'{self._pending.stem}.*.json')
        for pending in (self._pending, *records):
            try:
                data = json.loads(pending.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            if await self._notify(f'框架已启动。此前的更新记录为版本 {data.get("version", "未知")}，更新 {data.get("updated", 0)} 个文件。'):
                try:
                    pending.unlink(missing_ok=True)
                except OSError as e:
                    log.warning('更新通知已送达，待通知记录清理失败: %s', e)
