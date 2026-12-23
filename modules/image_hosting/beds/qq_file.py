"""QQ 分片文件图床 (官方分片上传, 返回 COS 预签名直链与 ttl)"""

from core.message._chunk_upload import ChunkUploader
from core.message.media import compute_bytes_hashes, prepare_upload_chunk
from core.network.api_errors import report_http_error

from ._common import BaseBed, get_any_sender, log, run_sync


class Bed(BaseBed):
    name = 'qq_file'
    display_name = 'QQ分片文件'
    priority = 40
    defaults = {
        'enabled': True,
        'upload_host': '默认',
        'target_type': 'group',
        'target_id': '',
    }
    comments = {
        '__desc__': 'QQ 分片文件图床 (官方分片上传, 返回 COS 预签名直链与 ttl)',
        'enabled': '是否启用 QQ 分片文件图床 (默认开启)',
        'upload_host': '分片上传 Host，默认沿用 QQ 地址；填 COS同地区 使用 cos.region，也可填地域如 ap-guangzhou 或同桶 COS 域名',
        'target_type': '默认上传作用域类型: group(群) / user(用户)',
        'target_id': '默认上传作用域 ID (群 openid 或用户 openid), 留空则自动从数据库获取',
    }

    __slots__ = ('cos_region',)

    @property
    def upload_host(self):
        """图床与普通媒体分片共用，不依赖 COS 图床的密钥或启用状态。"""
        host = self._cfg.get('upload_host')
        if isinstance(host, str) and host.strip().lower() in ('cos同地区', 'cos'):
            return getattr(self, 'cos_region', None)
        return host

    async def upload(self, file_data, file_type=1, *, file_name=None, sender=None, target_id=None, target_type=None):
        """QQ 分片文件图床: 走官方分片上传流程, 返回上传结果 dict 或 (False, 原因)

        file_type: 1图片 / 2视频 / 3语音 (raw_url 仅这三类返回, 文件类型4无直链)
        sender: MessageSender 实例; 不传时自动取第一个在线机器人
        target_id / target_type: 上传作用域 (群/用户 openid), 不传时用配置默认值, 未配置则自动从数据库获取
        返回: {'success', 'url', 'ttl', 'file_info', 'file_uuid', 'file_size'}
        """
        if not self._cfg.get('enabled'):
            return (False, 'QQ分片文件图床未开启, 请在 image_hosting 模块配置中启用')
        target_type = target_type or self._cfg.get('target_type', 'group')
        if not isinstance(file_data, bytes) or not file_data:
            return (False, '无效的文件数据')
        if sender is None:
            sender = get_any_sender()
        if sender is None:
            return (False, '无可用机器人实例')
        target_id = target_id or self._cfg.get('target_id', '') or await _auto_target(sender, target_type)
        if not target_id:
            return (False, '未找到该机器人可用的上传目标，请指定 target_id')

        kind = 'groups' if target_type == 'group' else 'users'
        scope = f'/v2/{kind}/{target_id}'

        try:
            file_size = len(file_data)
            hashes = await run_sync(compute_bytes_hashes, file_data)

            # 1. 申请上传
            success, prep = await sender.post_json(f'{scope}/upload_prepare', {
                'file_type': file_type,
                'file_name': file_name or 'image.png',
                'file_size': file_size,
                **hashes,
            })
            if not success:
                return (False, f'upload_prepare 失败: {prep}')

            upload_id = prep['upload_id']
            block_size = int(prep['block_size'])

            # 2. 逐片 PUT 预签名链接 + 确认
            uploader = ChunkUploader(self.upload_host)
            for part in prep['parts']:
                idx = part['index']
                offset = (idx - 1) * block_size
                chunk, chunk_md5 = await run_sync(prepare_upload_chunk, file_data, offset, min(block_size, file_size - offset))
                resp = await uploader.put(sender._client, part['presigned_url'], chunk)
                if not 200 <= resp.status_code < 300:
                    report_http_error(resp, 'PUT', '图床分片上传', sender._appid)
                    return (False, f'第{idx}片上传失败 (HTTP {resp.status_code})')
                success, result = await sender.post_json(f'{scope}/upload_part_finish', {
                    'upload_id': upload_id,
                    'part_index': idx,
                    'block_size': len(chunk),
                    'md5': chunk_md5,
                })
                if not success:
                    return (False, f'第{idx}片确认失败: {result}')

            # 3. 合并 (响应含 raw_url 下载直链, 有效期与 ttl 一致)
            success, result = await sender.post_json(f'{scope}/files', {'upload_id': upload_id})
            if not success:
                return (False, f'合并失败: {result}')
            raw_url = result.get('raw_url', '')
            if raw_url and file_type == 1:
                # 追加 response-content-type 使直链内联显示为图片而非下载
                raw_url += ('&' if '?' in raw_url else '?') + 'response-content-type=image%2Fjpeg'
            return {
                'success': True,
                'url': raw_url,
                'ttl': result.get('ttl', 0),
                'file_info': result.get('file_info', ''),
                'file_uuid': result.get('file_uuid', ''),
                'file_size': file_size,
            }
        except Exception as e:
            log.error(f'QQ分片文件上传失败: {e}')
            return (False, str(e))

    async def upload_url(self, file_data, file_type=1, *, file_name=None, sender=None, target_id=None, target_type=None):
        """只返回 raw_url 字符串, 失败返回 (False, 原因)"""
        result = await self.upload(
            file_data, file_type, file_name=file_name, sender=sender,
            target_id=target_id, target_type=target_type)
        if isinstance(result, tuple):
            return result
        return result['url'] if result.get('url') else (False, '未返回 raw_url (文件类型4无直链)')


async def _auto_target(sender, target_type):
    """仅从此 sender 所属机器人的数据库选择上传目标。"""
    try:
        ls = getattr(sender, '_log_service', None)
        if ls is None:
            from core.bot.manager import _bot_manager_ref
            if _bot_manager_ref is None:
                return ''
            # 兼容没有绑定日志服务的发送器，凭同一实例或共享的令牌管理器确认归属。
            token_manager = getattr(sender, '_token_mgr', None)
            bot = next((b for b in _bot_manager_ref._bots.values()
                        if b.sender is sender or (token_manager is not None and getattr(b, 'token_manager', None) is token_manager)), None)
            if bot is None:
                return ''
            ls = bot.log_service
        if target_type == 'group':
            row = await ls.db_fetch_one(
                'SELECT group_id FROM groups_users WHERE in_group=1 ORDER BY rowid DESC LIMIT 1')
            return (row or {}).get('group_id', '') or ''
        row = await ls.db_fetch_one('SELECT user_id FROM members ORDER BY rowid DESC LIMIT 1')
        return (row or {}).get('user_id', '') or ''
    except Exception as e:
        log.debug(f'自动获取 qq_file target_id 失败: {e}')
        return ''
