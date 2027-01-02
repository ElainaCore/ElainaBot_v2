from collections import OrderedDict
from time import monotonic

from core.base.config import cfg

_RETRY_NOTICE_INTERVAL = 10.0
_retry_notice_times: OrderedDict[tuple, float] = OrderedDict()


def use_markdown(appid):
    return cfg.get_bot_setting(appid, 'message.use_markdown', True)


def code_block(appid, text, language):
    return f'```{language}\n{text}\n```' if use_markdown(appid) else text


def blockquote(appid, text):
    return '> ' + text.replace('\n', '\n> ') if use_markdown(appid) else text


def format_message(appid, user_id, content, *, mention_sep='\n', buttons=None):
    """仅在 Markdown 下添加系统插件的提及和按钮，消息类型交给框架决定。"""
    options = {'skip_suffix': True}
    if use_markdown(appid):
        if user_id and mention_sep is not None:
            content = f'<@{user_id}>{mention_sep}{content}'
        if buttons:
            options['buttons'] = buttons
    return content, options


def _allow_retry_notice(event):
    """同一机器人、会话和用户的重试提示，10 秒内最多发送一次。"""
    now = monotonic()
    key = (event.appid, event.chat_type, event.chat_id, event.user_id)
    last = _retry_notice_times.get(key)
    if last is not None and now - last < _RETRY_NOTICE_INTERVAL:
        return False
    # 按首次提示时间排列，只需从队首移除过期记录。
    while _retry_notice_times:
        if now - next(iter(_retry_notice_times.values())) < _RETRY_NOTICE_INTERVAL:
            break
        _retry_notice_times.popitem(last=False)
    # 发送前登记，避免并发触发时重复回复；被抑制的触发不延长间隔。
    _retry_notice_times[key] = now
    return True


async def reply(event, content, *, sender=None, retry_notice=False, mention_sep='\n', buttons=None):
    if retry_notice and not _allow_retry_notice(event):
        return None
    content, options = format_message(event.appid, event.user_id, content, mention_sep=mention_sep, buttons=buttons)
    if sender is not None:
        return await sender.reply(event, content, **options)
    return await event.reply(content, **options)
