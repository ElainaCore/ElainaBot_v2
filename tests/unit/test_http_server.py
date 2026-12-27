import asyncio
import errno
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import psutil
import pytest
from aiohttp import ClientSession, web

from core.server import http_server


def test_is_address_in_use_supports_posix_and_windows():
    assert http_server._is_address_in_use(OSError(errno.EADDRINUSE, 'in use'))

    windows_error = OSError('in use')
    windows_error.winerror = 10048
    assert http_server._is_address_in_use(windows_error)

    assert not http_server._is_address_in_use(OSError(errno.EACCES, 'denied'))


def test_cleanup_only_kills_verified_tcp_listeners_once(monkeypatch):
    def conn(pid, port=5200, status=psutil.CONN_LISTEN):
        return SimpleNamespace(pid=pid, status=status, laddr=SimpleNamespace(port=port))

    snapshot = [
        conn(101), conn(101), conn(202), conn(303, status='ESTABLISHED'), conn(404, port=5300),
        conn(505), conn(606), conn(707), conn(808), conn(None), conn(0),
    ]
    processes = {pid: Mock(pid=pid) for pid in (101, 505, 606, 707, 808)}
    for pid, process in processes.items():
        process.net_connections.return_value = [conn(pid)]
    processes[606].net_connections.return_value = [conn(606, port=5301)]
    processes[707].kill.side_effect = psutil.AccessDenied(707)
    processes[808].net_connections.side_effect = psutil.NoSuchProcess(808)
    monkeypatch.setattr(http_server.os, 'getpid', lambda: 202)
    monkeypatch.setattr(psutil, 'net_connections', Mock(return_value=snapshot))
    monkeypatch.setattr(psutil, 'Process', processes.__getitem__)
    monkeypatch.setattr(psutil, 'wait_procs', Mock(side_effect=lambda processes, timeout: (processes, [])))

    assert http_server._kill_port_listeners(5200) == [101, 505]
    psutil.net_connections.assert_called_once_with(kind='tcp')
    for pid in (101, 505, 707):
        processes[pid].kill.assert_called_once_with()
    for pid in (606, 808):
        processes[pid].kill.assert_not_called()


@pytest.mark.parametrize('relaunch', [False, True])
async def test_busy_port_reclaimed_immediately_for_all_starts(monkeypatch, relaunch):
    if relaunch:
        monkeypatch.setenv('ELAINABOT_RESTART_RECOVERY', '1')
    else:
        monkeypatch.delenv('ELAINABOT_RESTART_RECOVERY', raising=False)
    calls = []
    runner = SimpleNamespace(sites=set())

    class FakeSite:
        def __init__(self, runner, host, port):
            self.runner = runner
            self.name = host

        async def start(self):
            self.runner.sites.add(self)
            calls.append(self.name)
            if self.name == 'unavailable':
                raise OSError(errno.EADDRNOTAVAIL, 'address unavailable')
            if self.name.startswith('busy') and 5200 not in calls:
                raise OSError(errno.EADDRINUSE, 'address already in use')

        async def stop(self):
            self.runner.sites.remove(self)

    monkeypatch.setattr(http_server, 'TCPSite', FakeSite)
    monkeypatch.setattr(http_server, '_kill_port_listeners', calls.append)
    monkeypatch.setattr(asyncio, 'sleep', AsyncMock(side_effect=AssertionError('no retry delay')))
    await http_server.HttpServer._bind(runner, ['busy1', 'ready', 'busy2', 'busy1', 'unavailable'], 5200)
    assert calls == ['busy1', 'ready', 'busy2', 'unavailable', 5200, 'busy1', 'busy2']
    assert {site.name for site in runner.sites} == {'busy1', 'ready', 'busy2'}


@pytest.mark.parametrize(('code', 'expected'), [(errno.EACCES, 0), (errno.EADDRINUSE, 1)])
async def test_bind_failure_never_enters_a_kill_loop(monkeypatch, code, expected):
    monkeypatch.setattr(http_server.cfg, 'get', lambda section, key, default: default)
    cleanup = Mock(side_effect=psutil.AccessDenied())
    start = AsyncMock(side_effect=OSError(code, 'failed to bind'))
    monkeypatch.setattr(http_server, '_kill_port_listeners', cleanup)
    monkeypatch.setattr(http_server.TCPSite, 'start', start)
    server = http_server.HttpServer(None, '')
    server._app = web.Application()
    with pytest.raises(RuntimeError, match='无法绑定'):
        await server.start()
    assert cleanup.call_count == expected and start.await_count == 1 + expected
    assert server._runner is None


async def test_server_cannot_kill_itself(monkeypatch):
    async def accept(reader, writer):
        writer.write(b'original listener')
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    monkeypatch.setattr(psutil.Process, 'kill', Mock(side_effect=AssertionError('must not kill self')))
    async with await asyncio.start_server(accept, '127.0.0.1', 0) as listener:
        port = listener.sockets[0].getsockname()[1]
        monkeypatch.setattr(http_server.cfg, 'get', lambda section, key, default: {'server.host': '127.0.0.1', 'server.port': port}[key])
        server = http_server.HttpServer(None, '')
        server._app = web.Application()
        with pytest.raises(RuntimeError, match='无法绑定'):
            await server.start()
        assert server._runner is None
        reader, writer = await asyncio.open_connection('127.0.0.1', port)
        try:
            assert await reader.read() == b'original listener'
        finally:
            writer.close()
            await writer.wait_closed()


async def test_real_listener_can_be_replaced_without_waiting(monkeypatch):
    child = """
import os, socket, sys
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    sock.listen()
    print(os.getpid(), sock.getsockname()[1], flush=True)
    sys.stdin.read(1)
"""
    with subprocess.Popen([sys.executable, '-B', '-c', child], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        server = http_server.HttpServer(None, '')
        server._app = web.Application()
        try:
            ready = await asyncio.wait_for(asyncio.to_thread(proc.stdout.readline), 5)
            pid, port = map(int, ready.split())
            assert pid == proc.pid or pid in {p.pid for p in psutil.Process(proc.pid).children(recursive=True)}
            kill = psutil.Process.kill

            def kill_our_child_only(process):
                assert process.pid == pid
                kill(process)

            monkeypatch.setattr(psutil.Process, 'kill', kill_our_child_only)
            monkeypatch.setattr(http_server.cfg, 'get', lambda section, key, default: {'server.host': '127.0.0.1', 'server.port': port}[key])
            await server.start()
            async with ClientSession() as client, client.get(f'http://127.0.0.1:{port}/') as response:
                assert response.status == 404
            await asyncio.to_thread(proc.wait, 3)
        finally:
            proc.stdin.close()
            await server.stop()
