"""聊天记录的按钮分行应与发送时一致，预览只包含标题。"""

import json
from types import SimpleNamespace

import pytest

from core.message.keyboard import build_keyboard
from core.message.sender import MessageSender
from web.tools._message.history import _restore_media_content


@pytest.mark.parametrize(('rows', 'labels'), [
    (['ABC', 'DE'], 'A | B | C || D | E'),
    (['AB', 'CDE'], 'A | B || C | D | E'),
    (['ABCDE'], 'A | B | C | D | E'),
])
def test_keyboard_log_and_legacy_history(rows, labels):
    payload = {'keyboard': build_keyboard([[{'text': title, 'data': 'command'} for title in row] for row in rows])}
    sender = MessageSender(SimpleNamespace(appid='bot'))
    expected = f'正文\n[keyboard] {labels}'
    assert sender._extract_log_text(payload, '正文') == expected

    flat = '正文\n[keyboard] A | B | C | D | E'
    for raw in (payload, {'d': payload}):
        record = {'direction': 'send', 'content': flat, 'raw_message': json.dumps(raw)}
        _restore_media_content(record)
        assert record['content'] == expected
    for raw in ('', '[recalled]', '{invalid "keyboard"'):
        record = {'direction': 'send', 'content': flat, 'raw_message': raw}
        _restore_media_content(record)
        assert record['content'] == flat


def test_keyboard_labels_with_separators():
    titles = [['一 | 二', '三 || 四'], ['换\n行']]
    keyboard = build_keyboard([[{'text': title, 'data': 'command'} for title in row] for row in titles])
    sender = MessageSender(SimpleNamespace(appid='bot'))
    text = sender._extract_log_text({'keyboard': keyboard}, '')
    assert 'command' not in text and 'permission' not in text
    rows = json.loads(text.removeprefix('\n[keyboard] '))['content']['rows']
    assert [[button['render_data']['label'] for button in row['buttons']] for row in rows] == titles
