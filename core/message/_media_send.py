"""媒体发送 / 保存 Mixin — URL 下载、本地保存、媒体载荷发送"""

import asyncio
import hashlib
import os
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from core.base.logger import FRAMEWORK, get_logger
from core.base.tasks import finish_in_thread
from core.message._http import (
    _MAX_MEDIA_DOWNLOAD,
    MessageType,
    _msg_seq,
)
from core.message._status import VOICE_TOO_LONG
from core.message.media import CHUNK_THRESHOLD, MediaUpload, _resolve_upload_ep, upload_local_file, upload_media_bytes, upload_media_via_url
from core.message.media_preview import MEDIA_EXTENSIONS, MEDIA_TYPES, bind_preview
from core.message.response import extract_message_id
from core.message.silk import convert_to_silk, local_silk_file, voice_input
from core.message.voice import split_voice
from core.network.api_errors import qq_error_code, report_http_error
from core.network.http_compat import ResponseTooLargeError

log = get_logger(FRAMEWORK, '消息发送')


class _MediaSendMixin:
    """媒体发送 Mixin"""

    _MEDIA_TYPE_NAMES = MEDIA_TYPES
    _MEDIA_TYPE_EXTS = MEDIA_EXTENSIONS

    # 宿主类 (MessageSender) 提供的属性/方法声明
    _appid: str
    _ensure_client: Callable[[], Awaitable[Any]]
    _recall_tasks: set[asyncio.Task] | None

    def _maybe_auto_recall(self, event, data, delay):
        tasks = self._recall_tasks
        if not delay or tasks is None or not (mid := extract_message_id(data)):
            return
        # 等待期间只需撤回地址和日志来源。分发结束后 Event 会被清理或复用。
        template = getattr(event, 'recall_endpoint', '')
        if template:
            task = asyncio.create_task(self._auto_recall(template, mid, getattr(event, '_reply_plugin_name', ''), delay))
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    async def download_media(self, url: str, *, silent: bool = False):
        try:
            client = await self._ensure_client()
            resp = await client.get(url, max_response_bytes=_MAX_MEDIA_DOWNLOAD)
            if not 200 <= resp.status_code < 300:
                report_http_error(resp, 'GET', url, self._appid)
                return None
            return resp.content
        except ResponseTooLargeError as e:
            if not silent:
                log.warning(f'[{self._appid}] 媒体过大, 已终止下载: {e}')
            return None
        except Exception as e:
            if not silent:
                log.warning(f'[{self._appid}] 下载媒体失败: {e}')
            return None

    def _report_voice_failure(self, reason, *, upload, url=None):
        message = f'[{self._appid}] 语音发送失败: {reason}'
        self._report_send_error(message, upload.error, {'url': url} if url else None)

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
        # 部分生命周期事件只有群 ID，不能被动回复，避免无效的转码和上传。
        if not (target_user_id or target_group_id) and getattr(event, 'reply_endpoint', None) == '':
            return None
        upload = MediaUpload(_resolve_upload_ep(target_group_id, target_user_id, event))
        uploads = await self._prepare_uploads(upload, data, file_type, file_name, max_try)
        # 在进入发送 Hook 前发布本次结果，避免嵌套或并发回复共用上传中间状态。
        if event is not None:
            event.error = None if uploads else upload.error
        result = None
        for index, (info, label) in uploads:
            sent = await self._send_media_payload(
                event, info, content if index == 0 else '', media_label=label,
                auto_delete_time=auto_delete_time, target_user_id=target_user_id,
                target_group_id=target_group_id, msg_id=msg_id,
            )
            if sent is not None:
                result = sent
        return result

    async def _prepare_uploads(self, upload, data, file_type, file_name, max_try):
        if not upload.media_upload_endpoint:
            if file_type == 3:
                self._report_voice_failure('无法解析媒体上传路径', upload=upload)
            return []

        url = data if isinstance(data, str) and data.startswith(('http://', 'https://')) else None
        if file_type == 4 and isinstance(data, str):
            # 文件 URL 只走直传，避免下载任意大小的文件。
            if url:
                info = await upload_media_via_url(self, upload, url, file_type, file_name=file_name)
                return [(0, (info, ''))] if info else []
            try:
                size = await asyncio.to_thread(os.path.getsize, data)
                file_name = file_name or os.path.basename(data)
                if size > CHUNK_THRESHOLD:
                    info, label = await upload_local_file(self, data, size, upload.media_upload_endpoint, file_name=file_name, event=upload)
                    return [(0, (info, label))] if info else []
                data = await asyncio.to_thread(self._read_file_sync, data)
            except (OSError, ValueError):
                return []

        # 图片、视频和语音直传失败后可下载到本地再上传一次。
        if url and max_try > 0:
            info = await upload_media_via_url(self, upload, url, file_type, file_name=file_name)
            if info:
                type_name = self._MEDIA_TYPE_NAMES.get(file_type, '媒体')
                return [(0, (info, f'[{type_name}]{url.split("?", 1)[0]}'))]
        if file_type == 3:
            return await self._prepare_voice_input(upload, data, file_name, url)
        if url:
            data = await self.download_media(url, silent=False)
        prepared = await self._prepare_media(upload, data, file_type, file_name, url)
        return [(0, prepared)] if prepared else []

    async def _prepare_voice_input(self, upload, data, file_name, url):
        buffered = isinstance(data, bytes)
        if url:
            size = _MAX_MEDIA_DOWNLOAD
        elif buffered:
            size = len(data)
        elif isinstance(data, str):
            try:
                size = await asyncio.to_thread(os.path.getsize, data)
            except (ValueError, OSError):
                self._report_voice_failure('无法读取本地语音文件', upload=upload)
                return []
        else:
            self._report_voice_failure('语音数据无效', upload=upload)
            return []
        async with voice_input(size, buffered=buffered) as admitted:
            if not admitted:
                self._report_voice_failure('等待转换的语音数据已达上限', upload=upload)
                return []
            if url:
                data = await self.download_media(url, silent=True)
                if not isinstance(data, bytes):
                    self._report_voice_failure('URL直传与本地下载均失败', upload=upload, url=url)
                    return []
                if qq_error_code(upload.error) == VOICE_TOO_LONG:
                    parts = await finish_in_thread(split_voice, data)
                    if parts and len(parts) > 1:
                        uploads = []
                        for index, part in enumerate(parts):
                            prepared = await self._prepare_voice_bytes(upload, part, file_name, None)
                            if prepared:
                                uploads.append((index, prepared))
                        if uploads:
                            return uploads
            elif not buffered:
                try:
                    with tempfile.TemporaryDirectory(prefix='elaina-silk-') as directory:
                        path = await finish_in_thread(local_silk_file, data, Path(directory) / 'output.silk')
                        size = await asyncio.to_thread(os.path.getsize, path)
                        if size > CHUNK_THRESHOLD:
                            info, label = await upload_local_file(self, path, size, upload.media_upload_endpoint, file_type=3, file_name=file_name or 'voice.silk', event=upload)
                            if not info:
                                self._report_voice_failure('本地上传失败', upload=upload)
                                return []
                            return [(0, (info, label))]
                        data = await finish_in_thread(self._read_voice_file, path, size)
                except (ValueError, OSError, RuntimeError) as error:
                    self._report_voice_failure(str(error), upload=upload)
                    return []
            prepared = await self._prepare_voice_bytes(upload, data, file_name, url)
            return [(0, prepared)] if prepared else []

    async def _prepare_voice_bytes(self, upload, data, file_name, url):
        converted = await convert_to_silk(data)
        if not isinstance(converted, bytes):
            self._report_voice_failure('语音转换失败', upload=upload, url=url)
            return None
        return await self._prepare_media(upload, converted, 3, file_name, url)

    @staticmethod
    def _read_voice_file(path, size):
        with open(path, 'rb') as source:
            data = source.read(size + 1)
        if len(data) != size:
            raise OSError('语音文件在读取期间发生变化')
        return data

    async def _prepare_media(self, upload, data, file_type, file_name, original_url):
        type_name = self._MEDIA_TYPE_NAMES.get(file_type, '媒体')
        if not isinstance(data, bytes):
            if original_url:
                log.warning(f'[{self._appid}] {type_name}发送失败: URL直传与本地下载均失败 (url={original_url}, resp={upload.error})')
            return None

        media_label = await self._save_media(data, file_type)
        file_info = await upload_media_bytes(self, data, file_type, upload.media_upload_endpoint, file_name=file_name, event=upload)
        if not file_info:
            if original_url or file_type == 3:
                reason = 'URL直传与本地上传均失败' if original_url else '本地上传失败'
                if file_type == 3:
                    self._report_voice_failure(reason, upload=upload, url=original_url)
                else:
                    log.warning(f'[{self._appid}] {type_name}发送失败: URL直传与本地上传均失败 (url={original_url}, resp={upload.error})')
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
            if media_label:
                await bind_preview(self, file_info, media_label)
        return data

    async def _auto_recall(self, template, message_id, handler, delay):
        try:
            await asyncio.sleep(delay)
            await self._recall_message(template, message_id, handler)
        except Exception as e:
            log.debug(f'自动撤回失败: {e}')


# ==================== 模块级辅助 ====================


def _set_msg_or_event_id(payload, event):
    if event.needs_msg_id and event.message_id:
        payload.pop('event_id', None)
        payload['msg_id'] = event.message_id
    elif event.needs_event_id and event.event_id:
        payload.pop('msg_id', None)
        payload['event_id'] = event.event_id
