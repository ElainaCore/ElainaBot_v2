#!/usr/bin/env python
"""按钮 / 键盘构建辅助"""

import json

from core.base.config import cfg


def keyboard_log_labels(keyboard):
    """日志仅保留按钮标题。行内用 | 分隔，行间用 || 分隔。"""
    if not keyboard:
        return ''
    try:
        rows = [
            [button.get('render_data', {}).get('label', '?') for button in row.get('buttons', [])]
            for row in keyboard.get('content', {}).get('rows', []) if row.get('buttons')
        ]
        # 标题本身含分隔符时沿用面板支持的键盘 JSON，仍不记录操作或权限。
        if any('|' in label or '\n' in label or '\r' in label for row in rows for label in row):
            preview = [{'buttons': [{'render_data': {'label': label}} for label in row]} for row in rows]
            return json.dumps({'content': {'rows': preview}}, ensure_ascii=False, separators=(',', ':'))
        return ' || '.join(' | '.join(row) for row in rows)
    except (AttributeError, TypeError):
        return ''


def build_keyboard(button_rows, appid=None, *, font_size=None, style=None):
    """按钮行列表 → QQ InlineKeyboard 结构, font_size 控制按钮大小 (small/middle/large)"""
    button_enter_to_send = cfg.get_bot_setting(appid, 'message.button_enter_to_send', False) if appid else False

    # 顶层 dict 包装: 携带键盘级样式, 同时兼容 rows/buttons/btns 取行
    if isinstance(button_rows, dict):
        font_size = font_size or button_rows.get('font_size')
        style = style or button_rows.get('style')
        button_rows = button_rows.get('rows') or button_rows.get('buttons') or button_rows.get('btns') or []

    rows = []
    next_button_id = 0
    for row in button_rows:
        buttons = []
        if isinstance(row, dict):
            row = row.get('buttons') or row.get('btns') or []
        for btn in row:
            r_data = btn.get('render_data') or {}
            r_data.setdefault('style', btn.get('style', 1))
            action = btn.get('action') or {}
            action.setdefault('type', btn.get('type', 2))
            action.setdefault('data', btn.get('data', ''))
            button_id = btn.get('id')
            if button_id in (None, ''):
                button_id = str(next_button_id)
            next_button_id += 1
            b = {
                'id': str(button_id),
                'render_data': r_data,
                'action': action,
            }
            # 客户端互斥组标识: 同一消息中 group_id 相同的按钮由客户端互斥
            if 'group_id' in btn:
                b['group_id'] = btn['group_id']
            # 自定义字段覆盖
            if show := btn.get('show'):
                r_data.setdefault('visited_label', show)
            if text := btn.get('text'):
                r_data['label'] = text
                r_data.setdefault('visited_label', text)
            # link 优先 (覆盖 type/data)
            if 'link' in btn:
                b['action']['type'] = 0
                b['action']['data'] = btn['link']

            # enter 行为: button_enter_to_send 配置开启时, type=2+enter -> type=1
            if btn.get('enter'):
                act = b['action']
                if button_enter_to_send and act['type'] == 2:
                    act['type'] = 1
                else:
                    act['enter'] = True

            if btn.get('reply'):
                b['action']['reply'] = True

            # 权限: 显式 permission > role > list > admin > 默认所有人
            if 'permission' in btn:
                b['action']['permission'] = btn['permission']
            elif 'role' in btn:
                b['action']['permission'] = {'type': 3, 'specify_role_ids': btn['role']}
            elif 'list' in btn:
                b['action']['permission'] = {'type': 0, 'specify_user_ids': btn['list']}
            elif btn.get('admin'):
                b['action']['permission'] = {'type': 1}
            else:
                b['action']['permission'] = {'type': 2}

            # 点击次数限制
            if 'limit' in btn:
                b['action']['click_limit'] = btn['limit']

            # 不支持时提示
            if 'tips' in btn:
                b['action']['unsupport_tips'] = btn['tips']

            # 二次确认弹窗
            if modal := btn.get('modal'):
                b['action']['modal'] = {'content': modal} if isinstance(modal, str) else modal

            # 订阅按钮: subscribe -> type=4 + subscribe_data
            if (sub := btn.get('subscribe')) is not None:
                b['action']['type'] = 4
                b['action']['subscribe_data'] = _build_subscribe_data(sub)

            # 平台原生 action 字段直接写在 btn 里时原样透传
            for key in ('subscribe_data', 'click_limit', 'unsupport_tips', 'anchor'):
                if key in btn:
                    b['action'][key] = btn[key]
            if 'subscribe_data' in btn and 'type' not in btn:
                b['action']['type'] = 4

            buttons.append(b)
        rows.append({'buttons': buttons})

    content = {'rows': rows}
    kb_style = dict(style) if isinstance(style, dict) else {}
    if font_size:
        kb_style.setdefault('font_size', font_size)
    if kb_style:
        content['style'] = kb_style
    return {'content': content}


def _build_subscribe_data(sub):
    """订阅数据: dict 原样透传; str/list 转 template_ids (含 '_' 的 ID 视为自定义模板)"""
    if isinstance(sub, dict):
        return sub
    ids = [sub] if isinstance(sub, str | int) else list(sub)
    template_ids = []
    for i in ids:
        i = str(i)
        template_ids.append({'custom_template_id': i} if '_' in i else {'template_id': i})
    return {'template_ids': template_ids}


_ARK_KEYS = {
    24: (
        '#DESC#',
        '#PROMPT#',
        '#TITLE#',
        '#METADESC#',
        '#IMG#',
        '#LINK#',
        '#SUBTITLE#',
    ),
    37: ('#PROMPT#', '#METATITLE#', '#METASUBTITLE#', '#METACOVER#', '#METAURL#'),
}


def convert_simple_ark_data(template_id, simple_data):
    """简化 ARK 数据 -> 完整 kv 格式 (template_id 23/24/37)"""
    keys = _ARK_KEYS.get(template_id)
    if keys:
        return [{'key': keys[i], 'value': str(v)} for i, v in enumerate(simple_data) if i < len(keys) and v is not None]
    if template_id == 23:
        return _build_ark23(simple_data)
    return simple_data


def _build_ark23(simple_data):
    kv = []
    for i, key in enumerate(('#DESC#', '#PROMPT#')):
        if len(simple_data) > i and simple_data[i] is not None:
            kv.append({'key': key, 'value': str(simple_data[i])})
    if len(simple_data) > 2 and simple_data[2] is not None:
        obj_list = _build_ark23_list(simple_data[2])
        if obj_list:
            kv.append({'key': '#LIST#', 'obj': obj_list})
    return kv


def _build_ark23_list(items):
    obj_list = []
    for item in items:
        if not item:
            continue
        obj_kv = []
        desc = str(item[0]).strip() if item[0] else ''
        if desc:
            obj_kv.append({'key': 'desc', 'value': desc})
        if len(item) > 1:
            link = str(item[1]).strip() if item[1] else ''
            if link:
                obj_kv.append({'key': 'link', 'value': link})
        if obj_kv:
            obj_list.append({'obj_kv': obj_kv})
    return obj_list
