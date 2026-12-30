"""多图消息的实时推送、日志与精简历史。"""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.bot.event import EventHandlerMixin
from core.message.event import Event
from web.tools._message.history import _restore_media_content

BASE = 'https://multimedia.nt.qq.com.cn/download?appid=1407&fileid='
FIRST, SECOND = BASE + 'one&spec=0', BASE + 'two&spec=0'
FILES = [
    {'content_type': 'image/jpeg', 'url': FIRST.replace('&', '&amp;')},
    None,
    {'content_type': 'video/mp4', 'url': BASE + 'video'},
    {'content_type': 'image/png', 'url': 'invalid'},
    {'content_type': 'image/jpeg', 'url': SECOND},
]
ALBUM = f'<{FIRST}> <{SECOND}>'


@pytest.mark.parametrize(('kind', 'text'), [('GROUP_MESSAGE_CREATE', '配图'), ('C2C_MESSAGE_CREATE', '')])
def test_multi_image_push_and_log_without_raw(monkeypatch, kind, text):
    monkeypatch.setattr('core.bot.event.cfg.get', lambda *args: False)
    event = Event.from_websocket('bot', {'t': kind, 'd': {'content': text, 'attachments': FILES}})
    tracker = EventHandlerMixin()
    tracker._push_web_log = Mock()
    log = SimpleNamespace(add_sync=Mock())
    tracker._record_message_event(SimpleNamespace(log_service=log, name='bot'), event, 'bot')
    for record in (log.add_sync.call_args.args[1], tracker._push_web_log.call_args.args[1]):
        assert record['content'] == text + ALBUM
        assert record['raw_message'] == ''
    assert event.image_url == FIRST
    assert event.content == f'{text}<{FIRST}>'


@pytest.mark.parametrize('wrapped', [False, True])
@pytest.mark.parametrize('content', ['', f'<{FIRST}>', ALBUM])
def test_compact_history_restores_missing_images_once(wrapped, content):
    data = {'attachments': FILES}
    raw = json.dumps({'d': data} if wrapped else data)
    row = dict(content=content, direction='receive', raw_message=raw)
    _restore_media_content(row)
    assert row['content'] == ALBUM
    assert row['image_count'] == 2
    _restore_media_content(row)
    assert row['content'] == ALBUM


def test_identical_attachments_are_not_lost():
    row = dict(content=f'<{FIRST}>', direction='receive', raw_message=json.dumps({'attachments': [FILES[0]] * 2}))
    _restore_media_content(row)
    assert row['content'] == f'<{FIRST}> <{FIRST}>'


@pytest.mark.parametrize('content', [FIRST, f'[图片]{FIRST}', f'配图<{FIRST}>'])
def test_legacy_first_image_is_not_repeated(content):
    row = dict(content=content, direction='receive', raw_message=json.dumps({'attachments': FILES}))
    _restore_media_content(row)
    assert row['content'] == f'{content} <{SECOND}>'
