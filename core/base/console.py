"""控制台输出捕获 — Tee stdout/stderr 到环形缓冲, 供 web 面板实时展示"""

import contextlib
import re
import sys
import threading
from collections import deque
from datetime import datetime

MAX_LINES = 500
MAX_LINE_CHARS = 16 * 1024
_TRUNCATED = '…（已截断）'

_ANSI_RE = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
_LEVEL_RE = re.compile(r' - (DEBUG|INFO|WARNING|ERROR|CRITICAL)\s*-? ')

_lines: deque[dict] = deque(maxlen=MAX_LINES)
_lock = threading.Lock()
_callbacks: list = []
_installed = False
_tls = threading.local()
_last_level: dict[str, str] = {}


class _Tee:
    """写入原始流的同时按行捕获到缓冲"""

    def __init__(self, raw, stream_name):
        self._raw = raw
        self._name = stream_name
        self._buf = ''
        self._buf_lock = threading.Lock()

    def write(self, s):
        with contextlib.suppress(Exception):
            self._raw.write(s)
        with contextlib.suppress(Exception):
            self._capture(s)
        return len(s)

    def _capture(self, s):
        if not isinstance(s, str):
            s = str(s)
        # 原始流照常写入。面板只保留行首，丢弃超长行的剩余部分直到换行。
        start = 0
        while start < len(s):
            end = s.find('\n', start)
            stop = len(s) if end == -1 else end
            with self._buf_lock:
                # 多保留一个字符作为截断标记，整行只拼接一次提示。
                space = MAX_LINE_CHARS + 1 - len(self._buf)
                if space:
                    self._buf += s[start:min(stop, start + space)]
                if end == -1:
                    break
                line, self._buf = self._buf, ''
            if len(line) > MAX_LINE_CHARS:
                line = line[:MAX_LINE_CHARS - len(_TRUNCATED)] + _TRUNCATED
            _emit(self._name, line)
            start = end + 1

    def flush(self):
        with contextlib.suppress(Exception):
            self._raw.flush()

    def isatty(self):
        try:
            return self._raw.isatty()
        except Exception:
            return False

    def fileno(self):
        return self._raw.fileno()

    def writable(self):
        return True

    @property
    def encoding(self):
        return self._raw.encoding

    @property
    def errors(self):
        return self._raw.errors


def _emit(stream, line):
    if _tls.__dict__.get('busy'):
        return
    text = _ANSI_RE.sub('', line).rstrip('\r')
    if not text.strip():
        return
    m = _LEVEL_RE.search(text)
    if m:
        level = m.group(1)
        _last_level[stream] = level
    else:
        # 无等级标记的续行 (如 traceback) 继承同流上一行的等级
        level = _last_level.get(stream, 'ERROR' if stream == 'stderr' else 'INFO')
    entry = {
        'timestamp': datetime.now().isoformat(' ', 'seconds'),
        'stream': stream,
        'level': level,
        'content': text,
    }
    with _lock:
        _lines.append(entry)
    _tls.busy = True
    try:
        for cb in _callbacks:
            with contextlib.suppress(Exception):
                cb(entry)
    finally:
        _tls.busy = False


def install():
    """接管 stdout/stderr (幂等)"""
    global _installed
    if _installed:
        return
    _installed = True
    if not isinstance(sys.stdout, _Tee):
        sys.stdout = _Tee(sys.stdout, 'stdout')
    if not isinstance(sys.stderr, _Tee):
        sys.stderr = _Tee(sys.stderr, 'stderr')


def get_lines() -> list[dict]:
    """获取缓冲中的控制台日志"""
    with _lock:
        return list(_lines)


def on_line(callback):
    """注册新行回调 (在写入线程同步调用)"""
    if callback not in _callbacks:
        _callbacks.append(callback)
