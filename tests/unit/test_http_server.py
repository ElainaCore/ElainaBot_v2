import asyncio
import errno
from unittest.mock import Mock

import pytest

from core.server import http_server


def test_is_address_in_use_supports_posix_and_windows():
    assert http_server._is_address_in_use(OSError(errno.EADDRINUSE, 'in use'))

    windows_error = OSError('in use')
    windows_error.winerror = 10048
    assert http_server._is_address_in_use(windows_error)

    assert not http_server._is_address_in_use(OSError(errno.EACCES, 'denied'))


@pytest.mark.parametrize('legacy_restart', [True, False])
def test_busy_port_waits_for_release_without_touching_processes(monkeypatch, legacy_restart):
    if legacy_restart:
        monkeypatch.setenv('ELAINABOT_RESTART_RECOVERY', '1')
    inspect_processes = Mock(side_effect=AssertionError('不能枚举或终止端口占用进程'))
    monkeypatch.setattr(http_server.psutil, 'process_iter', inspect_processes)
    attempts = []
    sleep_intervals = []

    class FakeRunner:
        def __init__(self, app, *, shutdown_timeout):
            self.app = app
            self.sites = set()
            assert shutdown_timeout == 5

        async def setup(self):
            pass

        async def cleanup(self):
            pass

    class FakeSite:
        def __init__(self, runner, host, port):
            self.runner = runner
            self.host = host
            self.name = f'http://{host}:{port}'
            self.port = port

        async def start(self):
            self.runner.sites.add(self)
            attempts.append((self.host, self.port))
            if len(attempts) < 3:
                raise OSError(errno.EADDRINUSE, 'address already in use')

        async def stop(self):
            self.runner.sites.remove(self)

    monkeypatch.setattr(http_server.cfg, 'get', lambda section, key, default: {'server.host': '0.0.0.0', 'server.port': 5200}[key])
    monkeypatch.setattr(http_server, 'AppRunner', FakeRunner)
    monkeypatch.setattr(http_server, 'TCPSite', FakeSite)

    async def fake_sleep(interval):
        sleep_intervals.append(interval)

    monkeypatch.setattr(http_server.asyncio, 'sleep', fake_sleep)

    server = http_server.HttpServer(None, '')
    server._app = object()
    asyncio.run(server.start(bind_timeout=1))

    assert attempts == [('0.0.0.0', 5200)] * 3
    inspect_processes.assert_not_called()
    assert len(server._runner.sites) == 1
    assert sleep_intervals == [0.1, 0.2]


async def test_port_timeout_leaves_existing_listener_running(monkeypatch):
    from aiohttp import web

    async def accept(reader, writer):
        writer.write(b'original listener')
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_server(accept, '127.0.0.1', 0) as listener:
        port = listener.sockets[0].getsockname()[1]
        monkeypatch.setattr(http_server.cfg, 'get', lambda section, key, default: {'server.host': '127.0.0.1', 'server.port': port}[key])
        monkeypatch.setenv('ELAINABOT_RESTART_RECOVERY', '1')
        server = http_server.HttpServer(None, '')
        server._app = web.Application()
        with pytest.raises(RuntimeError, match='无法绑定'):
            await server.start(bind_timeout=0)
        assert server._runner is None
        reader, writer = await asyncio.open_connection('127.0.0.1', port)
        try:
            assert await reader.read() == b'original listener'
        finally:
            writer.close()
            await writer.wait_closed()
