"""用框架自带头像和消息汇总渲染日活日报。"""

import os
from functools import lru_cache
from io import BytesIO
from itertools import groupby
from pathlib import Path

from ._shared import mask_id

_AVATAR = Path(__file__).resolve().parents[3] / 'web' / 'dist' / 'favicon.png'
_WIDTH = 1080
_TREND_WIDTH = 1920
_MARGIN = 36
_GAP = 24
_COL = (_WIDTH - _MARGIN * 2) // 3
_CHART_HEIGHT = 325
_RANK_ROW = 86
_BG = '#EFF3FC'
_INK = '#1C2B4C'
_MUTED = '#63728F'
_LINE = '#E9EEF8'
_BLUE = '#4865DD'
_VIOLET = '#8162CF'
_PEAK = '#F09052'
_UP = '#D45665'
_DOWN = '#108472'

# 字段、标题、峰值单位和折线颜色。查询、图片与文字回退共用相同顺序。
TREND_METRICS = {
    'active_users': ('活跃用户', '人', _BLUE),
    'active_groups': ('活跃群聊', '个', _VIOLET),
    'total_messages': ('消息总量', '条', '#B67812'),
    'received_messages': ('上行消息', '条', '#0A918A'),
    'sent_messages': ('下行消息', '条', '#D45A87'),
    'private_messages': ('私聊消息', '条', '#1684BF'),
    'group_join_count': ('加群', '个', '#27935F'),
    'group_leave_count': ('退群', '个', '#D34D48'),
    'friend_add_count': ('新增好友', '人', '#197C98'),
    'friend_remove_count': ('删除好友', '人', '#AD568E'),
}

# 自定义字体目录：放入中文字体即可优先使用，文件名含粗体标记时作为粗体
_CUSTOM_FONT_DIR = os.path.join(os.path.dirname(__file__), 'fonts')

_FONT_PATHS = [
    '/usr/share/fonts/truetype/msyh.ttc',
    'C:/Windows/Fonts/msyh.ttc',
    'C:/Windows/Fonts/msyh.ttf',
    'C:/Windows/Fonts/simhei.ttf',
    '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/truetype/wqy/wqy-microhei.ttc',
    '/usr/share/fonts/wenquanyi/wqy-microhei/wqy-microhei.ttc',
    '/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf',
    '/System/Library/Fonts/PingFang.ttc',
]
_FONT_BOLD_PATHS = [
    '/usr/share/fonts/truetype/msyhbd.ttc',
    'C:/Windows/Fonts/msyhbd.ttc',
    'C:/Windows/Fonts/msyhbd.ttf',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc',
    '/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc',
]

# 文件名含这些关键字的字体视为中文字体
_CJK_NAME_HINTS = (
    'cjk',
    'wqy',
    'msyh',
    'yahei',
    'simhei',
    'simsun',
    'pingfang',
    'sourcehan',
    'source-han',
    'notosanssc',
    'notoserifsc',
    'sarasa',
    'harmonyos',
    'alibaba',
    'fallback',
    'uming',
    'ukai',
    'zenhei',
)

_font_file = None
_font_bold_file = None


def _scan_font_dirs():
    """递归扫描字体目录，返回首个可用的中文字体。"""
    dirs = [
        _CUSTOM_FONT_DIR,
        '/usr/share/fonts',
        '/usr/local/share/fonts',
        os.path.expanduser('~/.fonts'),
        os.path.expanduser('~/.local/share/fonts'),
    ]
    for base in dirs:
        if not os.path.isdir(base):
            continue
        is_custom = base == _CUSTOM_FONT_DIR
        for root, _dirs, files in os.walk(base):
            for name in sorted(files):
                low = name.lower()
                if not low.endswith(('.ttf', '.ttc', '.otf')):
                    continue
                if is_custom or any(h in low for h in _CJK_NAME_HINTS):
                    return os.path.join(root, name)
    return ''


def _find_font():
    """定位中文字体，找不到时返回空字符串。"""
    global _font_file, _font_bold_file
    if _font_file is not None:
        return _font_file
    found = next((p for p in _FONT_PATHS if os.path.isfile(p)), '') or _scan_font_dirs()
    _font_file = found
    bold = next((p for p in _FONT_BOLD_PATHS if os.path.isfile(p)), '')
    if not bold and found:
        d, base = os.path.split(found)
        low = base.lower()
        for cand in os.listdir(d):
            cl = cand.lower()
            if cl != low and ('bold' in cl or 'bd' in cl) and cl.endswith(('.ttf', '.ttc', '.otf')):
                bold = os.path.join(d, cand)
                break
    _font_bold_file = bold or found
    return _font_file


@lru_cache(maxsize=64)
def _font(size, bold=False):
    from PIL import ImageFont

    path = _find_font()
    return ImageFont.truetype((_font_bold_file if bold else None) or path, size)


def _num(value):
    if isinstance(value, float):
        return f'{value:,.1f}'.removesuffix('.0')
    return f'{int(value or 0):,}'


def _text(d, xy, text, size, color=_INK, *, bold=False, anchor='lm', width=None):
    """按可用宽度缩放数字，保留完整的精确值。"""
    font = _font(size, bold)
    if width and (length := d.textlength(text, font=font)) > width:
        font = _font(max(1, int(size * width / length)), bold)
    d.text(xy, text, fill=color, font=font, anchor=anchor)


def _spark(d, x, y, r, color):
    t = r // 4
    d.polygon(
        [(x, y - r), (x + t, y - t), (x + r, y), (x + t, y + t), (x, y + r), (x - t, y + t), (x - r, y), (x - t, y - t)],
        fill=color,
    )


@lru_cache(maxsize=2)
def _header_background(width=_WIDTH):
    """只缓存与机器人、日期无关的底图。"""
    from PIL import Image, ImageDraw

    colors = Image.new('RGB', (3, 2))
    colors.putdata([(231, 241, 255), (216, 229, 255), (201, 211, 255), (223, 232, 254), (231, 226, 255), (212, 223, 255)])
    bg = colors.resize((width, 356), Image.Resampling.BICUBIC)
    d = ImageDraw.Draw(bg)
    size = 352 if width == _WIDTH else 368
    x = width - size
    _spark(d, x - 78, 114, 20, '#FFFFFF')
    _spark(d, x - 51, 88, 9, '#96ABF2')
    _spark(d, x - 27, 209, 12, '#FFFFFF')
    try:
        with Image.open(_AVATAR) as source:
            avatar = source.convert('RGBA').resize((size, size), Image.Resampling.LANCZOS)
        bg.paste(avatar, (x, 356 - size), avatar)
    except OSError:
        pass  # 未部署 Web 面板时保留渐变背景。
    fade = Image.linear_gradient('L').resize((width, 78))
    bg.paste(_BG, (0, 278, width, 356), fade)
    return bg


def _header(d, title, name, caption, width=_WIDTH):
    name_size, title_size, caption_size = (31, 76, 30) if width == _WIDTH else (40, 90, 40)
    name_limit = width - 590
    if name:
        name = ' '.join(str(name).split())[:64]
        font = _font(name_size, True)
        if d.textlength(name, font=font) > name_limit:
            while d.textlength(name + '…', font=font) > name_limit:
                name = name[:-1]
            name += '…'
        _spark(d, 87, 64, 17, _BLUE)
        _text(d, (118, 63), name, name_size, _BLUE, bold=True)
    _text(d, (66, 143), title, title_size, bold=True, width=width - 540)
    if caption:
        _text(d, (72, 227), caption, caption_size, '#465B87', width=width - 480)


def _finish(img, d, footer_y, elapsed_ms, note=''):
    size = 25 if img.width == _WIDTH else 34
    _text(d, (66, footer_y), 'ElainaBot', size + 1, _MUTED, bold=True)
    if note:
        _text(d, (img.width // 2, footer_y), note, size, _MUTED, anchor='mm', width=img.width - 580)
    if elapsed_ms is not None:
        _text(d, (img.width - 66, footer_y), f'查询耗时  {_num(elapsed_ms)} ms', size, _MUTED, anchor='rm')

    buf = BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _card(d, y, h, left=_MARGIN, right=_WIDTH - _MARGIN):
    d.rounded_rectangle((left, y, right, y + h), 34, fill='white')


def _metrics(d, y, items, stats, previous, *, primary=False):
    """每列将指标名和同期变化放在一行，留整行显示数值。"""
    label_size, value_size, offset = (31, 66, 71) if primary else (29, 51, 63)
    for i, (key, label) in enumerate(items):
        x = _MARGIN + i * _COL + _COL // 2
        if i:
            edge = x - _COL // 2
            d.line((edge, y, edge, y + 89), fill=_LINE, width=2)
        value = stats.get(key, 0)
        if previous and previous.get(key) is not None:
            change = int(value or 0) - int(previous[key])
            color = _UP if change > 0 else _DOWN if change < 0 else _MUTED
            delta = f'{change:+,}' if change else '持平'
            label_w = d.textlength(label, font=_font(label_size)) + 16
            w = min(d.textlength(delta, font=_font(27, True)), _COL - 42 - label_w)
            start = x - (label_w + w) / 2
            _text(d, (start, y), label, label_size, _MUTED)
            _text(d, (start + label_w, y), delta, 27, color, bold=True, width=w)
        else:
            _text(d, (x, y), label, label_size, _MUTED, anchor='mm')
        text = '—' if value is None else _num(value)
        _text(d, (x, y + offset), text, value_size, _BLUE if key == 'users' else _INK, bold=True, anchor='mm', width=_COL - 42)


def _activity(d, y, stats):
    """互动高峰只计有效互动，与下方的分时消息总量分开展示。"""
    d.line((80, y, _WIDTH - 80, y), fill=_LINE, width=2)
    cy = y + 52
    d.ellipse((85, cy - 15, 115, cy + 15), outline=_BLUE, width=3)
    d.line([(100, cy - 9), (100, cy), (107, cy + 4)], fill=_BLUE, width=3)
    _text(d, (132, cy), '互动高峰', 28, _MUTED)
    count = stats.get('peak_hour_count')
    peak = f'{int(stats.get("peak_hour") or 0):02d}:00   ·   {_num(count)} 条' if count else '暂无互动'
    _text(d, (266, cy), peak, 29, bold=True, width=315)
    if 'group_join' in stats:
        for x, label, key in ((635, '加群', 'group_join'), (839, '退群', 'group_leave')):
            d.line((x - 34, cy - 16, x - 34, cy + 16), fill=_LINE, width=2)
            _text(d, (x, cy), label, 28, _MUTED)
            _text(d, (x + 75, cy), _num(stats.get(key)), 32, bold=True, width=90)


def _hourly(d, y, hours):
    """每个柱子覆盖一小时，刻度对应时间区间的边界。"""
    for i, h in enumerate((19, 34, 26)):
        x = 82 + i * 13
        d.rounded_rectangle((x, y + 71 - h, x + 8, y + 71), 4, fill=_BLUE)
    _text(d, (134, y + 52), '分时消息量', 35, bold=True)
    maximum = max(hours)
    peak = hours.index(maximum)
    _text(d, (998, y + 53), f'最高  {peak:02d}:00–{peak + 1:02d}:00  ·  {_num(maximum)} 条', 28, _BLUE, anchor='rm', width=535)
    left, step, base = 96, 37, y + 247
    for h in (0, 70, 140):
        d.line((left, base - h, left + 24 * step, base - h), fill=_LINE, width=2)
    for i, count in enumerate(hours):
        if count:
            x = left + i * step + 6
            height = max(3, round(140 * count / maximum))
            color = _BLUE if count == maximum else '#A5B8FC'
            d.rounded_rectangle((x, base - height, x + 24, base), radius=min(7, height // 2), fill=color)
    for h in range(0, 25, 4):
        _text(d, (left + h * step, base + 35), f'{h:02d}:00', 24, _MUTED, anchor='mm')
    d.line((80, y + _CHART_HEIGHT, _WIDTH - 80, y + _CHART_HEIGHT), fill=_LINE, width=2)


def _ranking(d, x, y, w, h, title, items, key, accent):
    _card(d, y, h, x, x + w)
    left, right = x + 35, x + w - 35
    _spark(d, left + 16, y + 54, 18, accent)
    _text(d, (left + 50, y + 52), title, 34, bold=True)
    _text(d, (right, y + 54), '消息数', 24, _MUTED, anchor='rm')
    if not items:
        _text(d, (x + w // 2, y + (h + 70) // 2), '暂无数据', 28, _MUTED, anchor='mm')
        return
    counts = [int(row.get('c', row.get('message_count')) or 0) for row in items]
    maximum = max(counts) or 1
    for i, (row, count) in enumerate(zip(items, counts, strict=True)):
        cy = y + 128 + i * _RANK_ROW
        _text(d, (left, cy), f'{i + 1:02d}', 28, accent if not i else _MUTED, bold=True)
        start = left + 56
        value = _num(count)
        value_w = min(180, d.textlength(value, font=_font(30, True)))
        _text(d, (start, cy), mask_id(row.get(key)), 28, width=right - start - value_w - 14)
        _text(d, (right, cy), value, 30, bold=True, anchor='rm', width=value_w)
        d.rounded_rectangle((start, cy + 30, right, cy + 39), 5, fill=_LINE)
        if count:
            length = max(9, round((right - start) * count / maximum))
            d.rounded_rectangle((start, cy + 30, start + length, cy + 39), 5, fill=accent)


def render_dau_image(stats, title, sub_title='', y_stats=None, elapsed_ms=None, *, date=None, as_of=None):
    """渲染日活统计卡片；图像库或中文字体不可用时返回空值。"""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    if not _find_font():
        return None

    groups = (stats.get('top_groups') or [])[:3]
    users = (stats.get('top_users') or [])[:3]
    hours = stats.get('hourly_distribution')
    # 旧日报可能没有分时数据，不能让不完整的图表影响其余统计。
    show_chart = isinstance(hours, (tuple, list)) and len(hours) == 24 and all(isinstance(n, int) and n >= 0 for n in hours) and any(hours)
    overview_h = 296
    chart_h = _CHART_HEIGHT if show_chart else 0
    message_h = chart_h + 170
    rank_h = 108 + max(1, len(groups), len(users)) * _RANK_ROW
    top = 286
    message_y = top + overview_h + _GAP
    rank_y = message_y + message_h + _GAP
    footer_y = rank_y + rank_h + 48

    img = Image.new('RGB', (_WIDTH, footer_y + 48), _BG)
    img.paste(_header_background())
    d = ImageDraw.Draw(img)
    caption = f'{date:%Y.%m.%d}   周{"一二三四五六日"[date.weekday()]}' if date else ''
    if as_of:
        caption += f'   ·   截至 {as_of:%H:%M}'
    _header(d, title, sub_title, caption)
    _card(d, top, overview_h)
    _metrics(d, top + 57, [('users', '活跃用户'), ('groups_', '活跃群聊'), ('total', '消息总量')], stats, y_stats, primary=True)
    _activity(d, top + overview_h - 102, stats)

    _card(d, message_y, message_h)
    if show_chart:
        _hourly(d, message_y, hours)
    _metrics(d, message_y + chart_h + 49, [('received', '上行消息'), ('sent', '下行消息'), ('private', '私聊消息')], stats, y_stats)

    w = (_WIDTH - _MARGIN * 2 - _GAP) // 2
    _ranking(d, _MARGIN, rank_y, w, rank_h, '群聊活跃榜', groups, 'group_id', _BLUE)
    _ranking(d, _MARGIN + w + _GAP, rank_y, w, rank_h, '用户活跃榜', users, 'user_id', _VIOLET)
    return _finish(img, d, footer_y, elapsed_ms, '涨跌对比昨日同期' if y_stats else '')


def _trend_plot(img, d, days, bounds, peak, accent):
    """按日等距绘点。缺失值切断折线与填充，真实的 0 仍在基线上显示。"""
    from PIL import Image, ImageChops, ImageDraw

    left, top, right, bottom = bounds
    maximum = days[peak][1]
    # 纵轴从零起，每格步长向上取整，最多保留两位有效数字。
    step = max(1, (maximum + 1) // 2)
    unit = 10 ** max(0, len(str(step)) - 2)
    step = (step + unit - 1) // unit * unit
    for i in range(3):
        y = bottom - (bottom - top) * i // 2
        d.line((left, y, right, y), fill=_LINE, width=2)
        tick = i * step
        if tick >= 100_000_000:
            label = f'{tick / 100_000_000:g}亿'
        elif tick >= 10_000:
            label = f'{tick / 10_000:g}万'
        else:
            label = str(tick)
        _text(d, (left - 18, y), label, 33, _MUTED, anchor='rm', width=108)

    # 仅对折线与圆点做二倍采样，避免斜线锯齿。
    pad = 16
    width, height = right - left + 2 * pad, bottom - top + 2 * pad
    mask = Image.new('L', (width * 2, height * 2))
    area = ImageDraw.Draw(mask)
    line = Image.new('RGBA', mask.size)
    pen = ImageDraw.Draw(line)
    base = bottom - top + pad
    points = []
    for i, (day, count) in enumerate(days):
        x = pad + (right - left) * i / (len(days) - 1)
        if i in (0, 7, 14, 21, len(days) - 1):
            _text(d, (left + x - pad, bottom + 47), f'{day:%m/%d}', 33, _MUTED, anchor='mm')
        points.append(None if count is None else (round(2 * x), round(2 * (base - (bottom - top) * count / (2 * step)))))

    for valid, run in groupby(points, key=bool):
        if not valid:
            continue
        segment = list(run)
        if len(segment) > 1:
            area.polygon([(segment[0][0], 2 * base), *segment, (segment[-1][0], 2 * base)], fill=255)
            pen.line(segment, fill=accent, width=12, joint='curve')
    for i, point in enumerate(points):
        if point is None:
            continue
        x, y = point
        featured = i in (peak, len(days) - 1)
        color = _PEAK if i == peak else accent
        r = 23 if featured else 8
        pen.ellipse((x - r, y - r, x + r, y + r), fill=color, outline='white' if featured else None, width=5)

    gradient = Image.linear_gradient('L').point(lambda v: (255 - v) * 0.23).resize(mask.size)
    fill = Image.new('RGBA', mask.size, accent)
    fill.putalpha(ImageChops.multiply(gradient, mask))
    fill.alpha_composite(line)
    layer = fill.resize((width, height), Image.Resampling.LANCZOS)
    img.paste(layer, (left - pad, top - pad), layer)


def _trend_card(img, d, box, days, label, unit, accent):
    """单张趋势卡片保留独立的峰值、日均和纵轴范围。"""
    x, y, w, h = box
    right = x + w
    _card(d, y, h, x, right)
    _spark(d, x + 57, y + 57, 21, accent)
    _text(d, (x + 96, y + 55), label, 48, bold=True)
    values = [value for _, value in days]
    recorded = [v for v in values if v is not None]
    if not recorded:
        _text(d, (x + w // 2, y + (h + 60) // 2), '暂无记录', 38, _MUTED, anchor='mm')
        return

    maximum = max(recorded)
    peak = values.index(maximum)
    peak_label = f'{days[peak][0]:%m/%d}  最高 {_num(maximum)} {unit}'
    limit = w - 400
    _text(d, (right - 42, y + 56), peak_label, 36, _MUTED, anchor='rm', width=limit)
    marker = right - 68 - min(limit, d.textlength(peak_label, font=_font(36)))
    d.ellipse((marker - 9, y + 48, marker + 9, y + 66), fill=_PEAK)

    summary = [('今日', values[-1]), ('昨日', values[-2]), ('日均', sum(recorded) / len(recorded))]
    col = w // 3
    for i, (name, number) in enumerate(summary):
        left = x + i * col
        if i:
            d.line((left, y + 111, left, y + 153), fill=_LINE, width=2)
        value = _num(number) if number is not None else '—'
        value_width = min(col - 124, d.textlength(value, font=_font(47, True)))
        start = left + (col - 88 - value_width) / 2
        _text(d, (start, y + 133), name, 36, _MUTED)
        _text(d, (start + 88, y + 132), value, 47, accent if i == 0 else _INK, bold=True, width=value_width)
    _trend_plot(img, d, days, (x + 148, y + 201, right - 84, y + h - 86), peak, accent)


def render_dau_trend(days, bot_name, now, elapsed_ms=None):
    """近 30 天趋势按指标顺序从左到右排列，每行两张独立图表。"""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    if not days or not _find_font():
        return None

    top, height = 286, 442
    width = (_TREND_WIDTH - 2 * _MARGIN - _GAP) // 2
    rows = (len(TREND_METRICS) + 1) // 2
    footer_y = top + rows * (height + _GAP) - _GAP + 48
    img = Image.new('RGB', (_TREND_WIDTH, footer_y + 48), _BG)
    img.paste(_header_background(img.width))
    d = ImageDraw.Draw(img)
    caption = f'{days[0][0]:%Y.%m.%d} – {days[-1][0]:%Y.%m.%d}   ·   截至 {now:%H:%M}'
    _header(d, '近 30 天日活', bot_name, caption, img.width)

    missing = False
    for i, (key, (label, unit, accent)) in enumerate(TREND_METRICS.items()):
        row, column = divmod(i, 2)
        x = _MARGIN + column * (width + _GAP)
        y = top + row * (height + _GAP)
        series = [(day, counts.get(key)) for day, counts in days]
        missing |= any(value is None for _, value in series)
        _trend_card(img, d, (x, y, width, height), series, label, unit, accent)
    return _finish(img, d, footer_y, elapsed_ms, '日均仅统计各项有记录的日期' if missing else '')
