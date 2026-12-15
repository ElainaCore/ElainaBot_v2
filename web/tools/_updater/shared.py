"""框架更新 — 常量, GitHub URL, 镜像列表, 缓存读写"""

import asyncio
import json
import logging
import os

from core.network.api_errors import report_api_error

log = logging.getLogger('ElainaBot.web.updater')


async def report_download_error(response, url, module):
    """下载失败时只读一小段错误正文，避免影响镜像回退。"""
    detail = {'message': getattr(response, 'reason', '')}
    try:
        async with asyncio.timeout(1):
            raw = await response.content.read(4096)
    except Exception:
        raw = b''
    if raw:
        try:
            detail = json.loads(raw)
        except ValueError:
            detail = {'message': raw.decode(errors='replace')}
    report_api_error('GET', url, detail, status=response.status, module=module)


GITHUB_REPO = 'ElainaCore/ElainaBot_v2'
GITHUB_API_URL = f'https://api.github.com/repos/{GITHUB_REPO}'
GITHUB_DOWNLOAD_URL = f'https://github.com/{GITHUB_REPO}/archive/main.zip'
GITHUB_SHA_URL = f'https://codeload.github.com/{GITHUB_REPO}/zip/{{version}}'

# GitHub API 代理 (能代理 api.github.com 请求)
GITHUB_API_MIRRORS = [
    f'https://api.github.com/repos/{GITHUB_REPO}',  # 直连
    f'https://ghproxy.cc/https://api.github.com/repos/{GITHUB_REPO}',
    f'https://gh-proxy.com/https://api.github.com/repos/{GITHUB_REPO}',
    f'https://ghproxy.net/https://api.github.com/repos/{GITHUB_REPO}',
    f'https://mirror.ghproxy.com/https://api.github.com/repos/{GITHUB_REPO}',
    f'https://gh.api.99988866.xyz/https://api.github.com/repos/{GITHUB_REPO}',
]


# 前三个也用于下载失败时的默认备用线路。
GITHUB_FILE_MIRRORS = [
    'https://ghfast.top/',
    'https://gh-proxy.com/',
    'https://ghproxy.net/',
    'https://github.chenc.dev/',
    'https://ghproxy.cfd/',
    'https://github.tbedu.top/',
    'https://ghproxy.cc/',
    'https://gh.monlor.com/',
    'https://cdn.akaere.online/',
    'https://gh.idayer.com/',
    'https://gh.llkk.cc/',
    'https://ghpxy.hwinzniej.top/',
    'https://github-proxy.memory-echoes.cn/',
    'https://git.yylx.win/',
    'https://gitproxy.mrhjx.cn/',
    'https://gh.fhjhy.top/',
    'https://gp.zkitefly.eu.org/',
    'https://ghfile.geekertao.top/',
    'https://j.1lin.dpdns.org/',
    'https://ghproxy.imciel.com/',
    'https://github-proxy.teach-english.tech/',
    'https://gh.927223.xyz/',
    'https://github.ednovas.xyz/',
    'https://ghf.xn--eqrr82bzpe.top/',
    'https://gh.dpik.top/',
    'https://gh.jasonzeng.dev/',
    'https://gh.xxooo.cf/',
    'https://gh.bugdey.us.kg/',
    'https://ghm.078465.xyz/',
    'https://j.1win.ggff.net/',
    'https://tvv.tw/',
    'https://gitproxy.127731.xyz/',
    'https://gh.inkchills.cn/',
    'https://ghproxy.cxkpro.top/',
    'https://gh.sixyin.com/',
    'https://github.geekery.cn/',
    'https://git.669966.xyz/',
    'https://gh.5050net.cn/',
    'https://gh.felicity.ac.cn/',
    'https://github.dpik.top/',
    'https://ghp.keleyaa.com/',
    'https://gh.wsmdn.dpdns.org/',
    'https://ghproxy.monkeyray.net/',
    'https://fastgit.cc/',
    'https://gh.catmak.name/',
    'https://gh.noki.icu/',
]

# ==================== 镜像缓存  ====================


def _mirror_cache_path():
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        'data',
        'mirror_cache.json',
    )


def _save_mirror_cache(mirrors):
    try:
        path = _mirror_cache_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump({'mirrors': mirrors}, f)
    except (OSError, TypeError, ValueError):
        pass


def _load_mirror_cache():
    """读取磁盘缓存 (永久有效, 全失败时由调用方重新测速)"""
    try:
        path = _mirror_cache_path()
        if not os.path.isfile(path):
            return []
        with open(path, encoding='utf-8') as f:
            return json.load(f).get('mirrors', [])
    except Exception:
        return []


def clear_mirror_cache():
    """删除磁盘缓存, 强制下次重新测速"""
    try:
        path = _mirror_cache_path()
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def _build_mirror_url(original_url, mirror):
    """拼接镜像 URL"""
    if not mirror:
        return original_url
    return mirror.rstrip('/') + '/' + original_url


def _github_mirror_settings_path(base_dir):
    return os.path.join(str(base_dir), 'data', 'update_settings.json')


def load_github_mirror(base_dir):
    """读取框架更新与插件市场共用的 GitHub 镜像偏好。"""
    settings_path = _github_mirror_settings_path(base_dir)
    try:
        with open(settings_path, encoding='utf-8') as f:
            return json.load(f).get('custom_mirror', '') or ''
    except (OSError, TypeError, ValueError):
        return ''


# 默认跳过的路径
DEFAULT_SKIP = ['config/', 'data/', 'plugins/', 'modules/', '.git/', '__pycache__/', 'tests/', '.github/', '.gitignore', 'README.md']
# 白名单: 即使父目录在 skip 列表, 这些路径仍然正常更新
DEFAULT_WHITELIST = ['plugins/system/', 'plugins/alone/示例插件.py']
