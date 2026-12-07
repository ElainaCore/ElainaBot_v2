"""通过随附的跨平台转换器将常见音频转换为 Tencent SILK。"""

import asyncio
import contextlib
import os
import platform
import shutil
import subprocess
import tempfile
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

from core.base.tasks import finish_before_cancel

SUPPORTED_RATES = (8000, 12000, 16000, 24000, 32000, 44100, 48000)
DEFAULT_RATE = 24000
DEFAULT_BITRATE = 24000
DEFAULT_COMPLEXITY = 0
_SILK_HEADERS = (b'\x02#!SILK_V3', b'#!SILK_V3')
_RUNTIME_ROOT = Path(__file__).resolve().parents[1] / 'silk_converter'
_CONVERT_TIMEOUT = 60
_MAX_CONCURRENT_CONVERSIONS = 2
_INPUT_BUDGET = 100 * 1024 * 1024
_WAITING_BYTE_BUDGET = 4 * 1024 * 1024
_admission_lock = threading.Lock()
_active_inputs: dict[asyncio.Task, int] = {}
_waiting_inputs: OrderedDict[asyncio.Task, tuple[int, bool, asyncio.Future[None]]] = OrderedDict()
_waiting_bytes = 0
_waiting_buffers = 0
_pool: ThreadPoolExecutor | None = None


def _fits_input(size):
    # 兼容单个已持有的大缓冲或大文件，超过并发字节预算时独占处理。
    return len(_active_inputs) < _MAX_CONCURRENT_CONVERSIONS and (
        not _active_inputs or sum(_active_inputs.values()) + size <= _INPUT_BUDGET
    )


def _wake_voice_inputs():
    """持有准入锁时按先后次序移交额度，大文件不会被后续小文件一直插队。"""
    global _waiting_bytes, _waiting_buffers
    while _waiting_inputs:
        task = next(iter(_waiting_inputs))
        size, buffered, ready = _waiting_inputs[task]
        if not _fits_input(size):
            return
        del _waiting_inputs[task]
        if buffered:
            _waiting_bytes -= size
            _waiting_buffers -= 1
        try:
            ready.get_loop().call_soon_threadsafe(ready.set_result, None)
        except RuntimeError:  # 等待者所属的事件循环已经关闭。
            continue
        _active_inputs[task] = size


@contextlib.asynccontextmanager
async def voice_input(size, *, buffered):
    """先预留输入容量再读文件或下载。调用者已持有的 bytes 仅允许有界排队。"""
    global _waiting_bytes, _waiting_buffers
    task = asyncio.current_task()
    ready = None
    with _admission_lock:
        nested = task in _active_inputs  # 已准入的长语音分段在原任务内逐段转换。
        admitted = True
        if not nested:
            if not _waiting_inputs and _fits_input(size):
                _active_inputs[task] = size
            elif buffered and (_waiting_bytes + size > _WAITING_BYTE_BUDGET or _waiting_buffers >= 8):
                admitted = False
            else:
                ready = asyncio.get_running_loop().create_future()
                _waiting_inputs[task] = (size, buffered, ready)
                if buffered:
                    _waiting_bytes += size
                    _waiting_buffers += 1
    if nested:
        yield True
        return
    try:
        if ready is not None:
            await asyncio.shield(ready)
        yield admitted
    finally:
        if admitted:
            with _admission_lock:
                if _waiting_inputs.pop(task, None) is not None and buffered:
                    _waiting_bytes -= size
                    _waiting_buffers -= 1
                _active_inputs.pop(task, None)
                _wake_voice_inputs()


def is_silk(data: bytes) -> bool:
    """判断字节流是否已经是 SILK v3。"""
    return isinstance(data, bytes) and data.startswith(_SILK_HEADERS)


def is_audio_candidate(data: bytes) -> bool:
    """拒绝明显的网页/API 错误响应，其余格式交给 FFmpeg 判断。"""
    if not isinstance(data, bytes) or len(data) < 4:
        return False
    head = data[:64].lstrip().lower()
    return not head.startswith((b'<', b'{', b'['))


def _runtime_id() -> str | None:
    machine = platform.machine().lower()
    if machine not in {'amd64', 'x86_64'}:
        return None
    if os.name == 'nt':
        return 'win-x64'
    if platform.system() == 'Linux':
        return 'linux-x64'
    return None


def _ensure_linux_executables(converter: Path) -> None:
    if os.name == 'nt':
        return
    for executable in (converter, converter.with_name('ffmpeg')):
        if executable.is_file() and not os.access(executable, os.X_OK):
            with contextlib.suppress(OSError):
                executable.chmod(executable.stat().st_mode | 0o111)


@lru_cache(maxsize=1)
def _find_converter() -> str | None:
    configured = os.getenv('ELAINA_SILK_CONVERTER', '').strip()
    if configured:
        path = Path(configured).expanduser().resolve()
        if path.is_file():
            _ensure_linux_executables(path)
            return str(path)
        return None

    runtime_id = _runtime_id()
    if runtime_id:
        name = 'audio-to-silk.exe' if runtime_id == 'win-x64' else 'audio-to-silk'
        bundled = _RUNTIME_ROOT / runtime_id / name
        if bundled.is_file():
            _ensure_linux_executables(bundled)
            return str(bundled)

    return shutil.which('audio-to-silk')


def audio_to_silk(data: bytes, rate: int = DEFAULT_RATE) -> bytes:
    """调用独立转换器，将 FFmpeg 支持的音频字节转为 Tencent SILK。"""
    if is_silk(data):
        return data
    if rate not in SUPPORTED_RATES:
        raise ValueError(f'采样率 {rate} 不受支持, 可选: {SUPPORTED_RATES}')
    if not is_audio_candidate(data):
        raise ValueError('输入不是转换器支持的音频数据')

    with tempfile.TemporaryDirectory(prefix='elaina-silk-') as directory:
        source = Path(directory) / 'input.audio'
        output = Path(directory) / 'output.silk'
        source.write_bytes(data)
        _encode_file(source, output, rate)
        return output.read_bytes()


def local_silk_file(source, output):
    """本地音频直接交给转换器，已有 SILK 文件可原路径上传。"""
    source = Path(source)
    if not source.is_file():
        raise ValueError('无法读取本地语音文件')
    with source.open('rb') as stream:
        header = stream.read(64)
    if is_silk(header):
        return source
    if not is_audio_candidate(header):
        raise ValueError('语音数据无效')
    _encode_file(source, output, DEFAULT_RATE)
    return output


def _encode_file(source, output, rate):
    converter = _find_converter()
    if not converter:
        raise RuntimeError('未找到当前平台的 audio-to-silk 转换器')

    command = [
        converter, str(source), '--output', str(output), '--rate', str(rate),
        '--bitrate', str(DEFAULT_BITRATE), '--complexity', str(DEFAULT_COMPLEXITY),
    ]
    try:
        process = subprocess.run(
            command, capture_output=True, check=False, timeout=_CONVERT_TIMEOUT,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('语音转换超时') from exc
    if process.returncode != 0:
        error = process.stderr.decode(errors='replace').strip()
        raise RuntimeError(error or f'转换器退出码: {process.returncode}')
    with output.open('rb') as stream:
        if not is_silk(stream.read(10)):
            raise RuntimeError('转换器未生成有效的 Tencent SILK 数据')


def _get_pool() -> ThreadPoolExecutor:
    global _pool
    with _admission_lock:
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=_MAX_CONCURRENT_CONVERSIONS, thread_name_prefix='silk-converter')
        return _pool


def shutdown_pool() -> None:
    """停止接收转换任务并取消尚未执行的排队任务。"""
    global _pool
    with _admission_lock:
        pool, _pool = _pool, None
    if pool:
        pool.shutdown(wait=False, cancel_futures=True)


async def convert_to_silk(data: bytes, rate: int = DEFAULT_RATE) -> bytes | None:
    """最多并行执行两个转换；失败返回 None, 不把原始音频伪装成转换结果。"""
    if is_silk(data):
        return data
    if not is_audio_candidate(data):
        return None

    try:
        async with voice_input(len(data), buffered=True) as admitted:
            if not admitted:
                return None
            worker = asyncio.get_running_loop().run_in_executor(_get_pool(), audio_to_silk, data, rate)
            return await finish_before_cancel(worker)
    except Exception:
        return None
