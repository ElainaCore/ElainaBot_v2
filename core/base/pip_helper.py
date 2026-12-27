"""pip 依赖安装辅助 — 插件/模块共用, 自动适配环境并多镜像兜底"""

import asyncio
import importlib
import importlib.metadata as _metadata
import importlib.util
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl, urldefrag

from core.base.logger import FRAMEWORK, get_logger
from core.base.tasks import finish_before_cancel

log = get_logger(FRAMEWORK, '依赖安装')

# site-packages 不可写时, 依赖 --target 装到此可写目录并注入 sys.path
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DEPS_DIR = os.path.join(_ROOT_DIR, '.pydeps')


def framework_env_root(root: Path) -> Path:
    """不同 Python ABI 和平台的二进制包不能混用。"""
    import sysconfig

    return root / '.pydeps' / '.framework' / f'{sys.implementation.cache_tag}-{sysconfig.get_platform()}'


def selected_framework_env(root: Path) -> Path | None:
    directory = framework_env_root(root)
    try:
        name = (directory / 'current').read_text(encoding='ascii').strip()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        log.warning(f'无法读取框架依赖版本，沿用原环境: {exc}')
        return None
    if re.fullmatch(r'env-[0-9a-f]{32}', name) and (directory / name).is_dir():
        return directory / name
    log.warning('框架依赖目录无效，沿用原环境')
    return None


# 进程启动时只选择一次。面板在后台准备下一版时，当前进程和 pip 子进程仍使用本版。
_ACTIVE_ENV = selected_framework_env(Path(_ROOT_DIR)) if os.path.isdir(_DEPS_DIR) else None


def load_bootstrap_env():
    path = Path(_ROOT_DIR, '.env')
    if not path.is_file():
        return True
    try:
        from dotenv import load_dotenv
    except ImportError:
        return False
    load_dotenv(path, override=False)
    return True


def _bootstrap_auto_install(path):
    """无 PyYAML 时仅读取简单的 pip 映射，其余顶层配置的子项不影响安装策略。"""
    section = ''
    enabled = True
    sections = set()
    entry = re.compile(r"""  (\w+): +("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[\w./+-]+)(?: +\#.*)? *""")
    try:
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            if not line.strip() or line.lstrip().startswith('#'):
                continue
            header = re.fullmatch(r'(\w+):(?: +#.*| *)', line)
            if header and header[1] not in sections:
                section = header[1]
                sections.add(section)
                continue
            if section and section != 'pip' and line.startswith(' '):
                continue
            child = entry.fullmatch(line)
            if not section or not child:
                break
            if section == 'pip' and child[1] == 'auto_install':
                value = child[2]
                if value.startswith(('"', "'")):
                    value = value[1:-1]
                enabled = value.lower() in ('true', 'yes', 'on')
        else:
            return enabled
    except (OSError, UnicodeError) as exc:
        log.warning(f'无法读取 {path}: {exc}')
    log.warning(f'请先手动安装 PyYAML，以读取 {path} 中的 pip.auto_install 设置')
    return False


def _pip_setting(key, default):
    # 与 ConfigManager 的设置文件查找顺序一致，引导阶段不写入配置。
    config_dir = Path(_ROOT_DIR, 'config')
    paths = [config_dir / name for name in ('settings.yaml', 'settings.yml', 'settings', 'settings.example.yaml')]
    paths.append(Path(_ROOT_DIR, 'config.defaults', 'settings.example.yaml'))
    path = next((p for p in paths if p.is_file()), paths[0])
    try:
        from core.base.config import cfg
    except ImportError:
        if path.exists() and key == 'auto_install':
            return _bootstrap_auto_install(path)
        return default
    if cfg._ready:
        return cfg.get('settings', f'pip.{key}', default)

    import yaml

    try:
        with open(path, encoding='utf-8-sig') as f:
            settings = yaml.safe_load(f) or {}
    except FileNotFoundError:
        return default
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        log.warning(f'无法读取依赖安装设置: {exc}')
        return False if key == 'auto_install' else default
    if not isinstance(settings, dict) or ('pip' in settings and not isinstance(settings['pip'], dict)):
        log.warning(f'{path} 中的依赖安装设置格式无效')
        return False if key == 'auto_install' else default
    value = settings.get('pip', {}).get(key)
    if key == 'auto_install' and isinstance(value, str) and '${' in value and not load_bootstrap_env():
        log.warning('请先手动安装 python-dotenv 以解析 .env 中的依赖安装策略')
        return False
    settings = cfg._resolve_env_vars_recursive(settings)
    pip_settings = settings.get('pip') if isinstance(settings, dict) else None
    return pip_settings.get(key, default) if isinstance(pip_settings, dict) else default


def _auto_install_enabled():
    value = _pip_setting('auto_install', True)
    return value is True or (isinstance(value, str) and value.lower().strip() in ('true', 'yes', 'on', '1'))


def _subprocess_env():
    """子进程使用与当前进程一致的依赖搜索路径，包括免 root 的 .pydeps。"""
    env = os.environ.copy()
    if _DEPS_DIR in sys.path:
        paths = [str(_ACTIVE_ENV)] if _ACTIVE_ENV else []
        paths.extend((_DEPS_DIR, env.get('PYTHONPATH', '')))
        env['PYTHONPATH'] = os.pathsep.join(filter(None, paths))
    return env


def _ensure_deps_dir_on_path():
    if _DEPS_DIR not in sys.path:
        sys.path.insert(0, _DEPS_DIR)
    if _ACTIVE_ENV and str(_ACTIVE_ENV) not in sys.path:
        sys.path.insert(0, str(_ACTIVE_ENV))
    importlib.invalidate_caches()


if os.path.isdir(_DEPS_DIR):
    _ensure_deps_dir_on_path()

# 独立单线程池: pip 阻塞操作不占用 asyncio 默认执行器
_EXECUTOR = None
_EXECUTOR_LOCK = threading.Lock()


def _executor():
    global _EXECUTOR
    if _EXECUTOR is None:
        with _EXECUTOR_LOCK:
            if _EXECUTOR is None:
                from concurrent.futures import ThreadPoolExecutor

                _EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix='pip-install')
    return _EXECUTOR


def _looks_like_permission_error(stderr):
    s = (stderr or '').lower()
    return any(k in s for k in ('permission denied', 'errno 13', 'could not install packages',
                                'consider using the `--user`', "consider using the '--user'",
                                'read-only file system', 'access is denied', 'externally-managed-environment'))


def _pip_install_sync(cmd, name, deps_summary='', *, cancel=None):
    """同步执行 pip install (独立线程池中运行), 返回 (returncode, stderr)。"""
    if cancel is not None and cancel.is_set():
        raise asyncio.CancelledError
    log.info(f'[{name}] 正在安装依赖: {deps_summary}' if deps_summary else f'[{name}] 正在安装依赖...')
    if cancel is None:
        # 框架引导阶段可能还没有安装 psutil。
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace',
                                    timeout=300, env=_subprocess_env())
        except subprocess.TimeoutExpired:
            return 124, 'pip 安装超时 (>300s)'
        return result.returncode, (result.stderr or '').strip()

    from core.base.restart import stop_child_processes

    # 构建工具可能继承 stderr 并比 pip 存活更久。临时文件不需要等所有写端关闭。
    with tempfile.TemporaryFile(mode='w+', encoding='utf-8', errors='replace') as stderr:
        process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=stderr, env=_subprocess_env())
        deadline = time.monotonic() + 300
        try:
            while not cancel.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return 124, 'pip 安装超时 (>300s)'
                try:
                    code = process.wait(timeout=min(remaining, 0.2))
                except subprocess.TimeoutExpired:
                    continue
                stderr.seek(0)
                return code, stderr.read().strip()
            # 跳过镜像重试和备用安装目录，确保回滚前子进程已退出。
            raise asyncio.CancelledError
        finally:
            if process.poll() is None:
                # Windows 虚拟环境的 python.exe 可能只是启动器。仅停止本次安装的进程树。
                try:
                    stop_child_processes(timeout=0.5, parent_pid=process.pid)
                finally:
                    process.kill()
                    process.wait(timeout=1)


_REQ_RE = re.compile(r'^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*([<>=!~;@].*)?$')


def _norm_pkg(name):
    """PEP 503 规范化包名 (跨清单去重用)。"""
    return re.sub(r'[-_.]+', '-', name).lower()


def _parse_req(line):
    """解析一行依赖 → (包名, 版本元组, 原始 spec); 无效行返回 None。"""
    s = line.split('#', 1)[0].strip()
    if not s or s.startswith('-'):
        return None
    m = _REQ_RE.match(s)
    if not m:
        return None
    name, rest = m.group(1), (m.group(2) or '').split(';', 1)[0]
    vm = re.search(r'([0-9]+(?:\.[0-9]+)*)', rest)
    try:
        ver = tuple(int(x) for x in vm.group(1).split('.')) if vm else ()
    except ValueError:
        ver = ()
    return name, ver, s


def _merge_requirements(req_files):
    """只对简单的最低版本声明取最大值，其余声明保留原始约束。"""
    specs = {}
    lower_bounds = {}
    for fp in req_files:
        with open(fp, encoding='utf-8-sig') as f:
            for raw in f:
                # URL 中的 #fragment 不能作为注释删除。
                spec = re.split(r'\s+#', raw.strip(), maxsplit=1)[0].strip()
                if not spec or spec.startswith('#'):
                    continue
                if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*\s*>=\s*\d+(?:\.\d+)*', spec):
                    name, version, _ = _parse_req(spec)
                    key = _norm_pkg(name)
                    if key not in lower_bounds or version > lower_bounds[key][0]:
                        lower_bounds[key] = (version, spec)
                        specs[key] = spec
                else:
                    specs[(spec,)] = spec
    return list(specs.values())


def _discover_req_files(target_dir):
    """目录下所有依赖清单: requirements.txt + *_requirements.txt。"""
    try:
        names = sorted(os.listdir(target_dir))
    except OSError:
        return []
    return [os.path.join(target_dir, f) for f in names
            if (f == 'requirements.txt' or f.endswith('_requirements.txt'))
            and os.path.isfile(os.path.join(target_dir, f))]


def _direct_url_matches(dist, url):
    """PEP 610 元数据能离线证明已安装包的下载地址和指定的版本/摘要。"""
    info = json.loads(dist.read_text('direct_url.json') or '{}')
    base, fragment = urldefrag(url)
    if not isinstance(info, dict) or not info.get('url'):
        return False
    if vcs := info.get('vcs_info'):
        prefix = f'{vcs.get("vcs")}+{info["url"]}'
        revisions = (vcs.get('requested_revision'), vcs.get('commit_id'))
        if base != prefix and not any(rev and base == f'{prefix}@{rev}' for rev in revisions):
            return False
    elif base != info.get('url'):
        return False
    archive = info.get('archive_info', {})
    hashes = dict(archive.get('hashes', {}))
    if '=' in archive.get('hash', ''):
        algorithm, digest = archive['hash'].split('=', 1)
        hashes.setdefault(algorithm, digest)
    return all((info.get('subdirectory') if key == 'subdirectory' else hashes.get(key)) == value for key, value in parse_qsl(fragment))


def _check_specs(specs, constraints=(), *, older=None, conflicts=None):
    """区分确定缺失与无法离线核对的声明，避免配置了私有源就停用插件。"""
    try:
        from packaging.requirements import InvalidRequirement, Requirement
    except ImportError:
        try:
            from pip._vendor.packaging.requirements import InvalidRequirement, Requirement
        except ImportError:
            return [], list(specs)

    required_names = set()

    def satisfied(req, seen, *, direct=None):
        required_names.add(_norm_pkg(req.name))
        try:
            dist = _metadata.distribution(req.name)
        except _metadata.PackageNotFoundError:
            return False
        wrong_source = req.url and not _direct_url_matches(dist, req.url)
        if wrong_source or (req.specifier and not req.specifier.contains(dist.version, prereleases=True)):
            # 框架只把直接依赖的版本下限视为建议。上限、排除项、来源和约束仍须满足。
            if older is not None and direct is not None and not wrong_source and all(
                bound.operator in ('>=', '>') or bound.contains(dist.version, prereleases=True)
                for bound in req.specifier
            ):
                older[direct] = (req, dist.version)
            else:
                if conflicts is not None:
                    conflicts.add(f'{req.name} 已安装 {dist.version}，要求 {req.specifier or "指定来源"}')
                return False
        # 约束也适用于间接依赖；只沿当前环境和所选 extras 实际启用的依赖查找。
        if not (req.extras or constraints) or str(req) in seen:
            return True
        seen.add(str(req))
        for dep in getattr(dist, 'requires', None) or ():
            child = Requirement(dep)
            if child.marker and not any(child.marker.evaluate({'extra': extra}) for extra in ('', *req.extras)):
                continue
            if not satisfied(child, seen):
                return False
        return True

    missing, unknown = [], []
    for spec in specs:
        try:
            req = Requirement(spec)
            if req.marker and not req.marker.evaluate():
                continue
            if not satisfied(req, set(), direct=spec):
                missing.append(spec)
        except (InvalidRequirement, ValueError):
            unknown.append(spec)
    for spec in constraints:
        try:
            req = Requirement(spec)
            if _norm_pkg(req.name) in required_names and (not req.marker or req.marker.evaluate()) and not satisfied(req, set()):
                missing.append(spec)
        except (InvalidRequirement, ValueError):
            unknown.append(spec)
    return missing, unknown


def _missing_specs(specs):
    missing, unknown = _check_specs(specs)
    return None if unknown else missing


def _read_files(files):
    """解析本地清单并保留 pip 选项和哈希，供跳过已接受的旧版本时使用。"""
    specs, constraints, lines = [], [], []
    visited = set()

    def read(path, is_constraint=False):
        key = (path.resolve(), is_constraint)
        if key in visited:
            return
        visited.add(key)
        contents = path.read_text(encoding='utf-8-sig').replace('\\\n', '').splitlines()
        for line in contents:
            spec = re.split(r'\s+#', line.strip(), maxsplit=1)[0].strip()
            if not spec or spec.startswith('#'):
                continue
            include = re.fullmatch(r'(-[rc]|--requirement|--constraint)(?:[ =]?)(.+)', spec)
            if include:
                nested = include[2].strip().strip('"\'')
                if '://' not in nested:
                    nested_path = path.parent / nested
                    constraint = include[1] in ('-c', '--constraint')
                    if not is_constraint and constraint:
                        lines.append((None, f'-c "{nested_path.resolve()}"'))
                    read(nested_path, is_constraint or constraint)
                    continue
            declaration = re.split(r'\s+--hash(?:=|\s)', spec, maxsplit=1)[0]
            if not is_constraint:
                lines.append((declaration, line))
            if spec.split('=', 1)[0].split()[0] in (
                '-i', '--index-url', '--extra-index-url', '--find-links', '-f', '--trusted-host',
                '--no-index', '--require-hashes', '--pre', '--prefer-binary', '--no-binary', '--only-binary',
            ):
                continue
            (constraints if is_constraint else specs).append(declaration)

    for file in files:
        read(Path(file))
    return specs, constraints, lines


def _check_files(files):
    specs, constraints, _ = _read_files(files)
    return _check_specs(specs, constraints)


def all_requirements_met(req_path):
    """检查单份 requirements.txt 中所有包是否已安装 (纯本地)。"""
    try:
        return _check_files([req_path]) == ([], [])
    except (OSError, UnicodeError):
        return False


def _mirror_attempts():
    """None 表示沿用 pip 配置，空字符串表示显式切换到官方源。"""
    mirrors = _pip_setting('mirrors', None)
    if isinstance(mirrors, (list, tuple)) and mirrors:
        seq = [str(m).strip() for m in mirrors if str(m).strip()]
    else:
        one = str(_pip_setting('mirror', '') or os.environ.get('ELAINABOT_PIP_MIRROR', '')).strip()
        seq = [one] if one else []
    return list(dict.fromkeys([*(seq or [None]), '']))


def _build_cmd(requirement_args, mirror, no_cache, target=None):
    cmd = [sys.executable, '-m', 'pip', 'install', '--quiet', '--no-input', '--disable-pip-version-check']
    if no_cache:
        cmd.append('--no-cache-dir')
    if target:
        cmd.extend(['--target', target])
    if mirror is not None:
        cmd.extend(['-i', mirror or os.environ.get('ELAINABOT_OFFICIAL_PIP_SOURCE') or 'https://pypi.org/simple'])
    return cmd + requirement_args


def _install_requirements_sync(name, target_dir, no_cache, cancel=None):
    req_files = _discover_req_files(target_dir)
    if not req_files:
        return True
    return _ensure_specs(name, (), no_cache, req_files, cancel=cancel)


def _pip_file_args(files):
    """优先将完整清单交给 pip。"""
    return [arg for path in files for arg in ('-r', path)]


def _installed_pins(*, environment=None):
    """补缺时保护所有可见版本。扩展修正版本时只锁定面板选定的独立框架环境。"""
    pins = {}
    distributions = _metadata.distributions(path=[str(environment)]) if environment else _metadata.distributions()
    for dist in distributions:
        name, version = dist.name, dist.version
        if not name or not version or not re.fullmatch(r'[\w.-]+', name) or not re.fullmatch(r'[\w.+!-]+', version):
            continue
        # .pydeps 与虚拟环境可能有同名包，优先保留搜索路径中最先出现的版本。
        pins.setdefault(_norm_pkg(name), version)
    return [f'{name}=={version}' for name, version in pins.items()]


def _extension_limits(framework, directory):
    """只约束扩展与框架共享的包，避免 --target 连带安装整个框架。"""
    try:
        from packaging.requirements import InvalidRequirement, Requirement
    except ImportError:
        from pip._vendor.packaging.requirements import InvalidRequirement, Requirement

    specs, constraints, _ = _read_files([framework])
    older = {}
    _check_specs(specs, constraints, older=older)
    limits = []
    for declarations, direct in ((specs, True), (constraints, False)):
        for spec in declarations:
            try:
                req = Requirement(spec)
            except InvalidRequirement:
                continue  # pip 专用安装指令不能作为版本约束。
            if req.marker and not req.marker.evaluate():
                continue
            # 约束文件不接受 extras。已允许的低版本只放宽下限，保留上限和排除项。
            bounds = req.specifier
            if direct and spec in older:
                bounds = [bound for bound in bounds if bound.operator not in ('>', '>=')]
            suffix = f' @ {req.url}' if req.url else ','.join(map(str, bounds))
            limits.append(req.name + suffix)
    path = Path(directory) / 'framework.txt'
    path.write_text('\n'.join(limits), encoding='utf-8')
    return str(path)


def _ensure_specs(name, specs, no_cache=False, req_files=(), *, cancel=None, require_known=False, warn_older=True, protect_versions=False):
    framework = os.path.join(_ROOT_DIR, 'requirements.txt')
    is_framework = framework in req_files
    older = {} if is_framework else None
    conflicts = set()
    constraints, lines = [], []
    if req_files:
        specs, constraints, lines = _read_files(req_files)
    missing, unknown = _check_specs(specs, constraints, older=older, conflicts=conflicts)
    if conflicts and (is_framework or protect_versions):
        log.warning(f'[{name}] 依赖版本或来源不匹配，请手动更新: {", ".join(sorted(conflicts))}')
        return False
    if older and warn_older:
        for req, version in older.values():
            log.warning(f'[{name}] {req.name} 已安装 {version}，低于声明版本 {req.specifier}，继续使用当前版本')
    if not missing and not unknown:
        return True
    if not _auto_install_enabled():
        return _report_manual_deps(name, missing, unknown, require_known=is_framework or require_known)

    with tempfile.TemporaryDirectory(prefix='elaina-deps-') as directory:
        args = _pip_file_args(req_files) if req_files else list(specs)
        if conflicts and req_files and os.path.isfile(framework):
            args = ['-c', _extension_limits(framework, directory), *args]
        elif older:
            pending = Path(directory) / 'requirements.txt'
            # 保留 extras，仍可补装本机旧版所需的可选依赖。
            retained = {
                spec: f'{req.name}[{",".join(sorted(req.extras))}]' if req.extras else req.name
                for spec, (req, _) in older.items()
            }
            pending.write_text('\n'.join(retained.get(spec, line) for spec, line in lines), encoding='utf-8')
            args = ['-r', str(pending)]
        if not conflicts or _ACTIVE_ENV:
            pins = Path(directory) / 'installed.txt'
            versions = _installed_pins(environment=_ACTIVE_ENV if conflicts else None)
            pins.write_text('\n'.join(versions), encoding='utf-8')
            args.extend(('-c', str(pins)))
        return _install_packages(name, args, missing or unknown, no_cache, cancel=cancel, replace_target=bool(conflicts))


def _report_manual_deps(name, missing, unknown, *, require_known=False):
    if missing:
        log.warning(f'[{name}] pip.auto_install 已关闭，请手动安装: {", ".join(missing)}')
    if unknown:
        log.warning(f'[{name}] pip.auto_install 已关闭，部分 pip 专用声明无法离线核对，请确认手动安装结果')
    return not missing and (not require_known or not unknown)


def _install_packages(name, requirement_args, specs, no_cache, *, cancel=None, replace_target=False):
    if importlib.util.find_spec('pip') is None:
        code, stderr = _pip_install_sync([sys.executable, '-m', 'ensurepip'], name, 'pip', cancel=cancel)
        if code:
            log.warning(f'[{name}] 当前 Python 缺少 pip，自动初始化失败: {stderr[-1000:]}')
            return False
        importlib.invalidate_caches()

    deps_summary = ', '.join(specs)
    mirrors = _mirror_attempts()

    def _try(target=None):
        """按镜像顺序尝试安装; 返回 (成功?, 最后错误, 是否疑似权限问题)。"""
        last, perm = '', False
        for mirror in mirrors:
            # pip --target 默认跳过已有目录，调整扩展版本时必须允许覆盖旧文件。
            args = ['--upgrade', *requirement_args] if target and replace_target else requirement_args
            cmd = _build_cmd(args, mirror, no_cache, target=target)
            source = '默认源' if mirror is None else mirror or '官方源'
            tag = f'{source}{" →.pydeps" if target else ""}'
            try:
                rc, stderr = _pip_install_sync(cmd, name, f'{deps_summary} (源: {tag})', cancel=cancel)
            except Exception as e:
                last = str(e)
                log.warning(f'[{name}] 依赖安装异常 (源: {tag}): {e}')
                continue
            if rc == 0:
                importlib.invalidate_caches()
                return True, '', False
            last = stderr
            perm = perm or _looks_like_permission_error(stderr)
            if stderr:
                log.warning(f'[{name}] pip 失败 (源: {tag}): {stderr[:200]}')
        return False, last, perm

    ok, last_stderr, perm = _try()
    # site-packages 不可写 → 改装到可写的 .pydeps 并注入 sys.path。
    if not ok and perm:
        os.makedirs(_DEPS_DIR, exist_ok=True)
        _ensure_deps_dir_on_path()
        log.info(f'[{name}] site-packages 不可写, 依赖改装到 {_DEPS_DIR} (免 root)...')
        ok, last_stderr, _ = _try(target=_DEPS_DIR)
    if ok:
        return True
    log.warning(f'[{name}] 依赖安装失败, 已尝试全部镜像/兜底; 最后错误: {last_stderr[:1000]}')
    return False


async def install_requirements(name, target_dir, *, skip_if_met=True, no_cache=False):
    """检查扩展依赖，按自动安装设置补装缺失包或调整不兼容的版本。"""
    cancel = threading.Event()
    worker = _executor().submit(_install_requirements_sync, name, target_dir, no_cache, cancel)
    result = asyncio.wrap_future(worker)
    try:
        return await asyncio.shield(result)
    except asyncio.CancelledError as cancellation:
        # 排队中的任务直接移除，运行中的任务需先停止访问模块目录。
        cancel.set()
        if not worker.cancel():
            try:
                await finish_before_cancel(result)
            except asyncio.CancelledError:
                pass  # 保留调用方的取消原因。
            except Exception as exc:
                raise cancellation from exc
        raise


def ensure_framework_dependencies():
    """在导入 Application 及其第三方依赖前引导框架运行环境。"""
    if not _install_requirements_sync('框架', _ROOT_DIR, False):
        raise RuntimeError('框架依赖未就绪，请检查上方依赖安装日志')


def _prepare_launcher_dependencies(*, setup_only=False):
    """普通启动只检查框架；扩展在实际启用时检查，停用项不参与启动。"""
    load_bootstrap_env()
    try:
        # 普通启动紧接着还会运行 main.py，由它统一提示一次低版本。
        framework = _discover_req_files(_ROOT_DIR)
        if not _ensure_specs('框架', (), req_files=framework, warn_older=setup_only):
            return False
        if not setup_only:
            return True
        # 显式准备完整环境时再合并扩展清单，一起检查约束与版本冲突。
        files = []
        for kind in ('modules', 'plugins'):
            for directory, _, names in os.walk(os.path.join(_ROOT_DIR, kind)):
                if any(name == 'requirements.txt' or name.endswith('_requirements.txt') for name in names):
                    files.extend(_discover_req_files(directory))
        return not files or _ensure_specs('模块和插件', (), req_files=files, require_known=True)
    except (OSError, UnicodeError) as exc:
        log.warning(f'启动依赖检查失败: {exc}')
        return False


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    load_bootstrap_env()
    os.environ.setdefault('ELAINABOT_PIP_MIRROR', 'https://pypi.tuna.tsinghua.edu.cn/simple')
    if len(sys.argv) == 2 and sys.argv[1] == '--desktop':
        raise SystemExit(0 if _ensure_specs('Windows 桌面面板', ['pywebview>=6.2,<7'], protect_versions=True) else 1)
    raise SystemExit(0 if _prepare_launcher_dependencies(setup_only='--setup-only' in sys.argv[1:]) else 1)
