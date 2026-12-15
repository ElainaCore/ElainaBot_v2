#!/usr/bin/env python
"""媒体上传 / 图片尺寸检测"""

import asyncio
import base64
import contextlib
import hashlib
import os
import tempfile
from functools import partial
from pathlib import Path

from core.base.logger import FRAMEWORK, get_logger
from core.base.tasks import finish_in_thread
from core.network.api_errors import report_http_error

log = get_logger(FRAMEWORK, '媒体上传')

# 分片上传阈值
CHUNK_THRESHOLD = 5 * 1024 * 1024  # 5MB


def _log_upload_issue(file_type, message):
    if file_type != 3:
        log.warning(message)


def _record_upload_error(event, resp):
    """只记录首个上传失败原因 (如 URL 直传的时长超限), 回退上传失败不覆盖"""
    if event and not event.error:
        event.error = resp


# ==================== 上传 ====================


async def upload_media_bytes(sender, file_bytes, file_type, endpoint, *, file_name=None, event=None):
    """上传媒体 bytes, 返回 file_info (>5MB 自动分片)"""
    if not file_bytes:
        return None
    if not isinstance(file_bytes, bytes | str):
        return None
    # 大文件走分片 (带重试)
    if isinstance(file_bytes, bytes) and len(file_bytes) > CHUNK_THRESHOLD:
        upload = partial(_chunked_upload_from_bytes, sender, file_bytes, file_type, endpoint, file_name=file_name)
        return await _retry_chunked_upload(sender, file_type, upload)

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
    # 最多 2 次 (QQ API 偶发返回空 body)
    last_resp = None
    for attempt in range(2):
        success, resp = await sender.post_json(endpoint, req_data)
        last_resp = resp
        if not success:
            if event:
                _record_upload_error(event, resp)
            else:
                _log_upload_issue(file_type, f'[{sender._appid}] 上传API失败: {resp} (endpoint={endpoint})')
            return None
        file_info = resp.get('file_info')
        if file_info:
            return file_info
        if attempt == 0:
            log.debug(f'[{sender._appid}] 上传返回无 file_info, 重试 (resp={resp})')
            await asyncio.sleep(0.15)
    if event:
        _record_upload_error(event, last_resp)
    else:
        _log_upload_issue(file_type, f'[{sender._appid}] 上传失败: 无 file_info (endpoint={endpoint}, resp={last_resp})')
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
        return (None, None) if return_response else None
    req_data = {'srv_send_msg': False, 'file_type': file_type, 'url': url}
    if file_name:
        req_data['file_name'] = file_name
    success, resp = await sender.post_json(endpoint, req_data)
    if success:
        result = resp.get('file_info')
        return (result, resp) if return_response else result
    if not success:
        _record_upload_error(event, resp)
    return (None, resp) if return_response else None


# ==================== 分片上传 ====================


async def _retry_chunked_upload(sender, file_type, upload):
    last_err = None
    for retry in range(3):
        try:
            result = await upload()
            if result:
                return result
            last_err = '分片上传返回空结果 (无 file_info)'
        except Exception as e:
            last_err = e
            _log_upload_issue(file_type, f'[{sender._appid}] 分片上传第{retry + 1}次失败: {e}')
            if retry < 2:
                await asyncio.sleep(2 * (retry + 1))
    _log_upload_issue(file_type, f'[{sender._appid}] 分片上传3次均失败, 最后错误: {last_err}')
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
            upload = partial(chunked_upload, sender, path, file_type, endpoint, file_name=file_name, prepared=prepared)
            return await _retry_chunked_upload(sender, file_type, upload), label
    except OSError as error:
        response = {'code': -1, 'message': f'无法准备本地上传文件: {error}'}
        _record_upload_error(event, response)
        _log_upload_issue(file_type, f'[{sender._appid}] {response["message"]}')
        return None, label


async def _chunked_upload_from_bytes(sender, file_bytes, file_type, endpoint, *, file_name=None):
    """内存数据分片上传 (写临时文件)"""
    suffix = os.path.splitext(file_name)[1] if file_name else ''
    with tempfile.TemporaryDirectory() as directory:
        tmp_path = Path(directory) / ('upload' + suffix)
        await finish_in_thread(tmp_path.write_bytes, file_bytes)
        return await chunked_upload(
            sender,
            tmp_path,
            file_type,
            endpoint,
            file_name=file_name or os.path.basename(tmp_path),
        )


async def chunked_upload(sender, file_path, file_type, endpoint, *, file_name=None, prepared=None):
    """分片上传本地文件, 返回 file_info"""
    if prepared is None:
        file_size = os.path.getsize(file_path)
        hashes = await finish_in_thread(compute_file_hashes, file_path, file_size)
        version = None
    else:
        file_size, hashes, version = prepared
    fname = file_name or os.path.basename(file_path)

    # 提取 scope 路径: /v2/groups/{id}/files -> /v2/groups/{id}
    scope = endpoint.rsplit('/files', 1)[0]

    # 1. 申请上传 (带重试)
    prep_data = {
        'file_type': file_type,
        'file_name': fname,
        'file_size': file_size,
        **hashes,
    }
    prep = None
    for prep_retry in range(3):
        success, prep = await sender.post_json(f'{scope}/upload_prepare', prep_data)
        if success:
            break
        _log_upload_issue(file_type, f'[{sender._appid}] upload_prepare 第{prep_retry + 1}次失败: {prep}')
        if prep_retry < 2:
            await asyncio.sleep(1.5 * (prep_retry + 1))
    if not success:
        raise Exception(f'upload_prepare failed: {prep}')

    upload_id = prep['upload_id']
    block_size = int(prep['block_size'])
    parts = prep['parts']

    # 2. 逐片上传
    for part in parts:
        idx = part['index']
        offset = (idx - 1) * block_size
        chunk_size = min(block_size, file_size - offset)
        chunk = await finish_in_thread(_read_chunk, file_path, offset, chunk_size)

        for retry in range(3):
            try:
                resp = await sender._client.put(
                    part['presigned_url'],
                    content=chunk,
                    headers={'Content-Length': str(len(chunk))},
                    timeout=300.0,
                )
                if resp.status_code >= 400:
                    report_http_error(resp, 'PUT', '媒体分片上传', sender._appid)
                    raise Exception(f'PUT {resp.status_code}')
                break
            except Exception:
                if retry >= 2:
                    raise
                await asyncio.sleep(1 * (2**retry))

        await sender.post_json(
            f'{scope}/upload_part_finish',
            {
                'upload_id': upload_id,
                'part_index': idx,
                'block_size': len(chunk),
                'md5': hashlib.md5(chunk).hexdigest(),
            },
        )

    # 3. 完成上传
    if version is not None and await asyncio.to_thread(_file_version, file_path) != version:
        raise OSError('文件在分片上传期间发生变化')
    success, result = await sender.post_json(f'{scope}/files', {'upload_id': upload_id})
    if success:
        return result.get('file_info')
    return None


# ==================== 文件 I/O (同步, executor 中运行) ====================


def _read_chunk(file_path, offset, size):
    with open(file_path, 'rb') as f:
        f.seek(offset)
        return f.read(size)


# ==================== 文件哈希 (同步, executor 中运行) ====================


def compute_file_hashes(file_path, file_size):
    """计算文件 MD5/SHA1/MD5-10M"""
    md5_h = hashlib.md5()
    sha1_h = hashlib.sha1()
    md5_10m_h = hashlib.md5()
    _10m = 10_002_432
    need_10m = file_size > _10m
    bytes_read = 0
    with open(file_path, 'rb') as f:
        while bytes_read < file_size and (chunk := f.read(min(65536, file_size - bytes_read))):
            md5_h.update(chunk)
            sha1_h.update(chunk)
            if need_10m:
                remaining = _10m - bytes_read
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
