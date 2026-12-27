#!/usr/bin/env python
"""媒体上传 / 图片尺寸检测"""

import asyncio
import base64
import contextlib
import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from core.base.logger import FRAMEWORK, get_logger
from core.base.tasks import finish_in_thread
from core.message._chunk_upload import ChunkUploader
from core.network.api_errors import report_http_error

log = get_logger(FRAMEWORK, '媒体上传')

# 分片上传阈值
CHUNK_THRESHOLD = 5 * 1024 * 1024  # 5MB
_MD5_PREFIX_SIZE = 10_002_432


def _log_upload_issue(file_type, message):
    if file_type != 3:
        log.warning(message)


@dataclass(slots=True)
class MediaUpload:
    """一次发送的上传状态，直传、下载回退和语音分段共用。"""

    media_upload_endpoint: str
    error: object = None


def _record_upload_result(event, error):
    """独立上传更新事件结果，组合上传只保留本次的首个失败原因。"""
    if event is None:
        return
    if isinstance(event, MediaUpload) and event.error is not None:
        return
    event.error = error


# ==================== 上传 ====================


async def upload_media_bytes(sender, file_bytes, file_type, endpoint, *, file_name=None, event=None):
    """上传媒体 bytes, 返回 file_info (>5MB 自动分片)"""
    if not file_bytes or not isinstance(file_bytes, bytes | str):
        _record_upload_result(event, None)
        return None
    # 大文件走分片，OpenAPI 重试统一由请求层负责。
    if isinstance(file_bytes, bytes) and len(file_bytes) > CHUNK_THRESHOLD:
        upload = _chunked_upload_from_bytes(sender, file_bytes, file_type, endpoint, file_name=file_name)
        return await _run_chunked_upload(sender, file_type, upload, event)

    req_data = {
        'srv_send_msg': False,
        'file_type': file_type,
    }
    if isinstance(file_bytes, bytes):
        req_data['file_data'] = await asyncio.get_running_loop().run_in_executor(
            None, lambda: base64.b64encode(file_bytes).decode()
        )
    elif isinstance(file_bytes, str):
        req_data['url'] = file_bytes  # 兼容使用url来发送
    if file_name:
        req_data['file_name'] = file_name
    success, resp = await sender.post_json(endpoint, req_data)
    if success and isinstance(resp, dict) and resp.get('file_info'):
        _record_upload_result(event, None)
        return resp['file_info']
    if event:
        _record_upload_result(event, resp)
    else:
        _log_upload_issue(file_type, f'[{sender._appid}] 上传失败: 无 file_info (endpoint={endpoint}, resp={resp})')
    return None


def _resolve_upload_ep(group_id=None, user_id=None, event=None):
    """解析媒体上传端点"""
    if group_id:
        return f'/v2/groups/{group_id}/files'
    if user_id:
        return f'/v2/users/{user_id}/files'
    return event.media_upload_endpoint if event else ''


async def upload_media_via_url(
    sender,
    event,
    url,
    file_type,
    *,
    file_name=None,
    target_user_id=None,
    target_group_id=None,
    return_response=False,
):
    """通过 URL 上传媒体, 返回 file_info；可选同时返回 API 响应。"""
    endpoint = _resolve_upload_ep(target_group_id, target_user_id, event)
    if not endpoint:
        _record_upload_result(event, None)
        return (None, None) if return_response else None
    req_data = {'srv_send_msg': False, 'file_type': file_type, 'url': url}
    if file_name:
        req_data['file_name'] = file_name
    success, resp = await sender.post_json(endpoint, req_data)
    result = resp.get('file_info') if success and isinstance(resp, dict) else None
    _record_upload_result(event, None if result else resp)
    return (result, resp) if return_response else result


# ==================== 分片上传 ====================


class _ChunkUploadError(Exception):
    """携带平台原始失败响应，阻止后续分片和合并。"""


def _chunk_upload_host():
    """每个文件读取一次当前图床实例，兼容未加载、旧版以及运行中重载的模块。"""
    try:
        from core.application import get_app

        manager = getattr(get_app(), 'module_manager', None)
        hosting = manager.get('image_hosting') if manager else None
        return getattr(hosting, 'qq_file_upload_host', None)
    except Exception as exc:
        log.debug(f'读取图床分片 Host 失败，沿用 QQ 原地址 ({type(exc).__name__})')
        return None


async def _run_chunked_upload(sender, file_type, upload, event):
    try:
        info = await upload
        _record_upload_result(event, None)
        return info
    except _ChunkUploadError as exc:
        _record_upload_result(event, exc.args[0])
        return None
    except Exception as exc:
        _record_upload_result(event, None)
        _log_upload_issue(file_type, f'[{sender._appid}] 分片上传失败: {exc}')
        return None


def _prepare_local_upload(file_path, size, media_dir, file_type=4):
    """复用分片哈希作为面板媒体名，只有首次保存才流式复制文件。"""
    version = _file_version(file_path)
    hashes = compute_file_hashes(file_path, size)
    label, extension = ('[语音]', '.silk') if file_type == 3 else ('[文件]', '.dat')
    if media_dir:
        tmp_path = None
        try:
            filename = hashes['md5'] + extension
            stored = os.path.join(media_dir, filename)
            if not os.path.isfile(stored) or os.path.getsize(stored) != size:
                with tempfile.NamedTemporaryFile(dir=media_dir, delete=False) as cached:
                    tmp_path = cached.name
                _snapshot_local_file(file_path, tmp_path, size)
                if _file_version(file_path) != version:
                    raise OSError('文件在准备上传期间发生变化')
                os.replace(tmp_path, stored)
                tmp_path = None
            else:
                os.utime(stored)  # 发送期间保留已有的媒体副本。
            return stored, (size, hashes, None), f'{label}/api/media/{filename}'
        except OSError as e:
            log.debug(f'[媒体保存] {e}')
        finally:
            if tmp_path:
                with contextlib.suppress(OSError):
                    os.remove(tmp_path)
    return file_path, (size, hashes, version), label


def _file_version(path):
    stat = os.stat(path)
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _snapshot_local_file(source, destination, size):
    # 日志等文件可能一直追加，只发送调用时已经存在的前缀。
    with open(source, 'rb') as reader, open(destination, 'wb') as writer:
        remaining = size
        while remaining:
            block = reader.read(min(remaining, 256 * 1024))
            if not block:
                raise OSError('文件在准备上传期间被截短')
            writer.write(block)
            remaining -= len(block)


async def upload_local_file(sender, file_path, size, endpoint, *, file_name, file_type=4, event=None):
    label = '[语音]' if file_type == 3 else '[文件]'
    try:
        with tempfile.TemporaryDirectory() as directory:
            # 有不可变的面板副本时直接复用；活跃文件和无面板缓存的发送使用私有快照。
            path = None
            if sender._media_dir:
                try:
                    cached, prepared, label = await finish_in_thread(_prepare_local_upload, file_path, size, sender._media_dir, file_type)
                    if prepared[2] is None:
                        path = cached
                except OSError:
                    pass
            if path is None:
                snapshot = Path(directory) / 'upload'
                await finish_in_thread(_snapshot_local_file, file_path, snapshot, size)
                path, prepared, label = await finish_in_thread(_prepare_local_upload, snapshot, size, sender._media_dir, file_type)
            upload = chunked_upload(sender, path, file_type, endpoint, file_name=file_name, prepared=prepared)
            return await _run_chunked_upload(sender, file_type, upload, event), label
    except OSError as error:
        response = {'code': -1, 'message': f'无法准备本地上传文件: {error}'}
        _record_upload_result(event, response)
        _log_upload_issue(file_type, f'[{sender._appid}] {response["message"]}')
        return None, label


async def _chunked_upload_from_bytes(sender, file_bytes, file_type, endpoint, *, file_name=None):
    """bytes 已是不可变快照，直接计算摘要和读取分片。"""
    hashes = await finish_in_thread(compute_bytes_hashes, file_bytes)
    return await _upload_parts(sender, file_bytes, file_type, endpoint, file_name or 'upload', len(file_bytes), hashes)


async def chunked_upload(sender, file_path, file_type, endpoint, *, file_name=None, prepared=None):
    """分片上传本地文件, 返回 file_info"""
    if prepared is None:
        file_size = os.path.getsize(file_path)
        hashes = await finish_in_thread(compute_file_hashes, file_path, file_size)
        version = None
    else:
        file_size, hashes, version = prepared
    fname = file_name or os.path.basename(file_path)
    return await _upload_parts(sender, os.fsdecode(file_path), file_type, endpoint, fname, file_size, hashes, version)


async def _upload_parts(sender, source, file_type, endpoint, fname, file_size, hashes, version=None):
    # 提取 scope 路径: /v2/groups/{id}/files -> /v2/groups/{id}
    scope = endpoint.rsplit('/files', 1)[0]

    # 1. 申请上传
    prep_data = {
        'file_type': file_type,
        'file_name': fname,
        'file_size': file_size,
        **hashes,
    }
    success, prep = await sender.post_json(f'{scope}/upload_prepare', prep_data)
    if not success:
        raise _ChunkUploadError(prep)

    upload_id = prep['upload_id']
    block_size = int(prep['block_size'])
    parts = prep['parts']

    # 2. 逐片上传
    uploader = ChunkUploader(_chunk_upload_host())
    for part in parts:
        idx = part['index']
        offset = (idx - 1) * block_size
        chunk_size = min(block_size, file_size - offset)
        chunk, chunk_md5 = await finish_in_thread(prepare_upload_chunk, source, offset, chunk_size)

        for retry in range(3):
            try:
                resp = await uploader.put(sender._client, part['presigned_url'], chunk)
                if not 200 <= resp.status_code < 300:
                    report_http_error(resp, 'PUT', '媒体分片上传', sender._appid)
                    if resp.status_code < 500:
                        return None
                    raise Exception(f'PUT {resp.status_code}')
                break
            except Exception:
                if retry >= 2:
                    raise
                await asyncio.sleep(1 * (2**retry))

        success, result = await sender.post_json(
            f'{scope}/upload_part_finish',
            {
                'upload_id': upload_id,
                'part_index': idx,
                'block_size': len(chunk),
                'md5': chunk_md5,
            },
        )
        if not success:
            raise _ChunkUploadError(result)

    # 3. 完成上传
    if version is not None and await asyncio.to_thread(_file_version, source) != version:
        raise OSError('文件在分片上传期间发生变化')
    success, result = await sender.post_json(f'{scope}/files', {'upload_id': upload_id})
    if success and isinstance(result, dict) and result.get('file_info'):
        return result['file_info']
    raise _ChunkUploadError(result)


# ==================== 文件 I/O (同步, executor 中运行) ====================


def prepare_upload_chunk(source, offset, size):
    """在线程池中读取并校验分片，避免大分片的 MD5 计算阻塞事件循环。"""
    if offset < 0 or size <= 0:
        raise ValueError('无效的上传分片范围')
    if isinstance(source, bytes):
        chunk = source[offset:offset + size]
    else:
        with open(source, 'rb') as file:
            file.seek(offset)
            chunk = file.read(size)
    if len(chunk) != size:
        raise OSError('上传分片长度与预期不符')
    return chunk, hashlib.md5(chunk).hexdigest()


# ==================== 文件哈希 (同步, executor 中运行) ====================


def compute_bytes_hashes(data):
    """与文件上传使用相同的摘要格式，前缀通过视图读取，避免复制。"""
    md5 = hashlib.md5(data).hexdigest()
    return {
        'md5': md5,
        'sha1': hashlib.sha1(data).hexdigest(),
        'md5_10m': hashlib.md5(memoryview(data)[:_MD5_PREFIX_SIZE]).hexdigest() if len(data) > _MD5_PREFIX_SIZE else md5,
    }


def compute_file_hashes(file_path, file_size):
    """计算文件 MD5/SHA1/MD5-10M"""
    md5_h = hashlib.md5()
    sha1_h = hashlib.sha1()
    md5_10m_h = hashlib.md5()
    need_10m = file_size > _MD5_PREFIX_SIZE
    bytes_read = 0
    with open(file_path, 'rb') as f:
        while bytes_read < file_size and (chunk := f.read(min(65536, file_size - bytes_read))):
            md5_h.update(chunk)
            sha1_h.update(chunk)
            if need_10m:
                remaining = _MD5_PREFIX_SIZE - bytes_read
                if remaining > 0:
                    md5_10m_h.update(chunk[:remaining] if remaining < len(chunk) else chunk)
            bytes_read += len(chunk)
        if bytes_read != file_size or f.read(1):
            raise OSError('文件大小在准备上传期间发生变化')
    md5 = md5_h.hexdigest()
    return {
        'md5': md5,
        'sha1': sha1_h.hexdigest(),
        'md5_10m': md5_10m_h.hexdigest() if need_10m else md5,
    }


# ==================== 图片尺寸 ====================


def _img_size(img):
    w, h = img.size
    return {'width': w, 'height': h, 'px': f'#{w}px #{h}px'}


async def get_image_size(client, image_input, *, appid=''):
    """获取图片尺寸 (支持 bytes/URL/路径)"""
    try:
        import io

        from PIL import Image

        # 本地文件 → 直接打开
        if isinstance(image_input, str) and not image_input.startswith(('http://', 'https://')):
            if not os.path.exists(image_input):
                return None
            with Image.open(image_input) as img:
                return _img_size(img)
        # URL → 下载头部
        if isinstance(image_input, str):
            resp = await client.get(image_input, headers={'Range': 'bytes=0-65535'})
            if resp.status_code >= 400:
                report_http_error(resp, 'GET', image_input, appid)
            image_input = resp.content
        # bytes → 解析
        if isinstance(image_input, bytes):
            with Image.open(io.BytesIO(image_input)) as img:
                return _img_size(img)
    except Exception as e:
        log.debug(f'获取图片尺寸失败: {e}')
    return None
