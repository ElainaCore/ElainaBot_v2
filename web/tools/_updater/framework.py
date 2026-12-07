"""框架更新 — FrameworkUpdater 更新流程类"""

import asyncio
import contextlib
import fnmatch
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import zipfile
from datetime import datetime
from pathlib import Path

import aiohttp as _aiohttp
import yaml

from core.application import get_app
from web.tools._updater.mirror import detect_environment
from web.tools._updater.shared import (
    DEFAULT_SKIP,
    DEFAULT_WHITELIST,
    GITHUB_API_MIRRORS,
    GITHUB_DOWNLOAD_URL,
    GITHUB_FILE_MIRRORS,
    GITHUB_REPO,
    _build_mirror_url,
    _load_mirror_cache,
    log,
)
from web.tools._zipsafe import remove_path, safe_extractall

_SHA_RE = re.compile(r'[0-9a-f]{8,40}', re.IGNORECASE)
_SQLITE_EXTENSIONS = ('.db', '.db3', '.s3db', '.sl3', '.sqlite', '.sqlite3')
_INSTALL_LOCK = threading.Lock()  # 面板、定时任务和插件命令可使用不同的更新器实例


def _normalize_version(version):
    """commit SHA 统一为 8 位短 SHA"""
    v = str(version or '').strip()
    return v[:8] if _SHA_RE.fullmatch(v) else v


class FrameworkUpdater:
    def __init__(self, base_dir: str):
        self.base_dir = Path(base_dir)
        self.version_file = self.base_dir / 'data' / 'version.json'
        self.settings_file = self.base_dir / 'data' / 'update_settings.json'
        (self.base_dir / 'data').mkdir(exist_ok=True)

        self.skip_files = self._load_skip_files()
        self.whitelist = self._load_setting('update_whitelist', None) or list(DEFAULT_WHITELIST)
        self.current_version = self._load_version()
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
        """通过多个 API 代理访问 GitHub API"""
        headers = {
            'User-Agent': 'Mozilla/5.0 ElainaBot/1.0',
            'Accept': 'application/vnd.github+json',
        }
        timeout = _aiohttp.ClientTimeout(total=15)
        urls = [base + path for base in GITHUB_API_MIRRORS]
        async with _aiohttp.ClientSession() as session:
            for u in urls:
                try:
                    log.debug(f'API 请求: {u}')
                    async with session.get(
                        u,
                        headers=headers,
                        timeout=timeout,
                        allow_redirects=True,
                    ) as resp:
                        if resp.status == 200:
                            ct = resp.headers.get('content-type', '')
                            body = await resp.read()
                            if b'[' in body[:2] or b'{' in body[:2]:
                                return json.loads(body)
                            log.debug(f'API 返回非 JSON: {ct}, url={u}')
                        else:
                            log.debug(f'API 状态码 {resp.status}: {u}')
                except Exception as e:
                    log.debug(f'API 请求失败: {u} -> {e}')
                    continue
        return None

    async def check_for_updates(self):
        try:
            self._report('checking', '正在检查更新...', 0)
            commits = await self._fetch_api('/commits?per_page=10')
            if not commits or not isinstance(commits, list):
                self._report('idle', '', 0)
                return {'has_update': False, 'error': '无法获取更新信息'}

            latest = commits[0].get('sha', '')[:8]
            current = self.current_version[:8] if len(self.current_version) >= 8 else self.current_version
            has_update = (current != latest and self.current_version != 'unknown') or self.current_version == 'unknown'

            self._report('idle', '', 0)
            return {
                'has_update': has_update,
                'latest_version': latest,
                'current_version': self.current_version,
                'changelog': commits[:10],
                'error': None,
            }
        except Exception as e:
            self._report('idle', '', 0)
            return {'has_update': False, 'error': str(e)}

    async def fetch_changelog(self):
        """获取更新日志 (commits)"""
        return await self._fetch_api('/commits?per_page=20')

    # ==================== 下载 ====================

    async def download_update(self, version):
        zip_file = None
        completed = False
        try:
            self._report('downloading', '正在选择最快镜像...', 5)
            version = str(version or 'latest').strip()
            if version in ('latest', 'main'):
                original = GITHUB_DOWNLOAD_URL
            elif re.fullmatch(r'[0-9a-f]{7,40}', version, re.IGNORECASE):
                original = f'https://github.com/{GITHUB_REPO}/archive/{version}.zip'
            else:
                raise ValueError('版本必须为 Commit SHA、main 或 latest')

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
                        async with session.get(url, headers=headers, timeout=timeout, allow_redirects=True) as resp:
                            if resp.status != 200:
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

                        # 镜像可能返回 HTTP 200 的 HTML 错误页或损坏的归档。
                        await asyncio.to_thread(self._validate_update_zip, zip_file)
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
    def _validate_update_zip(path):
        """下载成功前验证 ZIP 目录和文件 CRC，不依赖文件大小猜测。"""
        with zipfile.ZipFile(path) as archive:
            if not archive.namelist():
                raise ValueError('更新包为空')
            bad_file = archive.testzip()
            if bad_file:
                raise ValueError(f'更新包校验失败: {bad_file}')

    # ==================== 备份 ====================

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
        result = {
            'success': False,
            'message': '',
            'updated': 0,
            'skipped': 0,
            'config_diff': None,
        }
        with _INSTALL_LOCK:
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

    async def update_to_version(self, version, skip_backup=False, auto_restart=False):
        # 更新前环境检查
        env = detect_environment()
        if not env['writable']:
            self._report('failed', '项目目录不可写, 无法更新', 0)
            return {'success': False, 'message': '项目目录不可写, 无法更新'}

        self._report('preparing', f'准备更新到 {version}...', 0)
        zip_file = await self.download_update(version)
        if not zip_file:
            return {'success': False, 'message': '下载失败'}
        # apply_update 为同步阻塞操作 (备份/解压/复制), 放线程执行避免阻塞事件循环导致进度接口无响应
        result = await asyncio.to_thread(self.apply_update, zip_file, version, skip_backup)
        if result['success']:
            result['environment'] = env
            if auto_restart:
                self._trigger_restart()
        return result

    async def update_to_latest(self, skip_backup=False, auto_restart=False):
        check = await self.check_for_updates()
        if check.get('error'):
            return {'success': False, 'message': f'检查失败: {check["error"]}'}
        if not check['has_update']:
            return {'success': False, 'message': '已是最新版本'}
        return await self.update_to_version(check['latest_version'], skip_backup=skip_backup, auto_restart=auto_restart)

    async def force_update(self, skip_backup=False, auto_restart=False):
        try:
            self._report('checking', '获取最新版本...', 0)
            commits = await self._fetch_api('/commits?per_page=1')
            if not commits or not isinstance(commits, list):
                return {'success': False, 'message': '无法获取版本信息'}
            latest = commits[0].get('sha', '')[:8]
            return await self.update_to_version(latest, skip_backup=skip_backup, auto_restart=auto_restart)
        except Exception as e:
            self._report('failed', f'获取版本失败: {e}', 0)
            return {'success': False, 'message': str(e)}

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
            result = self.apply_update(zip_file_path, version, skip_backup=skip_backup)
            if result['success'] and auto_restart:
                self._trigger_restart()
            return result
        except Exception as e:
            self._report('failed', f'更新失败: {e}', 0)
            return {'success': False, 'message': str(e)}
