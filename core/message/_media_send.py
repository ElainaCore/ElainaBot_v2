"""媒体发送 / 保存 Mixin — URL 下载、本地保存、媒体载荷发送"""

import asyncio
import hashlib
import os
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from core.base.logger import FRAMEWORK, get_logger
from core.base.tasks import finish_in_thread, spawn
from core.message._http import (
    _MAX_MEDIA_DOWNLOAD,
    MessageType,
    _msg_seq,
)
from core.message.media import CHUNK_THRESHOLD, _resolve_upload_ep, upload_local_file, upload_media_bytes, upload_media_via_url
from core.message.response import extract_message_id
from core.message.silk import convert_to_silk, local_silk_file, voice_input
from core.message.voice import split_voice
from core.network.api_errors import report_http_error
from core.network.http_compat import ResponseTooLargeError

log = get_logger(FRAMEWORK, '消息发送')
_VOICE_TOO_LONG = '40093013'


class _MediaSendMixin:
    """媒体发送 Mixin"""

    _MEDIA_TYPE_NAMES = {1: '图片', 2: '视频', 3: '语音', 4: '文件'}
    _MEDIA_TYPE_EXTS = {1: '.png', 2: '.mp4', 3: '.silk', 4: '.dat'}

    # 宿主类 (MessageSender) 提供的属性/方法声明
    _appid: str
    _ensure_client: Callable[[], Awaitable[Any]]

    def _maybe_auto_recall(self, event, data, delay):
        if delay and data:
            mid = extract_message_id(data)
            if mid:
                spawn(self._auto_recall(event, mid, delay))

    async def download_media(self, url: str, *, silent: bool = False):
        try:
            client = await self._ensure_client()
            resp = await client.get(url, max_response_bytes=_MAX_MEDIA_DOWNLOAD)
            if resp.status_code >= 400:
                report_http_error(resp, 'GET', url, self._appid)
            return resp.content
        except ResponseTooLargeError as e:
            if not silent:
                log.warning(f'[{self._appid}] 媒体过大, 已终止下载: {e}')
            return None
        except Exception as e:
            if not silent:
                log.warning(f'[{self._appid}] 下载媒体失败: {e}')
            return None

    def _report_voice_failure(self, reason, *, event=None, url=None):
        response = getattr(event, 'error', None) if event is not None else None
        message = f'[{self._appid}] 语音发送失败: {reason}'
        self._report_send_error(message, response, {'url': url} if url else None)

    @staticmethod
    def _is_voice_too_long(response):
        return isinstance(response, dict) and any(
            str(response.get(key, '')) == _VOICE_TOO_LONG
            for key in ('code', 'err_code')
        )

    async def _send_media(
        self,
        event,
        data,
        file_type,
        content,
        *,
        file_name=None,
        auto_delete_time=None,
        target_user_id=None,
        target_group_id=None,
        msg_id=None,
        max_try: int = 1,
    ):
        upload_ep = _resolve_upload_ep(target_group_id, target_user_id, event)
        if not upload_ep:
            if file_type == 3:
                self._report_voice_failure('无法解析媒体上传路径', event=event)
            return None

        # 网络地址: 优先直接将 URL 传给 QQ API 上传，失败则回退下载后上传
        is_url = isinstance(data, str) and data.startswith(('http://', 'https://'))
        original_url = data if is_url else None
        type_name = self._MEDIA_TYPE_NAMES.get(file_type, '媒体')
        file_info = None
        send_options = dict(auto_delete_time=auto_delete_time, target_user_id=target_user_id, target_group_id=target_group_id, msg_id=msg_id)

        # URL 默认交给 QQ 处理；只有语音明确返回“时长超限”时才下载并分段。
        response = None
        if is_url and file_type == 3:
            for _ in range(max_try):
                file_info, response = await upload_media_via_url(
                    self,
                    event,
                    data,
                    file_type,
                    file_name=file_name,
                    target_user_id=target_user_id,
                    target_group_id=target_group_id,
                    return_response=True,
                )
                if file_info:
                    break
                if self._is_voice_too_long(response):
                    break
        elif is_url:
            for _ in range(max_try):
                file_info = await upload_media_via_url(
                    self,
                    event,
                    data,
                    file_type,
                    file_name=file_name,
                    target_user_id=target_user_id,
                    target_group_id=target_group_id,
                )
                if file_info:
                    break
            if not file_info:
                data = await self.download_media(data, silent=False)

        if file_type == 3 and not file_info:
            uploads = await self._prepare_voice_input(
                event, data, upload_ep, file_name, original_url, self._is_voice_too_long(response),
            )
            result = None
            for index, (info, label) in uploads:
                sent = await self._send_media_payload(event, info, content if index == 0 else '', media_label=label, **send_options)
                if sent is not None:
                    result = sent
            return result
        upload = await self._prepare_media(event, data, file_type, upload_ep, file_name, file_info, original_url, type_name)
        if upload:
            info, label = upload
            return await self._send_media_payload(event, info, content, media_label=label, **send_options)
        return None

    async def _prepare_voice_input(self, event, data, upload_ep, file_name, url, split):
        buffered = isinstance(data, bytes)
        if url:
            size = _MAX_MEDIA_DOWNLOAD
        elif buffered:
            size = len(data)
        elif isinstance(data, str):
            try:
                size = await asyncio.to_thread(os.path.getsize, data)
            except (ValueError, OSError):
                self._report_voice_failure('无法读取本地语音文件', event=event)
                return []
        else:
            self._report_voice_failure('语音数据无效', event=event)
            return []
        async with voice_input(size, buffered=buffered) as admitted:
            if not admitted:
                self._report_voice_failure('等待转换的语音数据已达上限', event=event)
                return []
            if url:
                data = await self.download_media(url, silent=True)
                if not isinstance(data, bytes):
                    self._report_voice_failure('URL直传与本地下载均失败', event=event, url=url)
                    return []
                if split:
                    parts = await finish_in_thread(split_voice, data)
                    if parts and len(parts) > 1:
                        uploads = []
                        for index, part in enumerate(parts):
                            upload = await self._prepare_voice_bytes(event, part, upload_ep, file_name, None)
                            if upload:
                                uploads.append((index, upload))
                        if uploads:
                            return uploads
            elif not buffered:
                try:
                    with tempfile.TemporaryDirectory(prefix='elaina-silk-') as directory:
                        path = await finish_in_thread(local_silk_file, data, Path(directory) / 'output.silk')
                        size = await asyncio.to_thread(os.path.getsize, path)
                        if size > CHUNK_THRESHOLD:
                            info, label = await upload_local_file(self, path, size, upload_ep, file_type=3, file_name=file_name or 'voice.silk', event=event)
                            if not info:
                                self._report_voice_failure('本地上传失败', event=event)
                                return []
                            return [(0, (info, label))]
                        data = await finish_in_thread(self._read_voice_file, path, size)
                except (ValueError, OSError, RuntimeError) as error:
                    self._report_voice_failure(str(error), event=event)
                    return []
            upload = await self._prepare_voice_bytes(event, data, upload_ep, file_name, url)
            return [(0, upload)] if upload else []

    async def _prepare_voice_bytes(self, event, data, upload_ep, file_name, url):
        converted = await convert_to_silk(data)
        if not isinstance(converted, bytes):
            self._report_voice_failure('语音转换失败', event=event, url=url)
            return None
        return await self._prepare_media(event, converted, 3, upload_ep, file_name, None, url, '语音')

    @staticmethod
    def _read_voice_file(path, size):
        with open(path, 'rb') as source:
            data = source.read(size + 1)
        if len(data) != size:
            raise OSError('语音文件在读取期间发生变化')
        return data

    async def _prepare_media(self, event, data, file_type, upload_ep, file_name, file_info, original_url, type_name):
        if not file_info and not isinstance(data, bytes):
            if original_url or file_type == 3:
                reason = 'URL直传与本地下载均失败' if original_url else '语音数据无效'
                if file_type == 3:
                    self._report_voice_failure(reason, event=event, url=original_url)
                else:
                    log.warning(f'[{self._appid}] {type_name}发送失败: URL直传与本地下载均失败 (url={original_url}, resp={event.error if event else None})')
            return None

        if original_url:
            media_label = f'[{type_name}]{original_url.split("?", 1)[0]}'
        else:
            media_label = await self._save_media(data, file_type)

        if not file_info:
            file_info = await upload_media_bytes(self, data, file_type, upload_ep, file_name=file_name, event=event)
        if not file_info:
            if original_url or file_type == 3:
                reason = 'URL直传与本地上传均失败' if original_url else '本地上传失败'
                if file_type == 3:
                    self._report_voice_failure(reason, event=event, url=original_url)
                else:
                    log.warning(f'[{self._appid}] {type_name}发送失败: URL直传与本地上传均失败 (url={original_url}, resp={event.error if event else None})')
            return None
        return file_info, media_label

    async def _save_media(self, data, file_type):
        """保存到 data/media/, MD5 去重"""
        type_name = self._MEDIA_TYPE_NAMES.get(file_type, '媒体')
        if not self._media_dir:
            return f'[{type_name}]'
        try:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(None, self._save_media_sync, data, file_type, type_name)
        except Exception as e:
            log.debug(f'[媒体保存] {e}')
            return f'[{type_name}]'

    def _save_media_sync(self, data, file_type, type_name):
        ext = self._MEDIA_TYPE_EXTS.get(file_type, '.dat')
        md5 = hashlib.md5(data).hexdigest()
        filename = f'{md5}{ext}'
        filepath = os.path.join(self._media_dir, filename)
        if not os.path.exists(filepath):
            self._write_file_sync(filepath, data)
        return f'[{type_name}]/api/media/{filename}'

    @staticmethod
    def _read_file_sync(path):
        with open(path, 'rb') as f:
            return f.read()

    @staticmethod
    def _write_file_sync(path, data):
        with open(path, 'wb') as f:
            f.write(data)

    async def _send_media_payload(
        self,
        event,
        file_info,
        content,
        auto_delete_time=None,
        *,
        target_user_id=None,
        target_group_id=None,
        msg_id=None,
        media_label='',
    ):
        proactive = bool(target_user_id or target_group_id)
        payload = {
            'msg_type': MessageType.MSG_TYPE_MEDIA,
            'msg_seq': _msg_seq(),
            'content': content or '',
            'media': {'file_info': file_info},
        }
        if not proactive:
            _set_msg_or_event_id(payload, event)
        elif msg_id:
            payload['msg_id'] = msg_id
        if target_group_id:
            endpoint = f'/v2/groups/{target_group_id}/messages'
        elif target_user_id:
            endpoint = f'/v2/users/{target_user_id}/messages'
        else:
            endpoint = event.reply_endpoint
        if not endpoint:
            return None
        success, data = await self._send_with_error_handling(endpoint, payload, event, content, media_label=media_label)
        if success:
            self._maybe_auto_recall(event, data, auto_delete_time)
        return data

    async def _auto_recall(self, event, message_id, delay):
        try:
            await asyncio.sleep(delay)
            await self.recall(event, message_id)
        except Exception as e:
            log.debug(f'自动撤回失败: {e}')


# ==================== 模块级辅助 ====================


def _set_msg_or_event_id(payload, event):
    if event.needs_msg_id and event.message_id:
        payload['msg_id'] = event.message_id
    elif event.needs_event_id:
        payload['event_id'] = event.event_id or ''
