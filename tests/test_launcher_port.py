"""启动器将端口冲突交给框架处理，面板只跟随本次启动的实例。"""

import re
import sys
import time
import urllib.request
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import psutil


def test_launchers_always_enter_main_after_port_config():
    sh = Path('start.sh').read_text(encoding='utf8').split('get_configured_web_port)"; then', 1)[1].split('\nfi\n', 1)[1]
    bat = Path('start.bat').read_text(encoding='utf8').split('$panelPort = Get-ConfiguredWebPort', 1)[1]
    for tail, launch in (
        (sh, 'exec "$VENV_PYTHON" "$ROOT_DIR/main.py"'),
        (bat, "& $VenvPython (Join-Path $RootDir 'main.py')"),
    ):
        before, command, _ = tail.partition(launch)
        assert command
        assert not re.search(r'(?im)^\s*(if|exit|return|throw|fail)\b', before)


def test_windows_panel_waits_for_own_listener_and_http(monkeypatch):
    panel = Path('start.bat').read_text(encoding='utf8').split('function Start-WebPanelWindow', 1)[1]
    wait, browser, webview = re.findall(r"@'\n(.*?)\n'@", panel, flags=re.S)
    assert '$waitForPanel + [Environment]::NewLine + $windowSource' in panel
    assert '"$PID"' in panel
    for source in (browser, webview):
        compile(wait + '\n' + source, 'start.bat', 'exec')

    url = 'http://localhost:5200/web/'
    monkeypatch.setattr(sys, 'argv', ['-c', url, '41'])
    process = Mock()
    process.return_value.children.return_value = [SimpleNamespace(pid=42)]
    monkeypatch.setattr(psutil, 'Process', process)

    def listener(pid, port=5200, status=psutil.CONN_LISTEN):
        return [SimpleNamespace(pid=pid, status=status, laddr=SimpleNamespace(port=port))]

    snapshots = [listener(99), listener(42, 5201), listener(42, status=psutil.CONN_ESTABLISHED), listener(42), listener(42)]
    connections = Mock(side_effect=snapshots)
    monkeypatch.setattr(psutil, 'net_connections', connections)
    monkeypatch.setattr(time, 'sleep', Mock())
    opener = Mock()
    opener.open.side_effect = [OSError('starting'), nullcontext()]
    monkeypatch.setattr(urllib.request, 'build_opener', Mock(return_value=opener))
    exec(wait, {})
    process.assert_called_once_with(41)
    assert connections.call_count == len(snapshots)
    assert opener.open.call_args_list == [call(url, timeout=2)] * 2
