"""框架更新 — FrameworkUpdater 更新流程类"""

import asyncio
import contextlib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sqlite3
import ssl
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

import aiohttp as _aiohttp
import yaml
from aiohttp.helpers import get_env_proxy_for_url
from yarl import URL

from core.application import get_app
from core.base.tasks import finish_in_thread as _finish_in_thread
from web.tools._updater.mirror import detect_environment, is_docker
from web.tools._updater.shared import (
    DEFAULT_SKIP,
    DEFAULT_WHITELIST,
    GITHUB_API_URL,
    GITHUB_FILE_MIRRORS,
    GITHUB_REPO,
    _build_mirror_url,
    _load_mirror_cache,
    log,
    report_download_error,
)
from web.tools._zipsafe import remove_path, safe_extractall

_SHA_RE = re.compile(r'[0-9a-f]{8,40}', re.IGNORECASE)
_SQLITE_EXTENSIONS = ('.db', '.db3', '.s3db', '.sl3', '.sqlite', '.sqlite3')
_BACKUP_RETENTION_COUNT = 3
_UPDATE_SLOT = threading.Lock()
UPDATE_BUSY = '已有框架更新正在进行'


def _normalize_version(version):
    """commit SHA 统一为 8 位短 SHA"""
    v = str(version or '').strip()
    return v[:8] if _SHA_RE.fullmatch(v) else v


async def _proxy_settings(url):
    # 只使用部署环境的代理设置，避免把 .netrc 的默认站点凭据发给下载镜像。
    try:
        proxy, auth = await asyncio.to_thread(get_env_proxy_for_url, URL(url))
    except LookupError:
        return {}
    return {'proxy': proxy, 'proxy_auth': auth}


class FrameworkUpdater:
    def __init__(self, base_dir: str):
        self.base_dir = Path(base_dir)
        # 默认 Docker 部署只持久化 data 等目录，版本必须和框架代码一起替换。
        self.version_file = self.base_dir / ('.elaina-version.json' if is_docker() else 'data/version.json')
        self.settings_file = self.base_dir / 'data' / 'update_settings.json'
        (self.base_dir / 'data').mkdir(exist_ok=True)

        self.skip_files = self._load_skip_files()
        self.whitelist = self._load_setting('update_whitelist', None) or list(DEFAULT_WHITELIST)
        self.current_version = self._load_version()
        self._commits_lock = asyncio.Lock()
        self._main_history: list[dict] = []
        self._history_time = 0.0
        self._api_retry_at = 0.0
        self.progress = {
            'stage': 'idle',
            'message': '',
            'progress': 0,
            'is_updating': False,
            'config_diff': None,
        }

    # ==================== 配置读写 ====================

    def _load_skip_files(self):
        try:
            cfg = self._load_setting('skip_files', None)
            if cfg:
                return cfg
        except Exception as e:
            log.debug(f'读取 skip_files 配置失败: {e}')
        return list(DEFAULT_SKIP)

    def _load_version(self):
        try:
            with open(self.version_file, encoding='utf-8') as f:
                return json.load(f).get('version', 'unknown')
        except Exception:
            return 'unknown'

    def _save_version(self, version):
        version = _normalize_version(version)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.version_file.parent, delete=False) as f:
                temp_path = f.name
                json.dump(
                    {
                        'version': version,
                        'update_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                    },
                    f,
                    indent=2,
                    ensure_ascii=False,
                )
            os.replace(temp_path, self.version_file)
        finally:
            if temp_path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(temp_path)
        self.current_version = version

    def _load_setting(self, key, default):
        try:
            with open(self.settings_file, encoding='utf-8') as f:
                return json.load(f).get(key, default)
        except Exception:
            return default

    def _save_setting(self, key, value):
        try:
            data = {}
            if self.settings_file.exists():
                with open(self.settings_file, encoding='utf-8') as f:
                    data = json.load(f)
            data[key] = value
            with open(self.settings_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except (OSError, TypeError, ValueError):
            pass

    def get_version_info(self):
        try:
            with open(self.version_file, encoding='utf-8') as f:
                info = json.load(f)
            info['custom_mirror'] = self.custom_mirror
            return info
        except Exception:
            return {
                'version': self.current_version,
                'update_time': 'unknown',
                'custom_mirror': self.custom_mirror,
            }

    # ==================== 进度 ====================

    def _report(self, stage, message, progress=0, config_diff=None):
        self.progress = {
            'stage': stage,
            'message': message,
            'progress': progress,
            'is_updating': stage not in ('idle', 'completed', 'failed'),
            'config_diff': config_diff,
        }
        log.info(f'[更新] {stage}: {message} ({progress}%)')

    def get_progress(self):
        return self.progress.copy()

    # ==================== 镜像管理 ====================

    @property
    def custom_mirror(self):
        return self._load_setting('custom_mirror', '')

    def set_custom_mirror(self, mirror):
        self._save_setting('custom_mirror', mirror or '')

    def _download_mirrors(self):
        """自定义源、缓存前三名、默认前三个镜像依次重试，最后直连。"""
        mirrors = [self.custom_mirror]
        for item in _load_mirror_cache()[:3]:
            mirrors.append(item.get('mirror', '') if isinstance(item, dict) else item)
        mirrors.extend(GITHUB_FILE_MIRRORS[:3])
        # 统一尾斜杠后去重，直连只放在最后。
        return list(dict.fromkeys(m.rstrip('/') + '/' for m in mirrors if isinstance(m, str) and m)) + ['']

    # ==================== 检查更新 ====================

    async def _fetch_api(self, path=''):
        """版本和文件摘要的信任根始终是官方仓库。"""
        if self._api_retry_at > time.time():
            raise RuntimeError(f'GitHub API 限流，请在 {datetime.fromtimestamp(self._api_retry_at):%H:%M:%S} 后重试')
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.load_default_certs()
        url = GITHUB_API_URL + path
        proxy = await _proxy_settings(url)
        async with (
            _aiohttp.ClientSession(timeout=_aiohttp.ClientTimeout(total=20)) as session,
            session.get(url, ssl=tls, allow_redirects=False, **proxy) as resp,
        ):
            if resp.status != 200:
                await report_download_error(resp, url, '框架更新')
            if resp.status in (403, 429) and (resp.status == 429 or resp.headers.get('Retry-After') or resp.headers.get('X-RateLimit-Remaining') == '0'):
                reset = resp.headers.get('X-RateLimit-Reset', '')
                wait = resp.headers.get('Retry-After', '')
                reset_time = int(reset) if reset.isdigit() and resp.headers.get('X-RateLimit-Remaining') == '0' else 0
                wait_seconds = int(wait) if wait.isdigit() else (1 if reset_time else 60)
                self._api_retry_at = max(reset_time, time.time() + wait_seconds)
                raise RuntimeError(f'GitHub API 限流，请在 {datetime.fromtimestamp(self._api_retry_at):%H:%M:%S} 后重试')
            if resp.status != 200:
                raise RuntimeError(f'官方 GitHub API 校验失败 (HTTP {resp.status})')
            return await resp.json()

    async def _main_commits(self):
        # 更新页会同时读取版本和日志，两个请求共享同一份官方响应。
        async with self._commits_lock:
            if not self._main_history or time.monotonic() - self._history_time > 10:
                history = await self._fetch_api('/commits?sha=main&per_page=20')
                if not isinstance(history, list) or not history:
                    raise ValueError('无法获取官方 main 分支的提交')
                self._main_history = history
                self._history_time = time.monotonic()
            return self._main_history

    async def check_for_updates(self):
        try:
            commits = await self._main_commits()
            latest = commits[0].get('sha', '')[:8]
            current = self.current_version[:8] if len(self.current_version) >= 8 else self.current_version
            has_update = (current != latest and self.current_version != 'unknown') or self.current_version == 'unknown'

            return {
                'has_update': has_update,
                'latest_version': latest,
                'current_version': self.current_version,
                'changelog': commits[:10],
                'error': None,
            }
        except Exception as e:
            return {'has_update': False, 'error': str(e) or type(e).__name__}

    async def fetch_changelog(self):
        """获取更新日志 (commits)"""
        return await self._main_commits()

    # ==================== 下载 ====================

    async def _release_tree(self, version):
        version = str(version or 'latest').strip()
        if version not in ('latest', 'main') and not re.fullmatch(r'[0-9a-f]{7,40}', version, re.IGNORECASE):
            raise ValueError('版本必须为 Commit SHA、main 或 latest')
        ref = 'main' if version in ('latest', 'main') else version
        history = self._main_history if time.monotonic() - self._history_time <= 10 else []
        matches = [item for item in history if item['sha'].startswith(ref.lower())]
        pinned = matches[0] if len(matches) == 1 else None
        commit = pinned or await self._fetch_api(f'/commits/{ref}')
        sha = commit['sha']
        tree_sha = commit['commit']['tree']['sha']
        if not all(re.fullmatch(r'[0-9a-f]{40}', value) for value in (sha, tree_sha)):
            raise ValueError('官方仓库返回了无效的提交或文件树')
        if ref != 'main' and pinned is None:
            comparison = await self._fetch_api(f'/compare/{sha}...main?per_page=1')
            if not sha.startswith(ref.lower()) or comparison['merge_base_commit']['sha'] != sha:
                raise ValueError('所选提交不在官方 main 的历史中')
        tree = await self._fetch_api(f'/git/trees/{tree_sha}?recursive=1')
        if tree.get('sha') != tree_sha or tree.get('truncated') is not False:
            raise ValueError('未获得官方仓库完整文件清单')
        return sha, tree['tree']

    async def download_update(self, version):
        zip_file = None
        completed = False
        try:
            self._report('downloading', '正在选择最快镜像...', 5)
            sha, entries = await self._release_tree(version)
            original = f'https://github.com/{GITHUB_REPO}/archive/{sha}.zip'

            temp_dir = self.base_dir / 'data' / 'temp_update'
            temp_dir.mkdir(parents=True, exist_ok=True)
            fd, filename = tempfile.mkstemp(prefix='update_', suffix='.zip', dir=temp_dir)
            os.close(fd)
            zip_file = Path(filename)

            timeout = _aiohttp.ClientTimeout(total=180, connect=10, sock_read=30)
            headers = {'User-Agent': 'ElainaBot/1.0'}
            last_error = None
            async with _aiohttp.ClientSession() as session:
                for mirror in self._download_mirrors():
                    url = _build_mirror_url(original, mirror)
                    try:
                        self._report('downloading', f'下载中 (线路: {mirror or "直连"})...', 8)
                        proxy = await _proxy_settings(url)
                        async with session.get(url, headers=headers, timeout=timeout, allow_redirects=True, **proxy) as resp:
                            if resp.status != 200:
                                await report_download_error(resp, url, '框架更新')
                                raise RuntimeError(f'HTTP {resp.status}')
                            total = int(resp.headers.get('content-length', 0))
                            downloaded = 0
                            with open(zip_file, 'wb') as f:
                                async for chunk in resp.content.iter_chunked(32768):
                                    f.write(chunk)
                                    downloaded += len(chunk)
                                    if total > 0:
                                        percent = min(downloaded * 100 // total, 100)
                                        self._report('downloading', f'下载中... {percent}%', 10 + percent * 30 // 100)

                        await _finish_in_thread(self._validate_update_zip, zip_file, sha, entries)
                        completed = True
                        self._report('downloading', '下载完成', 40)
                        return str(zip_file)
                    except Exception as e:
                        last_error = e
                        log.warning(f'通过 {mirror or "直连"} 下载失败: {type(e).__name__}: {e}')
                        zip_file.unlink(missing_ok=True)

            raise RuntimeError(f'所有下载线路均失败: {last_error}')
        except Exception as e:
            self._report('failed', f'下载失败: {e}', 0)
            return None
        finally:
            if zip_file is not None and not completed:
                with contextlib.suppress(OSError):
                    zip_file.unlink(missing_ok=True)

    @staticmethod
    def _validate_update_zip(path, commit, tree):
        """将下载内容逐个匹配到官方提交中的 Git blob，再允许安装。"""
        prefix = f'{GITHUB_REPO.split("/")[-1]}-{commit}/'
        files = {item['path']: item for item in tree if item['type'] == 'blob'}
        directories = {item['path'] for item in tree if item['type'] == 'tree'} | {''}
        if not files or len(files) + len(directories) - 1 != len(tree):
            raise ValueError('官方提交包含不支持的文件类型')
        with zipfile.ZipFile(path) as archive:
            for member in archive.infolist():
                if not member.filename.startswith(prefix):
                    raise ValueError('更新包的提交目录不匹配')
                name = member.filename[len(prefix):]
                if member.is_dir() and name.rstrip('/') in directories:
                    continue
                item = files.pop(name, None)
                if item is None or item['mode'] not in ('100644', '100755'):
                    raise ValueError(f'更新包成员与提交不符: {name}')
                size = item['size']
                windows_text = name.lower().endswith(('.bat', '.cmd', '.ps1'))
                if member.file_size != size and not (windows_text and size < member.file_size <= 2 * size):
                    raise ValueError(f'更新文件大小不符: {name}')
                digest = hashlib.sha1(f'blob {size}\0'.encode())
                with archive.open(member) as file:
                    if member.file_size != size:
                        # git archive 可按 .gitattributes 将脚本展开为 CRLF。
                        raw = file.read()
                        canonical = raw.replace(b'\r\n', b'\n')
                        if len(canonical) != size or canonical.replace(b'\n', b'\r\n') != raw:
                            raise ValueError(f'更新文件换行格式不符: {name}')
                        digest.update(canonical)
                    else:
                        for chunk in iter(lambda: file.read(1024 * 1024), b''):
                            digest.update(chunk)
                if digest.hexdigest() != item['sha']:
                    raise ValueError(f'更新文件摘要不符: {name}')
        if files:
            raise ValueError(f'更新包缺少提交中的 {len(files)} 个文件')

    # ==================== 备份 ====================

    @staticmethod
    def _prune_old_backups(backup_dir):
        backups = []
        try:
            for path in backup_dir.glob('backup_*.zip'):
                try:
                    if path.is_file():
                        backups.append((path.stat().st_mtime_ns, path.name, path))
                except OSError as error:
                    log.warning(f'读取框架备份时间失败 {path}: {error}')
        except OSError as error:
            log.warning(f'读取框架备份目录失败 {backup_dir}: {error}')
            return

        backups.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for _, _, path in backups[_BACKUP_RETENTION_COUNT:]:
            try:
                path.unlink()
                log.info(f'已清理超出保留数量的框架备份: {path.name}')
            except OSError as error:
                log.warning(f'清理旧框架备份失败 {path}: {error}')

    @staticmethod
    def _has_sqlite_header(path):
        if path.stat().st_size == 0:
            return False
        # 仅识别主文件格式，避免 SQLite 对其他格式的同名 journal 尝试恢复。
        # 用 SQLite 自己打开，直接 open/close 活动库会释放本进程的 POSIX 文件锁。
        try:
            uri = path.resolve().as_uri() + '?mode=ro&immutable=1'
            with contextlib.closing(sqlite3.connect(uri, uri=True)) as reader:
                reader.execute('PRAGMA page_count').fetchone()
        except sqlite3.DatabaseError as error:
            if error.sqlite_errorcode == sqlite3.SQLITE_NOTADB:
                return False
            raise
        return True

    @staticmethod
    def _backup_sqlite(archive, source, arcname, snapshot):
        uri = source.resolve().as_uri() + '?mode=ro'
        with (
            contextlib.closing(sqlite3.connect(uri, uri=True)) as reader,
            contextlib.closing(sqlite3.connect(snapshot)) as writer,
        ):
            # 固定读快照，包含 WAL 中已提交的事务。独占锁按连接超时返回。
            reader.execute('BEGIN')
            reader.execute('SELECT count(*) FROM sqlite_master').fetchone()
            reader.backup(writer, pages=256)
        info = zipfile.ZipInfo.from_file(source, arcname)
        info.file_size = snapshot.stat().st_size
        info.compress_type = archive.compression
        with snapshot.open('rb') as payload, archive.open(info, 'w') as member:
            shutil.copyfileobj(payload, member)
        snapshot.unlink()

    def _backup_files(self, log_dir_name):
        log_prefix = os.path.join('data', log_dir_name)
        skip_prefixes = (
            'plugins', 'modules', os.path.join('data', 'backup'), os.path.join('data', 'temp_update'),
            os.path.join('data', 'media'), log_prefix,
        )
        skip_contains = ('.git', '__pycache__', 'node_modules')

        def walk_error(error):
            raise error

        for root, dirs, files in os.walk(self.base_dir, onerror=walk_error):
            rel = os.path.relpath(root, self.base_dir)
            if rel.startswith(skip_prefixes) or any(s in rel for s in skip_contains):
                dirs.clear()
                continue
            dirs[:] = [d for d in dirs if not os.path.relpath(os.path.join(root, d), self.base_dir).startswith(skip_prefixes)]
            paths = [Path(root, name) for name in files if not any(s in name for s in skip_contains)]
            databases = {
                path.name for path in paths
                if path.suffix.lower() in _SQLITE_EXTENSIONS and path.is_file() and self._has_sqlite_header(path)
            }
            for path in paths:
                stem, _, suffix = path.name.rpartition('-')
                if suffix in ('wal', 'shm', 'journal') and stem in databases:
                    continue
                if path.is_symlink() and not path.exists():
                    log.warning(f'备份跳过无效链接: {path}')
                    continue
                if not path.is_file() and path.exists():
                    continue
                yield path, path.name in databases

        # 日志目录仅备份各个机器人的这两个业务数据库。
        log_dir = self.base_dir / log_prefix
        if log_dir.is_dir():
            for appid_dir in log_dir.iterdir():
                if appid_dir.is_dir():
                    for db_name in ('data.db', 'dau.db'):
                        db_file = appid_dir / db_name
                        if db_file.is_file():
                            yield db_file, True

    def backup_current_version(self):
        try:
            backup_dir = self.base_dir / 'data' / 'backup'
            backup_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
            backup_file = backup_dir / f'backup_{self.current_version}_{ts}.zip'

            # 读取日志目录名 (默认 'log')
            try:
                with open(self.base_dir / 'config' / 'settings.yaml', encoding='utf-8') as f:
                    _s = yaml.safe_load(f) or {}
                log_dir_name = (_s.get('logging') or {}).get('dir', 'log')
            except FileNotFoundError:
                log_dir_name = 'log'
            with tempfile.TemporaryDirectory(dir=backup_dir) as staging:
                temp_archive = Path(staging, 'backup.tmp')
                snapshot = Path(staging, 'snapshot.db')
                with zipfile.ZipFile(temp_archive, 'w', zipfile.ZIP_DEFLATED) as zf:
                    for path, is_sqlite in self._backup_files(log_dir_name):
                        arcname = os.path.relpath(path, self.base_dir)
                        if is_sqlite:
                            self._backup_sqlite(zf, path, arcname, snapshot)
                        else:
                            zf.write(path, arcname)
                os.replace(temp_archive, backup_file)
            self._prune_old_backups(backup_dir)
            return str(backup_file)
        except Exception as e:
            log.error(f'备份失败: {e}')
            return None

    # ==================== 覆盖文件 ==

    def _should_skip(self, path):
        path = path.replace('\\', '/')
        # 白名单优先: plugins/system/ 等路径不跳过
        for w in self.whitelist:
            w = w.replace('\\', '/')
            if path == w.rstrip('/') or path.startswith(w.rstrip('/') + '/'):
                return False
        for p in self.skip_files:
            p = p.replace('\\', '/')
            if path == p.rstrip('/') or path.startswith(p.rstrip('/') + '/') or fnmatch.fnmatch(path, p):
                return True
        return False

    def _install_files(self, source, version, result):
        # 暂存文件和旧副本与目标同卷，包括被单独挂载的插件目录。
        work_dirs: dict[Path, Path] = {}
        keep_dirs: set[Path] = set()
        created_dirs: set[Path] = set()
        staged: list[tuple[Path, Path, Path | None]] = []
        installed: list[tuple[Path, Path | None]] = []
        try:
            for root, _, names in os.walk(source):
                for name in names:
                    src = Path(root) / name
                    rel = src.relative_to(source)
                    if self._should_skip(str(rel)):
                        result['skipped'] += 1
                        continue
                    dst = self.base_dir / rel
                    if dst.parent not in work_dirs:
                        parent = dst.parent
                        while not parent.exists():
                            created_dirs.add(parent)
                            parent = parent.parent
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        work = Path(tempfile.mkdtemp(prefix='.elaina-update-', dir=dst.parent))
                        work_dirs[dst.parent] = work
                        (work / 'new').mkdir()
                        (work / 'old').mkdir()
                    work = work_dirs[dst.parent]
                    new = work / 'new' / name
                    shutil.copy2(src, new)
                    previous = None
                    if os.path.lexists(dst):
                        previous = work / 'old' / name
                        shutil.copy2(dst, previous, follow_symlinks=False)
                        if dst.is_file():
                            new.chmod(new.stat().st_mode | (dst.stat().st_mode & 0o111))
                    staged.append((new, dst, previous))

            for new, dst, previous in staged:
                os.replace(new, dst)
                installed.append((dst, previous))
            # 版本记录也在事务内，写入失败时仍有全部旧文件可供恢复。
            self._save_version(version)
            result['updated'] = len(installed)
        except BaseException as exc:
            failures = []
            for dst, previous in reversed(installed):
                try:
                    if previous is None:
                        dst.unlink(missing_ok=True)
                    else:
                        os.replace(previous, dst)
                except OSError as restore_error:
                    if previous is not None:
                        keep_dirs.add(work_dirs[dst.parent])
                    recovery = f'旧文件保存在 {previous}' if previous is not None else '需移除本次新增文件'
                    failures.append(f'{dst}: {restore_error}（{recovery}）')
            if failures:
                result['updated'] = len(failures)
                raise RuntimeError(f'{exc}；回滚未完成：' + '；'.join(failures)) from exc
            raise
        finally:
            for work in work_dirs.values():
                if work not in keep_dirs:
                    try:
                        remove_path(str(work))
                    except OSError as cleanup_error:
                        log.warning(f'更新暂存目录未能清理 {work}: {cleanup_error}')
            # 仅移除本次创建且仍为空的目录。
            for directory in sorted(created_dirs, key=lambda p: len(p.parts), reverse=True):
                with contextlib.suppress(OSError):
                    directory.rmdir()

    def apply_update(self, zip_file, version, skip_backup=False):
        reservation = self.reserve_update()
        if reservation is None:
            return {'success': False, 'message': UPDATE_BUSY}
        with reservation:
            return self._apply_update(zip_file, version, skip_backup)

    def _apply_update(self, zip_file, version, skip_backup):
        result = {
            'success': False,
            'message': '',
            'updated': 0,
            'skipped': 0,
            'config_diff': None,
        }
        try:
            if skip_backup:
                self._report('backing_up', '跳过备份...', 45)
            else:
                self._report('backing_up', '正在备份...', 45)
                if not self.backup_current_version():
                    raise OSError('备份失败')

            self._report('updating', '正在解压...', 55)
            temp_root = self.base_dir / 'data' / 'temp_update'
            temp_root.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=temp_root, ignore_cleanup_errors=True) as temp:
                with zipfile.ZipFile(zip_file) as zf:
                    safe_extractall(zf, temp)
                items = list(Path(temp).iterdir())
                source = items[0] if len(items) == 1 and items[0].is_dir() else Path(temp)
                self._report('updating', '正在更新文件...', 60)
                self._install_files(source, version, result)
            with contextlib.suppress(OSError):
                os.remove(zip_file)
            result['success'] = True
            result['message'] = f'更新成功！更新 {result["updated"]} 个文件，跳过 {result["skipped"]} 个'
            self._report('completed', result['message'], 100, result['config_diff'])
        except Exception as e:
            result['message'] = f'更新失败: {e}'
            self._report('failed', result['message'], 0)
        return result

    # ==================== 更新流程 ====================

    @staticmethod
    def is_update_reserved():
        return _UPDATE_SLOT.locked()

    @staticmethod
    def reserve_update():
        if not _UPDATE_SLOT.acquire(blocking=False):
            return None
        reservation = contextlib.ExitStack()
        reservation.callback(_UPDATE_SLOT.release)
        return reservation

    def start_update(self, version=None, *, force=False, skip_backup=False, auto_restart=False, mirror=None):
        reservation = self.reserve_update()
        if reservation is None:
            return None

        async def run():
            try:
                if mirror:
                    self.set_custom_mirror(mirror)
                selected = version
                if selected in (None, 'main', 'latest') or force:
                    check = await self.check_for_updates()
                    if check.get('error'):
                        raise RuntimeError(check['error'])
                    if selected is None and not force and not check['has_update']:
                        self._report('completed', '已是最新版本', 100)
                        return {'success': False, 'message': '已是最新版本'}
                    selected = check['latest_version']
                return await self._update_selected(selected, skip_backup, auto_restart)
            except Exception as exc:
                self._report('failed', f'更新失败: {exc}', 0)
                return {'success': False, 'message': str(exc)}

        try:
            self._report('preparing', '准备更新...', 0)
            task = asyncio.create_task(run())
        except BaseException:
            reservation.close()
            raise
        self._online_task = task
        def finished(completed):
            try:
                if completed.cancelled() and self.progress['is_updating']:
                    self._report('failed', '更新已取消', 0)
            finally:
                reservation.close()

        task.add_done_callback(finished)
        return task

    async def _wait_for_update(self, version=None, **options):
        task = self.start_update(version, **options)
        if task is None:
            return {'success': False, 'message': UPDATE_BUSY}
        return await asyncio.shield(task)

    async def update_to_version(self, version, skip_backup=False, auto_restart=False):
        return await self._wait_for_update(version, skip_backup=skip_backup, auto_restart=auto_restart)

    async def _update_selected(self, version, skip_backup, auto_restart):
        # 更新前环境检查
        env = detect_environment()
        if not env['writable']:
            self._report('failed', '项目目录不可写, 无法更新', 0)
            return {'success': False, 'message': '项目目录不可写, 无法更新'}

        self._report('preparing', f'准备更新到 {version}...', 0)
        zip_file = await self.download_update(version)
        if not zip_file:
            return {'success': False, 'message': self.progress['message'] or '下载失败'}
        # apply_update 为同步阻塞操作 (备份/解压/复制), 放线程执行避免阻塞事件循环导致进度接口无响应
        try:
            result = await _finish_in_thread(self._apply_update, zip_file, version, skip_backup)
        finally:
            if Path(zip_file).parent == self.base_dir / 'data' / 'temp_update':
                with contextlib.suppress(OSError):
                    Path(zip_file).unlink(missing_ok=True)
        if result['success']:
            result['environment'] = env
            if auto_restart:
                self._trigger_restart()
        return result

    async def update_to_latest(self, skip_backup=False, auto_restart=False):
        return await self._wait_for_update(skip_backup=skip_backup, auto_restart=auto_restart)

    async def force_update(self, skip_backup=False, auto_restart=False):
        return await self._wait_for_update(force=True, skip_backup=skip_backup, auto_restart=auto_restart)

    @staticmethod
    def _trigger_restart():
        """更新后重启: Windows 用外部脚本, Linux/Docker 走内部重启 + os.execv"""
        try:
            app = get_app()
            if app:
                log.info('更新完成, 触发重启...')
                app._restart_requested = True
                if app._stop_event:
                    app._stop_event.set()
                return
        except ImportError:
            pass
        log.warning('无法自动重启, 请手动重启')

    def update_from_upload(self, zip_file_path, version_name=None, skip_backup=False, auto_restart=False):
        """从上传的压缩包更新"""
        reservation = self.reserve_update()
        if reservation is None:
            return {'success': False, 'message': UPDATE_BUSY}
        with reservation:
            return self._apply_reserved_upload(zip_file_path, version_name, skip_backup, auto_restart)

    def _apply_reserved_upload(self, zip_file_path, version_name, skip_backup, auto_restart):
        try:
            self._report('preparing', '准备从上传的压缩包更新...', 0)
            if not os.path.exists(zip_file_path):
                self._report('failed', '上传的文件不存在', 0)
                return {'success': False, 'message': '上传的文件不存在'}
            if not zipfile.is_zipfile(zip_file_path):
                self._report('failed', '无效的压缩包格式', 0)
                return {'success': False, 'message': '无效的压缩包格式'}

            version = version_name or f'upload_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
            self._report('updating', '正在应用更新...', 40)
            result = self._apply_update(zip_file_path, version, skip_backup=skip_backup)
            if result['success'] and auto_restart:
                self._trigger_restart()
            return result
        except Exception as e:
            self._report('failed', f'更新失败: {e}', 0)
            return {'success': False, 'message': str(e)}
