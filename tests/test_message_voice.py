"""面板接收语音时，新消息和旧记录都应使用 QQ 提供的 WAV。"""

import json
import sqlite3
from contextlib import closing
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.bot.event import EventHandlerMixin
from core.message.event import Event
from core.message.parsers.base import MessageUtils
from web.tools._message import shared

VOICE = {
    'content_type': 'voice',
    'filename': 'sample.amr',
    'url': 'https://example.org/original.amr',
    'voice_wav_url': 'https://example.org/voice.wav?a=1&amp;b=2',
}
LABEL = '[语音]https://example.org/voice.wav?a=1&b=2'


@pytest.mark.parametrize(('kind', 'text'), [('GROUP_MESSAGE_CREATE', ''), ('C2C_MESSAGE_CREATE', '配文')])
def test_voice_log_and_live_push_without_raw(monkeypatch, kind, text):
    monkeypatch.setattr('core.bot.event.cfg.get', lambda *args: False)
    event = Event.from_websocket('bot', {'t': kind, 'd': {'content': text, 'attachments': [VOICE]}})
    tracker = EventHandlerMixin()
    tracker._push_web_log = Mock()
    log = SimpleNamespace(add_sync=Mock())
    tracker._record_message_event(SimpleNamespace(log_service=log, name='bot'), event, 'bot')
    for record in (log.add_sync.call_args.args[1], tracker._push_web_log.call_args.args[1]):
        assert record['content'] == (f'{text}\n\n{LABEL}' if text else LABEL)
        assert record['raw_message'] == ''
    assert event.content == text


def test_voice_fallback_and_media_priority():
    label = MessageUtils.media_attachment_label
    assert label([None, {}, {'content_type': 'audio/mpeg', 'url': 'https://example.org/a.mp3'}]) == '[语音]https://example.org/a.mp3'
    assert label([{**VOICE, 'voice_wav_url': 'javascript:void(0)'}]) == '[语音]' + VOICE['url']
    assert not label([{**VOICE, 'voice_wav_url': 'https://example.org/a\nb', 'url': 42}])
    assert label([VOICE, {'content_type': 'video/mp4', 'url': 'https://example.org/v'}]) == '[视频]https://example.org/v'


async def test_voice_restored_before_history_omits_raw(api_client, auth_cookies, tmp_path, monkeypatch):
    today = date.today().isoformat()
    store = SimpleNamespace(_resolve_db_path=lambda kind, day: tmp_path / f'{kind}-{day}.db')
    bot = SimpleNamespace(log_service=store)
    monkeypatch.setattr(shared, '_bot_manager', SimpleNamespace(_bots={'bot': bot}))
    raw = json.dumps({'t': 'GROUP_MESSAGE_CREATE', 'd': {'content': '', 'attachments': [VOICE]}})
    with closing(sqlite3.connect(store._resolve_db_path('message', today))) as db, db:
        db.execute('CREATE TABLE log (id INTEGER PRIMARY KEY, timestamp, message_id, reference_id, user_id, group_id, content, raw_message, plugin_name, direction)')
        db.executemany(
            "INSERT INTO log VALUES (NULL, ?, '', '', '', 'group', ?, ?, '', ?)",
            [(today, '', raw, 'receive'), (today, LABEL, raw, 'receive'), (today, '', raw, 'send'), (today, '', '[recalled]', 'receive')],
        )
    for include_raw in (False, True):
        body = {'chat_id': 'group', 'appid': 'bot', 'include_raw': include_raw}
        response = await api_client.post('/api/message/history', json=body, cookies=auth_cookies)
        messages = (await response.json())['data']['messages']
        assert [m['content'] for m in messages] == [LABEL, LABEL, '', '']
        assert messages[0]['raw_message'] == (raw if include_raw else '')
        assert messages[0]['raw_available'] and messages[-1]['recalled']
