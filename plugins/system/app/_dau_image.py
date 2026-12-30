"""用框架自带头像和消息汇总渲染日活趋势与日报。"""

import math
import os
from functools import lru_cache
from io import BytesIO
from itertools import groupby, pairwise
from pathlib import Path

from ._shared import mask_id

_AVATAR = Path(__file__).resolve().parents[3] / 'web' / 'dist' / 'favicon.png'
_WIDTH = 1440
_MARGIN = 56
_GAP = 32
_FULL = _WIDTH - 2 * _MARGIN
_HALF = (_FULL - _GAP) // 2
_TOP = 282
_CHANGE_H = 492
_RIGHT = _MARGIN + _HALF + _GAP
_DISTRIBUTION_H = 360
_LINE_H = 460
_SUMMARY_ROW = 50
_ACTIVITY_H = 584
_INK = '#2E2B34'
_MUTED = '#736F80'
_SOFT = '#938C9F'
_LINE = (114, 106, 138, 36)
_BLUE = '#3483FF'
_VIOLET = '#8959F6'
_PINK = '#FA7099'
_TEAL = '#12B5A5'
_ORANGE = '#FF981A'

# 字段、标题、峰值单位和折线颜色。查询、图片与文字回退共用相同顺序。
TREND_METRICS = {
    'active_users': ('活跃用户', '人', _VIOLET),
    'active_groups': ('活跃群聊', '个', '#179FE8'),
    'total_messages': ('消息总量', '条', _VIOLET),
    'received_messages': ('上行消息', '条', _TEAL),
    'sent_messages': ('下行消息', '条', _PINK),
    'group_join_count': ('加群', '个', _TEAL),
    'group_leave_count': ('退群', '个', '#FC897C'),
    'friend_add_count': ('新增好友', '人', '#28AADF'),
    'friend_remove_count': ('删除好友', '人', '#EA7BAC'),
}

_ACTIVITY_KEYS = ('active_users', 'active_groups')
_MESSAGE_KEYS = ('total_messages', 'received_messages', 'sent_messages')

_DAILY_OVERVIEW = {
    'active_users': ('users', 'USERS'),
    'active_groups': ('groups_', 'GROUPS'),
    'total_messages': ('total', 'MESSAGES'),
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
    if value is None:
        return '—'
    if isinstance(value, float):
        return f'{value:,.1f}'.removesuffix('.0')
    return f'{int(value):,}'


def _mean(values):
    recorded = [v for v in values if v is not None]
    return sum(recorded) / len(recorded) if recorded else None


def _text(d, xy, text, size, color=_INK, *, bold=False, anchor='lm', width=None, stroke=0, stroke_fill=None):
    """按可用宽度缩放数字，保留完整的精确值。"""
    font = _font(size, bold)
    if width and (length := d.textlength(text, font=font)) > width:
        font = _font(max(1, int(size * width / length)), bold)
    d.text(xy, text, fill=color, font=font, anchor=anchor, stroke_width=stroke, stroke_fill=stroke_fill)
    return d.textlength(text, font=font)


def _caps(d, x, y, text, size=20, spacing=2):
    for char in text:
        x += _text(d, (x, y), char, size, _SOFT) + spacing


def _spark(d, x, y, r, color):
    t = r // 4
    d.polygon(
        [(x, y - r), (x + t, y - t), (x + r, y), (x + t, y + t), (x, y + r), (x - t, y + t), (x - r, y), (x - t, y - t)],
        fill=color,
    )


@lru_cache(maxsize=1)
def _header_background():
    """保留原版星光和立绘，页头下沿渐隐到报表底色。"""
    from PIL import Image, ImageDraw

    colors = Image.new('RGB', (3, 2))
    colors.putdata([(231, 241, 255), (216, 229, 255), (201, 211, 255), (223, 232, 254), (231, 226, 255), (212, 223, 255)])
    bg = colors.resize((_WIDTH, 356), Image.Resampling.BICUBIC)
    d = ImageDraw.Draw(bg)
    size = 352
    x = _WIDTH - size
    _spark(d, x - 78, 114, 20, '#FFFFFF')
    _spark(d, x - 51, 88, 9, '#96ABF2')
    _spark(d, x - 27, 209, 12, '#FFFFFF')
    try:
        with Image.open(_AVATAR) as source:
            avatar = source.convert('RGBA').resize((size, size), Image.Resampling.LANCZOS)
        bg.paste(avatar, (x, bg.height - size), avatar)
    except OSError:
        pass  # 未部署 Web 面板时保留渐变背景。
    fade = Image.new('L', bg.size, 255)
    fade.paste(Image.linear_gradient('L').resize((_WIDTH, 110)).transpose(Image.Transpose.FLIP_TOP_BOTTOM), (0, bg.height - 110))
    bg.putalpha(fade)
    return bg


def _canvas(height, title, name, caption):
    """生成柔和的多色渐变，卡片在同一张底图上半透明叠绘。"""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None, None
    if not _find_font():
        return None, None

    colors = Image.new('RGB', (3, 6))
    colors.putdata(
        [
            (229, 237, 255),
            (226, 227, 255),
            (215, 222, 255),
            (252, 205, 228),
            (247, 216, 237),
            (244, 239, 253),
            (255, 242, 244),
            (235, 220, 251),
            (239, 235, 255),
            (255, 254, 254),
            (249, 248, 255),
            (248, 246, 255),
            (254, 254, 255),
            (250, 251, 255),
            (242, 248, 255),
            (255, 255, 255),
            (235, 244, 255),
            (214, 232, 255),
        ]
    )
    img = colors.resize((_WIDTH, height), Image.Resampling.BICUBIC)
    header = _header_background()
    img.paste(header, (0, 0), header)
    d = ImageDraw.Draw(img, 'RGBA')
    if name:
        name = ' '.join(str(name).split())[:64]
        font = _font(34, True)
        if d.textlength(name, font=font) > 820:
            while d.textlength(name + '…', font=font) > 820:
                name = name[:-1]
            name += '…'
        _spark(d, 77, 63, 17, '#4865DD')
        _text(d, (108, 61), name, 34, '#4865DD', bold=True)
    _text(d, (_MARGIN, 140), title, 82, '#1C2B4C', bold=True, width=_WIDTH - 540)
    if caption:
        _text(d, (_MARGIN + 4, 224), caption, 32, '#465B87', width=_WIDTH - 480)
    return img, d


def _finish(img, d, elapsed_ms, note=''):
    from PIL import Image, ImageDraw

    y = img.height - 61
    _text(d, (_MARGIN, y), 'ElainaBot', 30, '#524F60', bold=True)
    if note:
        _text(d, (_WIDTH // 2, y), note, 23, _MUTED, anchor='mm', width=_FULL - 500)
    if elapsed_ms is not None:
        _text(d, (_WIDTH - _MARGIN, y), f'查询耗时  {_num(elapsed_ms)} ms', 23, _MUTED, anchor='rm')

    mask = Image.new('L', img.size)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, _WIDTH - 1, img.height - 1), 66, fill=255)
    img.putalpha(mask)
    buf = BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue()


def _card(d, x, y, w, h, title='', english='', accent=_BLUE):
    d.rounded_rectangle((x, y, x + w, y + h), 18, fill=(250, 249, 252, 141), outline=(138, 126, 154, 25), width=2)
    if title:
        cy = y + (h // 2 if h < 120 else 46)
        d.rounded_rectangle((x + 26, cy - 20, x + 37, cy + 19), 6, fill=accent)
        length = _text(d, (x + 54, cy - 2), title, 35, bold=True)
        _caps(d, x + 72 + length, cy + 1, english)


def _daily_overview(d, height, stats, previous):
    gap = 25
    w = (_FULL - gap * (len(_DAILY_OVERVIEW) - 1)) // len(_DAILY_OVERVIEW)
    for i, (key, (field, english)) in enumerate(_DAILY_OVERVIEW.items()):
        label, unit, _ = TREND_METRICS[key]
        note, color = '', _MUTED
        value = stats.get(field)
        if previous and previous.get(field) is not None and value is not None:
            diff = value - previous[field]
            note = f'{diff:+,}' if diff else '持平'
            color = '#D5466C' if diff > 0 else '#098A78' if diff < 0 else _MUTED

        left = _MARGIN + i * (w + gap)
        _card(d, left, _TOP, w, height)
        x = left + 30
        label_w = _text(d, (x, _TOP + 39), label, 29, bold=True)
        _caps(d, x + label_w + 15, _TOP + 42, english, 19)
        length = _text(d, (x, _TOP + 129), _num(value), 60, bold=True, width=w - 102, anchor='ls')
        if value is not None:
            _text(d, (x + length + 9, _TOP + 126), unit, 26, '#635B68', anchor='ls')
        if note:
            _text(d, (x, _TOP + 161), note, 23, color, width=w - 60)


def _distribution(img, d, y, stats, *, paired):
    """日报按收发方向展示占比，旧归档缺少收发明细时不推算。"""
    from PIL import Image, ImageDraw

    total = stats.get('total')
    received, sent = stats.get('received'), stats.get('sent')
    w, h = (_HALF, _ACTIVITY_H) if paired else (_FULL, _DISTRIBUTION_H)
    _card(d, _MARGIN, y, w, h, '消息分布', 'DISTRIBUTION')
    if None in (total, received, sent) or not 0 <= received + sent <= total or (total and not (received or sent)):
        _text(d, (_MARGIN + w // 2, y + h // 2 + 26), '暂无收发明细', 28, _MUTED, anchor='mm')
        return
    parts = [('上行消息', received, _TEAL), ('下行消息', sent, _PINK)]
    cx, cy, radius = (_MARGIN + w // 2, y + 245, 145) if paired else (286, y + 207, 112)
    ring = Image.new('RGBA', (672, 672))
    pen = ImageDraw.Draw(ring)
    if total > received + sent:
        pen.ellipse((6, 6, 665, 665), outline='#E4DFEA', width=108)
        _text(d, (_MARGIN + w - 28, y + 45), f'未分类 {_num(total - received - sent)} 条', 20, _MUTED, anchor='rm', width=w - 425)
    angle = -90
    for _, count, color in parts:
        if count:
            sweep = 360 * count / total
            gap = min(1.2, sweep / 5) if count < total else 0
            pen.arc((6, 6, 665, 665), angle + gap, angle + sweep - gap, fill=color, width=108)
            angle += sweep
    if not total:
        pen.ellipse((6, 6, 665, 665), outline='#E4DFEA', width=108)
    ring = ring.resize((radius * 2, radius * 2), Image.Resampling.LANCZOS)
    img.paste(ring, (cx - radius, cy - radius), ring)
    _text(d, (cx, cy - 12), _num(total), 54 if paired else 44, bold=True, anchor='mm', width=radius * 1.2)
    _text(d, (cx, cy + 34), 'MESSAGES', 18 if paired else 16, _MUTED, anchor='mm')

    # 日报和时钟图同排时，图例及进度条移到圆环下方。
    if paired:
        left, bar_end, count_x, ratio_x = _MARGIN + 34, 412, 548, 667
        first_y = y + 451
    else:
        left = 480
        bar_end, count_x, ratio_x = 1010, 1200, 1350
        first_y = y + 204
        _text(d, (left + 42, y + 128), '消息类型', 22, _SOFT)
        _text(d, (count_x, y + 128), '消息量', 22, _SOFT, anchor='rm')
        _text(d, (ratio_x, y + 128), '占比', 22, _SOFT, anchor='rm')
        d.line((left, y + 156, 1350, y + 156), fill=_LINE, width=2)
    start = left + (166 if paired else 186)
    for i, (label, count, color) in enumerate(parts):
        row = first_y + i * 76
        d.rounded_rectangle((left + 2, row - 11, left + 24, row + 11), 6, fill=color)
        _text(d, (left + 42, row), label, 25, bold=True)
        ratio = count / total if total else 0
        d.rounded_rectangle((start, row - 11, bar_end, row + 11), 11, fill=(110, 98, 143, 20))
        if count:
            length = max(2, round(ratio * (bar_end - start)))
            d.rounded_rectangle((start, row - 11, start + length, row + 11), min(length // 2, 11), fill=color)
        _text(d, (count_x, row), _num(count), 27, bold=True, anchor='rm', width=count_x - bar_end - 22)
        _text(d, (ratio_x, row), f'{ratio:.1%}' if total else '—', 25, _MUTED, anchor='rm')


def _axis(d, bounds, maximum, average, ticks=4):
    """纵轴从零起，选取便于阅读的整数刻度，虚线标注均值。"""
    left, top, right, bottom = bounds
    power = 10 ** max(0, len(str(int(maximum / ticks))) - 1)
    step = max(1, math.ceil(maximum / (ticks * power))) * power
    ticks = max(1, math.ceil(maximum / step))
    scale = (bottom - top) / (ticks * step)
    for i in range(ticks + 1):
        value = step * i
        y = round(bottom - value * scale)
        d.line((left, y, right, y), fill=_LINE, width=2 if i == 0 else 1)
        if value >= 100_000_000:
            label = f'{value / 100_000_000:g}亿'
        elif value >= 10_000:
            label = f'{value / 10_000:g}万'
        else:
            label = str(value)
        _text(d, (left - 12, y), label, 21, _MUTED, anchor='rm', width=74)
    if average:
        y = round(bottom - average * scale)
        for x in range(left, right - 7, 14):
            d.line((x, y, x + 7, y), fill=(91, 87, 110, 130), width=2)
    return scale


def _smooth(points):
    """相邻采样点间使用单调三次插值，极值处保持水平，避免曲线超出实际范围。"""
    slopes = [b[1] - a[1] for a, b in pairwise(points)]
    tangents = [slopes[0], *(2 * a * b / (a + b) if a * b > 0 else 0 for a, b in pairwise(slopes)), slopes[-1]]
    curve = [points[0]]
    for i, ((x, y), (end_x, end_y)) in enumerate(pairwise(points)):
        n = max(2, (end_x - x) // 4)
        for j in range(1, n + 1):
            t = j / n
            slope = (1 - t) * tangents[i] - t * tangents[i + 1]
            dy = (end_y - y) * (3 - 2 * t) * t * t + slope * t * (1 - t)
            curve.append((round(x + (end_x - x) * t), round(y + dy)))
    return curve


def _line_chart(img, bounds, values, scale, accent):
    """折线和面积在缺失日期断开，真实的零值仍在基线上显示。"""
    from PIL import Image, ImageChops, ImageDraw

    maximum = max((v for v in values if v is not None), default=None)
    if maximum is None:
        return
    left, top, right, bottom = bounds
    pad = 10
    width, height = right - left + 2 * pad, bottom - top + 2 * pad
    mask = Image.new('L', (width * 2, height * 2))
    area = ImageDraw.Draw(mask)
    line = Image.new('RGBA', mask.size)
    pen = ImageDraw.Draw(line)
    base = 2 * (bottom - top + pad)
    step = (right - left) / max(1, len(values) - 1)
    start = pad if len(values) > 1 else pad + step / 2
    points = [None if v is None else (round(2 * (start + step * i)), round(base - 2 * scale * v)) for i, v in enumerate(values)]
    for valid, run in groupby(points, key=bool):
        if not valid:
            continue
        segment = list(run)
        if len(segment) > 1:
            curve = _smooth(segment)
            area.polygon([(curve[0][0], base), *curve, (curve[-1][0], base)], fill=255)
            pen.line(curve, fill=accent, width=8, joint='curve')
        for x, y in segment:
            pen.ellipse((x - 9, y - 9, x + 9, y + 9), fill=accent)
    if maximum:
        x, y = points[values.index(maximum)]
        pen.ellipse((x - 17, y - 17, x + 17, y + 17), fill=accent, outline='white', width=5)
    gradient = Image.linear_gradient('L').point(lambda v: (255 - v) * 0.17).resize(mask.size)
    fill = Image.new('RGBA', mask.size, accent)
    fill.putalpha(ImageChops.multiply(gradient, mask))
    fill.alpha_composite(line)
    layer = fill.resize((width, height), Image.Resampling.LANCZOS)
    img.paste(layer, (left - pad, top - pad), layer)


def _bars(d, bounds, series, scale):
    """同一日期的两项数据并排绘制。缺档留空，实际为零时保留基线标记。"""
    left, _, right, bottom = bounds
    step = (right - left) / len(series[0][0])
    paired = len(series) == 2
    width = min(26, round(step * 0.34)) if paired else round(step * 0.70)
    for column, (values, accent) in enumerate(series):
        maximum = max((v for v in values if v is not None), default=None)
        for i, value in enumerate(values):
            center = left + step * (i + 0.5)
            if paired:
                center += (column - 0.5) * (width + 2)
            x = round(center)
            if value is None:
                if not paired:
                    _text(d, (x, bottom - 12), '–', 19, _MUTED, anchor='mm')
                continue
            y = bottom - max(2, round(value * scale))
            radius = min(9, width // 3, (bottom - y) // 2)
            color = accent if paired or value == maximum else accent + '85'
            start = x - width // 2
            d.rounded_rectangle((start, y, start + width - 1, bottom), radius, fill=color, corners=(True, True, False, False))
            if not paired:
                _text(d, (x, y - 20), _num(value), 22, anchor='mm', width=step - 8, stroke=3, stroke_fill='#F7F3FC')


def _date_ticks(d, days, bounds, *, wide=False, bars=False):
    left, _, right, bottom = bounds
    intervals = min(len(days) - 1, 10 if wide else 4)
    step = (right - left) / max(1, len(days) if bars else len(days) - 1)
    for i in range(intervals + 1):
        index = round(i * (len(days) - 1) / max(1, intervals))
        tick_x = left + (index + (0.5 if bars or not intervals else 0)) * step
        _text(d, (tick_x, bottom + 29), f'{days[index][0]:%m/%d}', 21, _MUTED, anchor='mm')


def _comparison(img, d, x, y, days, title, english, keys, *, bars=False):
    """每组指标共用日期和纵轴，分别计算有记录日期的均值和峰值。"""
    w, h = (_HALF, _CHANGE_H) if bars else (_FULL, _LINE_H + len(keys) * _SUMMARY_ROW)
    _card(d, x, y, w, h, title, english, TREND_METRICS[keys[0]][2])
    series = [([counts.get(key) for _, counts in days], TREND_METRICS[key][2]) for key in keys]
    maximum = max((v for values, _ in series for v in values if v is not None), default=None)
    if maximum is None:
        _text(d, (x + w // 2, y + h // 2 + 24), '暂无记录', 26, _MUTED, anchor='mm')
        return

    if bars:
        bounds = (x + 84, y + 100, x + w - 32, y + 277)
        scale = _axis(d, bounds, maximum, None, ticks=3)
        _bars(d, bounds, series, scale)
        columns = [(225, 65, '今日'), (322, 78, '昨日'), (419, 78, '日均'), (615, 176, '峰值日期 / 数量')]
    else:
        bounds = (x + 102, y + 110, x + w - 57, y + 347)
        scale = _axis(d, bounds, maximum, None, ticks=5)
        for values, color in series:
            _line_chart(img, bounds, values, scale, color)
        # 图例与汇总表均按折线顺序排列，避免两条线接近时难以辨认。
        left = x + w - 32 - 190 * len(keys)
        for i, key in enumerate(keys):
            label, _, color = TREND_METRICS[key]
            cx = left + i * 190 + 36
            d.line((cx - 21, y + 46, cx + 21, y + 46), fill=color, width=4)
            d.ellipse((cx - 6, y + 40, cx + 6, y + 52), fill=color)
            _text(d, (cx + 34, y + 45), label, 24)
        columns = [(434, 212, '今日'), (694, 228, '昨日'), (954, 228, '日均'), (1286, 306, '峰值日期 / 数量')]
    _date_ticks(d, days, bounds, wide=not bars, bars=bars)

    header_y = bounds[3] + 76
    for offset, _, label in columns:
        _text(d, (x + offset, header_y), label, 20 if bars else 22, _MUTED, anchor='rm')
    d.line((x + 30, header_y + 22, x + w - 30, header_y + 22), fill=_LINE, width=2)
    for i, (key, (values, color)) in enumerate(zip(keys, series, strict=True)):
        cy = header_y + 51 + i * _SUMMARY_ROW
        label, unit, _ = TREND_METRICS[key]
        d.rounded_rectangle((x + 31, cy - 9, x + 49, cy + 9), 5, fill=color)
        _text(d, (x + 62, cy), label, 23 if bars else 25, bold=True)
        high = max((v for v in values if v is not None), default=None)
        summary = [values[-1], values[-2] if len(values) > 1 else None, _mean(values), high]
        for (offset, limit, _), value in zip(columns, summary, strict=True):
            text = _num(value)
            if value is not None:
                if not bars:
                    text += f' {unit}'
                if offset == columns[-1][0]:
                    text = f'{days[values.index(high)][0]:%m/%d}  /  {text}'
            _text(d, (x + offset, cy), text, 23 if bars else 25, anchor='rm', width=limit)


def _valid_hours(hours):
    return isinstance(hours, (tuple, list)) and len(hours) == 24 and all(isinstance(n, int) and n >= 0 for n in hours) and any(hours)


def _clock_chart(img, d, x, y, hours, n_days=None):
    """扇形长度对应同一小时的累计收发量，不与只计有效互动的高峰混用。"""
    from PIL import Image, ImageDraw

    title, english = ('活跃时段', 'ACTIVE HOURS') if n_days else ('分时消息量', 'HOURLY MESSAGES')
    _card(d, x, y, _HALF, _ACTIVITY_H, title, english, _ORANGE)
    cx, cy = x + _HALF // 2, y + 302
    wheel = Image.new('RGBA', (800, 800))
    pen = ImageDraw.Draw(wheel)
    for r in range(140, 381, 60):
        pen.ellipse((400 - r, 400 - r, 400 + r, 400 + r), outline=(114, 104, 142, 65 if r == 380 else 36), width=3 if r == 380 else 2)
    maximum = max(hours)
    for hour, count in enumerate(hours):
        angle = hour * 15 - 90
        if hour % 3 == 0:
            a = math.radians(angle)
            _text(d, (cx + math.cos(a) * 216, cy + math.sin(a) * 216), f'{hour}时', 21, _MUTED, anchor='mm')
        if count:
            depth = max(4, round(240 * count / maximum))
            r = 140 + depth
            pen.arc((400 - r, 400 - r, 400 + r, 400 + r), angle - 5.5, angle + 5.5, fill=_VIOLET if count == maximum else '#CBB7FA', width=depth)
    wheel = wheel.resize((400, 400), Image.Resampling.LANCZOS)
    img.paste(wheel, (cx - 200, cy - 200), wheel)
    peak = hours.index(maximum)
    _text(d, (cx, cy - 14), f'{peak:02d}:00', 32, bold=True, anchor='mm')
    _text(d, (cx, cy + 21), '消息峰值', 19, _MUTED, anchor='mm')
    prefix = f'{n_days} 天累计  ·  ' if n_days else ''
    peak_note = f'{prefix}{peak:02d}:00–{peak + 1:02d}:00  共 {_num(maximum)} 条'
    _text(d, (cx, y + _ACTIVITY_H - 35), peak_note, 22, _MUTED, anchor='mm', width=_HALF - 60)


def _weekdays(d, x, y, days, w, height):
    """不同星期几的样本天数可能不同，按各自有记录的日期求平均。"""
    _card(d, x, y, w, height, '周内分布', 'BY WEEKDAY', '#14A9ED')
    values = [_mean(row.get('active_users') for day, row in days if day.weekday() == i) for i in range(7)]
    if all(v is None for v in values):
        _text(d, (x + w // 2, y + height // 2 + 24), '暂无记录', 26, _MUTED, anchor='mm')
        return
    average = _mean(row.get('active_users') for _, row in days)
    _text(d, (x + w - 28, y + 45), '日均活跃用户数', 22, _MUTED, anchor='rm')
    left, right, bottom = x + 96, x + w - 32, y + height - 103
    bounds = (left, y + 128, right, bottom)
    scale = _axis(d, bounds, max(v for v in values if v is not None), average)
    _bars(d, bounds, [(values, _VIOLET)], scale)
    for i, day in enumerate('一二三四五六日'):
        _text(d, (left + (i + 0.5) * (right - left) / 7, bottom + 27), f'周{day}', 22, _MUTED, anchor='mm')
    _text(d, (x + w // 2, y + height - 35), f'虚线为全期日均  {_num(average)} 人', 22, _MUTED, anchor='mm')


def render_dau_trend(days, bot_name, now, elapsed_ms=None):
    """近 30 天日活，旧归档没有分时数据时自动收起时钟图。"""
    if not days:
        return None

    records = [hours for _, row in days if _valid_hours(hours := row.get('hourly_distribution'))]
    messages_y = _TOP + _LINE_H + len(_ACTIVITY_KEYS) * _SUMMARY_ROW + _GAP
    activity_y = messages_y + _LINE_H + len(_MESSAGE_KEYS) * _SUMMARY_ROW + _GAP
    activity_h = _ACTIVITY_H if records else 408
    change_y = activity_y + activity_h + _GAP
    height = change_y + _CHANGE_H + 122
    caption = f'{days[0][0]:%Y.%m.%d} – {days[-1][0]:%Y.%m.%d}  ·  截至 {now:%H:%M}'
    img, d = _canvas(height, f'近 {len(days)} 天日活', bot_name, caption)
    if img is None:
        return None
    _comparison(img, d, _MARGIN, _TOP, days, '活跃趋势', 'ACTIVITY', _ACTIVITY_KEYS)
    _comparison(img, d, _MARGIN, messages_y, days, '消息总量趋势', 'MESSAGES', _MESSAGE_KEYS)
    if records:
        _clock_chart(img, d, _MARGIN, activity_y, [sum(column) for column in zip(*records, strict=True)], len(records))
    _weekdays(d, _RIGHT if records else _MARGIN, activity_y, days, _HALF if records else _FULL, activity_h)
    _comparison(img, d, _MARGIN, change_y, days, '群聊变动', 'GROUPS', ('group_join_count', 'group_leave_count'), bars=True)
    _comparison(img, d, _RIGHT, change_y, days, '好友变动', 'FRIENDS', ('friend_add_count', 'friend_remove_count'), bars=True)
    return _finish(img, d, elapsed_ms, '缺少记录的日期不计入日均值')


def _activity(d, y, stats):
    _card(d, _MARGIN, y, _FULL, 108, '互动高峰', 'PEAK HOUR', _ORANGE)
    count = stats.get('peak_hour_count')
    hour = int(stats.get('peak_hour') or 0)
    peak = f'{hour:02d}:00–{hour + 1:02d}:00  ·  {_num(count)} 条' if count else '暂无互动'
    _text(d, (432, y + 51), peak, 29, bold=True, width=400)
    if 'group_join' in stats:
        for x, label, key in ((900, '加群', 'group_join'), (1154, '退群', 'group_leave')):
            d.line((x - 32, y + 27, x - 32, y + 81), fill=_LINE, width=2)
            _text(d, (x, y + 51), label, 25, _MUTED)
            _text(d, (x + 78, y + 50), _num(stats.get(key)), 34, bold=True, width=121)


def _ranking(d, x, y, height, items, key, title, english, accent):
    _card(d, x, y, _HALF, height, title, english, accent)
    if not items:
        _text(d, (x + _HALF // 2, y + (height + 72) // 2), '暂无数据', 25, _MUTED, anchor='mm')
        return
    counts = [int(row.get('c', row.get('message_count')) or 0) for row in items]
    maximum = max(counts) or 1
    left, right = x + 99, x + _HALF - 33
    for i, (row, count) in enumerate(zip(items, counts, strict=True)):
        cy = y + 124 + i * 92
        d.ellipse((x + 30, cy - 12, x + 82, cy + 40), fill=accent + '22')
        _text(d, (x + 56, cy + 13), f'{i + 1:02d}', 23, accent, bold=True, anchor='mm')
        _text(d, (left, cy), mask_id(row.get(key)), 28, width=274)
        _text(d, (right, cy), f'{_num(count)} 条', 26, bold=True, anchor='rm', width=217)
        d.rounded_rectangle((left, cy + 33, right, cy + 46), 7, fill=(110, 98, 143, 20))
        if count:
            length = max(12, round((right - left) * count / maximum))
            d.rounded_rectangle((left, cy + 33, left + length, cy + 46), 7, fill=accent)


def render_dau_image(stats, title, sub_title='', y_stats=None, elapsed_ms=None, *, date=None, as_of=None):
    """单日活跃统计；图像库或中文字体不可用时交给调用方发送文字。"""
    groups = (stats.get('top_groups') or [])[:3]
    users = (stats.get('top_users') or [])[:3]
    hours = stats.get('hourly_distribution')
    show_chart = _valid_hours(hours)
    overview_h = 194 if y_stats else 158
    top = _TOP + overview_h + _GAP
    activity_y = top + (_ACTIVITY_H if show_chart else _DISTRIBUTION_H) + _GAP
    rank_y = activity_y + 108 + _GAP
    rank_h = 114 + max(1, len(groups), len(users)) * 92
    caption = f'{date:%Y.%m.%d}  周{"一二三四五六日"[date.weekday()]}' if date else ''
    if as_of:
        caption += f'  ·  截至 {as_of:%H:%M}'
    img, d = _canvas(rank_y + rank_h + 122, title, sub_title, caption)
    if img is None:
        return None
    _daily_overview(d, overview_h, stats, y_stats)
    _distribution(img, d, top, stats, paired=show_chart)
    if show_chart:
        _clock_chart(img, d, _RIGHT, top, hours)
    _activity(d, activity_y, stats)
    _ranking(d, _MARGIN, rank_y, rank_h, groups, 'group_id', '活跃群聊', 'TOP GROUPS', _PINK)
    _ranking(d, _RIGHT, rank_y, rank_h, users, 'user_id', '活跃用户', 'TOP USERS', _VIOLET)
    return _finish(img, d, elapsed_ms, '各项涨跌均与昨日同期对比' if y_stats else '')
