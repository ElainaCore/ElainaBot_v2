#!/usr/bin/env python
"""解析器基类 — MessageUtils 静态工具类 + MessageParser 基类"""

import html
import re
from urllib.parse import unquote

from core.message.nudge import targets_self


class MessageUtils:
    """消息解析静态工具类 — 不可实例化，仅容纳无状态纯函数和正则模式"""

    _FACE_PATTERN = re.compile(r'<faceType=\d+,faceId="([^"]+)",ext="[^"]+">')
    _MSG_IDX_PATTERN = re.compile(r'(?:^|[?&])msg_idx=([^&]+)')
    _AT_PATTERN = re.compile(r'<@!?[A-Za-z0-9]+>')

    @staticmethod
    def sanitize_content(content, *, keep_at=False):
        """内容清洗: face 标签→[face id=X], @圈人信息剔除(keep_at=True 保留), 去首尾空白"""
        if not content:
            return ''
        text = str(content)
        if '<faceType' in text:
            text = MessageUtils._FACE_PATTERN.sub(r'[face id=\1]', text)
        if not keep_at and '<@' in text:
            text = MessageUtils._AT_PATTERN.sub('', text)
        return text.strip()

    @staticmethod
    def extract_image_from_attachments(attachments):
        """从附件列表提取第一张图片 URL"""
        if not isinstance(attachments, list):
            return None
        for att in attachments:
            if not isinstance(att, dict):
                continue
            content_type = att.get('content_type') or ''
            if str(content_type).startswith('image/'):
                url = att.get('url') or ''
                return html.unescape(str(url)) or None
        return None

    @staticmethod
    def _media_url(value):
        if not isinstance(value, str):
            return ''
        url = html.unescape(value).strip()
        if url.startswith(('http://', 'https://')) and not any(char.isspace() for char in url):
            return url
        return ''

    @staticmethod
    def image_attachment_urls(attachments):
        """面板按附件顺序展示所有图片，插件的 image_url 仍指向第一张。"""
        if not isinstance(attachments, list):
            return []
        urls = []
        for att in attachments:
            if not isinstance(att, dict) or not str(att.get('content_type') or '').lower().startswith('image/'):
                continue
            url = MessageUtils._media_url(att.get('url'))
            if url and '<' not in url and '>' not in url:
                urls.append(url)
        return urls

    @staticmethod
    def group_file_attachments(attachments):
        """只保留群文件卡片需要的字段，文件名和签名链接不拼入消息正文。"""
        if not isinstance(attachments, list):
            return []
        files = []
        for item in attachments:
            if not isinstance(item, dict) or str(item.get('content_type')).lower() != 'file':
                continue
            filename, size = item.get('filename'), item.get('size')
            file = {
                'content_type': 'file',
                'filename': filename if isinstance(filename, str) else '',
                'url': MessageUtils._media_url(item.get('url')),
            }
            if isinstance(size, (int, str)) and str(size).isascii() and str(size).isdigit():
                file['size'] = size
            files.append(file)
        return files

    @staticmethod
    def append_images(content, urls):
        """补齐旧日志或解析器已附带首图的消息，保留重复发送同一图片的次数。"""
        existing = re.findall(r'(?:<|\[图片\]\s*|^)(https?://[^<>\s]+)', content)
        has_images = bool(existing)
        missing = []
        for url in urls:
            if url in existing:
                existing.remove(url)
            else:
                missing.append(f'<{url}>')
        if not missing:
            return content
        separator = ' ' if has_images else ''
        return content + separator + ' '.join(missing)

    @staticmethod
    def video_attachment_label(attachments):
        """取第一个可用的视频 URL，转为面板识别的媒体标记。"""
        if not isinstance(attachments, list):
            return ''
        for att in attachments:
            if not isinstance(att, dict) or not str(att.get('content_type') or '').lower().startswith('video/'):
                continue
            if url := MessageUtils._media_url(att.get('url')):
                return f'[视频]{url}'
        return ''

    @staticmethod
    def media_attachment_label(attachments):
        """无图片时，保留已有的视频、语音预览优先级。"""
        if not isinstance(attachments, list) or not attachments:
            return ''
        if video := MessageUtils.video_attachment_label(attachments):
            return video
        for att in attachments:
            if not isinstance(att, dict):
                continue
            content_type = str(att.get('content_type') or '').lower()
            if content_type != 'voice' and not content_type.startswith('audio/'):
                continue
            # QQ 的原始语音通常是 AMR，优先使用浏览器可播放的 WAV。
            url = MessageUtils._media_url(att.get('voice_wav_url')) or MessageUtils._media_url(att.get('url'))
            if url:
                return f'[语音]{url}'
        return ''

    @staticmethod
    def extract_msg_idx(scene):
        """从 message_scene.ext 中提取可用于 message_reference 的 REFIDX"""
        if not isinstance(scene, dict):
            return ''
        ext = scene.get('ext', [])
        if isinstance(ext, str):
            ext = [ext]
        if not isinstance(ext, list):
            return ''
        for item in ext:
            if not isinstance(item, str):
                continue
            m = MessageUtils._MSG_IDX_PATTERN.search(item)
            if m:
                return unquote(m.group(1))
        return ''


# ==================== 向后兼容的模块级包装函数 ====================


def sanitize_content(content):
    """内容清洗"""
    return MessageUtils.sanitize_content(content)


def extract_image_from_attachments(attachments):
    """从附件列表提取第一张图片 URL"""
    return MessageUtils.extract_image_from_attachments(attachments)


def extract_msg_idx(scene):
    """从 message_scene.ext 中提取 REFIDX"""
    return MessageUtils.extract_msg_idx(scene)


def apply_message_scene(event, d):
    """填充 message_scene / message_reference_id"""
    scene = d.get('message_scene', {})
    event.message_scene = scene if isinstance(scene, dict) else {}
    event.message_reference_id = MessageUtils.extract_msg_idx(scene)


def _parse_common_fields(event, d):
    """提取公共字段 (id/author/content/group/image)"""
    event.message_id = d.get('id', '')
    event.message_type = d.get('message_type')
    nudge = d.get('nudge')
    if isinstance(nudge, dict) and event.is_nudge:
        event.nudge = nudge
        event.is_nudge_self = targets_self(event.nudge_to, direct=event.is_direct)
    ark_data = d.get('ark_data')
    event.ark_data = ark_data if isinstance(ark_data, dict) else {}
    ark_type = event.ark_data.get('ark_type')
    event.ark_type = ark_type if isinstance(ark_type, str) else ''
    raw_content = d.get('content')
    event.raw_content = raw_content if isinstance(raw_content, str) else ''
    event.content = MessageUtils.sanitize_content(event.raw_content)
    event.timestamp = d.get('timestamp', '')
    msg_elements = d.get('msg_elements')
    event.msg_elements = msg_elements if isinstance(msg_elements, list) else []
    parallel_message = d.get('parallel_message')
    event.parallel_message = parallel_message if isinstance(parallel_message, dict) else {}
    attachments = d.get('attachments')
    event.attachments = attachments if isinstance(attachments, list) else []
    event.image_url = MessageUtils.extract_image_from_attachments(event.attachments)

    author = d.get('author', {})
    author = author if isinstance(author, dict) else {}
    event.user_id = author.get('member_openid') or author.get('id', '')
    event.raw_user_id = event.user_id
    member_nickname = author.get('member_nickname')
    event.member_nickname = member_nickname if isinstance(member_nickname, str) else ''
    username = author.get('username')
    event.username = username if isinstance(username, str) else ''
    avatar = author.get('avatar')
    event.avatar = avatar if isinstance(avatar, str) else ''
    event.member_role = author.get('member_role', '')
    event.union_openid = author.get('union_openid', '')
    event.is_bot = author.get('bot', False)

    event.group_id = d.get('group_openid') or d.get('group_id', '')
    event.guild_id = d.get('guild_id', '')
    event.channel_id = d.get('channel_id', '')

    if event.image_url:
        event.content = f'{event.content}<{event.image_url}>' if event.content else f'<{event.image_url}>'


def parse_message_generic(event, d):
    """通用消息解析 — 提取公共字段并填充 scene"""
    _parse_common_fields(event, d)
    apply_message_scene(event, d)


# ==================== 解析器基类 ====================


class MessageParser:
    """消息解析器基类"""

    _FACE_PATTERN = MessageUtils._FACE_PATTERN
    _MSG_IDX_PATTERN = MessageUtils._MSG_IDX_PATTERN
    _AT_PATTERN = MessageUtils._AT_PATTERN

    sanitize_content = staticmethod(sanitize_content)
    extract_image_from_attachments = staticmethod(extract_image_from_attachments)
    parse_generic = staticmethod(_parse_common_fields)
    apply_message_scene = staticmethod(apply_message_scene)

    def parse(self, event, d):
        """通用消息解析 — 子类可继续处理 mentions / 交互回调等"""
        parse_message_generic(event, d)
