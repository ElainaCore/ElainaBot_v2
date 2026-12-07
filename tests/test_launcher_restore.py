"""两种启动器的框架恢复函数，在独立目录和回环 HTTP 镜像上运行。"""

import hashlib
import io
import os
import shutil
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

FILES = ('main.py', 'requirements.txt', 'pyproject.toml', 'config/settings.example.yaml',
         'core/application.py', 'core/base/config.py', 'web/setup.py', 'core/base/pip_helper.py')


def run_launcher(platform, root, env):
    source = Path.cwd()
    if platform == 'bash':
        binary = shutil.which('bash') or (r'C:\Program Files\Git\bin\bash.exe' if os.name == 'nt' else '')
        if not binary or not Path(binary).is_file():
            pytest.skip('requires bash')
        code = (source / 'start.sh').read_text(encoding='utf8')
        functions = code[code.index('FRAMEWORK_REQUIRED=('):code.index('ensure_dependencies()')]
        program = '''set -euo pipefail
ROOT_DIR="$TEST_PROJECT"
VENV_PYTHON="$TEST_PYTHON"
FRAMEWORK_DOWNLOAD_URL=https://codeload.github.com/disabled-in-test
step() { echo "$*"; }
fail() { echo "$*"; exit 1; }
''' + functions + '''
eval "$(declare -f download_framework_archive | sed '1s/download_framework_archive/original_download/')"
download_framework_archive() {
    [[ "$1" == http://127.0.0.1:* ]] || return 1
    original_download "$@"
}
ensure_framework
'''
        program = program.replace('https://github.chenc.dev/', env.get('TEST_FALLBACK', 'https://blocked.invalid/'))
        script = root.parent / 'test.sh'
        script.write_text(program, encoding='utf8', newline='\n')
        command = [binary, script.as_posix()]
    else:
        binary = shutil.which('powershell') or shutil.which('pwsh')
        if not binary:
            pytest.skip('requires PowerShell')
        code = (source / 'start.bat').read_text(encoding='utf8')
        functions = code[code.index('$FrameworkRequired = @('):code.index('function Ensure-Dependencies')]
        program = '''$ErrorActionPreference = 'Stop'
$OutputEncoding = New-Object Text.UTF8Encoding($false)
$RootDir = $env:TEST_PROJECT
$VenvPython = $env:TEST_PYTHON
$UseRichConsoleOutput = $false
$FrameworkArchiveUrl = 'https://codeload.github.com/disabled-in-test'
function Write-Step($message) { Write-Host $message }
''' + functions + '''
$downloader = (Get-Command Invoke-FrameworkArchiveDownload).ScriptBlock
function Invoke-FrameworkArchiveDownload($Url, $DestinationPath) {
    if (-not $Url.StartsWith('http://127.0.0.1:')) { throw 'public network disabled in test' }
    & $downloader -Url $Url -DestinationPath $DestinationPath
}
Ensure-Framework
'''
        program = program.replace('https://github.chenc.dev/', env.get('TEST_FALLBACK', 'https://blocked.invalid/'))
        script = root.parent / 'test.ps1'
        script.write_text(program, encoding='utf-8-sig')
        command = [binary, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)]
    return subprocess.run(command, env={**env, 'TEST_PROJECT': root.as_posix(), 'TEST_PYTHON': Path(sys.executable).as_posix()},
                          cwd=root, capture_output=True, timeout=30)


@pytest.mark.parametrize('platform', ['bash', 'powershell'])
@pytest.mark.parametrize('mode', ['matched', 'prefix', 'fallback', 'mismatch', 'unpinned', 'git'])
def test_framework_restore(tmp_path, platform, mode):
    root = tmp_path / 'install'
    for name in FILES:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'working copy')
    if mode == 'git':
        subprocess.run(['git', 'init', '-q'], cwd=root, check=True)
        subprocess.run(['git', 'add', '.'], cwd=root, check=True)
        subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                        '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture'], cwd=root, check=True)
    missing = root / FILES[-1]
    missing.unlink()
    (root / 'main.py').write_bytes(b'local modification')

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w') as bundle:
        for name in FILES:
            bundle.writestr('framework/' + name, b'archive content')
    payload = archive.getvalue()
    requests = []

    class Mirror(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            requests.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'incomplete' if self.path == '/bad.zip' else payload)

    with ThreadingHTTPServer(('127.0.0.1', 0), Mirror) as mirror:
        worker = threading.Thread(target=mirror.serve_forever, daemon=True)
        worker.start()
        endpoint = f'http://127.0.0.1:{mirror.server_port}'
        mirror_path = {'prefix': '/prefix', 'fallback': '/bad.zip'}.get(mode, '/framework.zip')
        env = {**os.environ, 'ELAINABOT_FRAMEWORK_MIRROR': endpoint + mirror_path}
        matched = mode in ('matched', 'prefix', 'fallback')
        env['ELAINABOT_FRAMEWORK_SHA256'] = hashlib.sha256(payload).hexdigest() if matched else '0' * 64 if mode == 'mismatch' else ''
        if mode == 'fallback':
            env['TEST_FALLBACK'] = endpoint + '/fallback/'
        try:
            result = run_launcher(platform, root, env)
        finally:
            mirror.shutdown()
            worker.join()
    assert (result.returncode == 0) == (matched or mode == 'git'), (result.stdout, result.stderr)
    assert (root / 'main.py').read_bytes() == b'local modification'
    assert bool(requests) == (matched or mode == 'mismatch')
    if mode == 'prefix':
        assert requests[0].startswith('/prefix/https://github.com/')
    if mode == 'fallback':
        assert requests[0] == '/bad.zip' and requests[-1].startswith('/fallback/https://github.com/')
    if matched or mode == 'git':
        assert missing.read_bytes() == (b'archive content' if matched else b'working copy')
    else:
        assert not missing.exists()
