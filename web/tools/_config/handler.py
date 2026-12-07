"""配置文件管理 — YAML 配置读写(保留注释 + 按钮序列化) / 扫码快捷绑定机器人"""

import base64
import contextlib
import logging
import os
import re
import secrets
import stat
import tempfile
import time
from urllib.parse import quote

import yaml
from aiohttp import web
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core.base.config import cfg
from core.network.access import DEFAULT_API_VERSION, TokenManager
from web.response import error, ok
from web.tools._bot.api import get_bot_api

log = logging.getLogger('ElainaBot.web.config')

_base_dir = ''


def set_context(base_dir: str):
    global _base_dir
    _base_dir = base_dir


def _config_dir():
    return os.path.join(_base_dir, 'config')


# ===== YAML 序列化工具 =====


class _TemplateDumper(yaml.SafeDumper):
    def represent_str(self, value):
        style = '|' if '\n' in value else None
        return self.represent_scalar('tag:yaml.org,2002:str', value, style=style)

    def represent_mapping(self, tag, mapping, flow_style=None):
        node = super().represent_mapping(tag, mapping, flow_style)
        for key, value in node.value:
            if key.value == 'buttons' and isinstance(value, yaml.SequenceNode):
                value.flow_style = True
        return node


_TemplateDumper.add_representer(str, _TemplateDumper.represent_str)


def _serialize_templates(data: dict) -> str:
    return yaml.dump(data, Dumper=_TemplateDumper, allow_unicode=True, sort_keys=False, width=4096)


def _same_yaml_values(left, right):
    # 比较 YAML 标记及标量值，包括 Python 中相等的 true/1 和 1/1.0。
    return yaml.safe_dump(left, sort_keys=True) == yaml.safe_dump(right, sort_keys=True)


# ===== 注释保留合并 =====

def _contains_yaml_comments(source):
    # 扫描标记之间的空白，避免将 Markdown 标题、URL、块标量内的 # 当作 YAML 注释。
    previous = 0
    for token in yaml.scan(source, Loader=yaml.SafeLoader):
        if '#' in source[previous:token.start_mark.index]:
            return True
        previous = token.end_mark.index
    return False


def _merge_preserving_comments(source: str, existing: dict, updates: dict) -> str:
    """仅替换有改动的顶层模板块，沿用文件头、相邻注释和其他模板的原文。"""
    merged = {**existing, **updates}
    if _same_yaml_values(merged, existing):
        return source
    node = yaml.compose(source, Loader=yaml.SafeLoader)
    if not isinstance(node, yaml.MappingNode):
        return _serialize_templates(merged)
    if node.flow_style:
        # flow 根映射没有独立的逐行模板块。重排映射时沿用文档前后的注释与标记。
        prefix = source[:node.start_mark.index]
        if prefix and not prefix.endswith('\n'):
            prefix += '\n'
        return prefix + _serialize_templates(merged) + source[node.end_mark.index:]
    entries = [key for key, _ in node.value]
    if any(key.tag != 'tag:yaml.org,2002:str' or key.start_mark.column != 0 for key in entries):
        return _serialize_templates(merged)

    lines = source.splitlines(keepends=True)
    end = node.end_mark.line + int(node.end_mark.column > 0)
    additions = {key: value for key, value in updates.items() if key not in existing}
    if additions:
        lines[end:end] = ['\n', _serialize_templates(additions)]
    for key in reversed(entries):
        start = key.start_mark.line
        name = key.value
        if name in updates and not _same_yaml_values(existing.get(name), updates[name]):
            last = end
            while last > start and (not lines[last - 1].strip() or lines[last - 1].lstrip().startswith('#')):
                last -= 1
            lines[start:last] = [_serialize_templates({name: updates[name]})]
        end = start

    candidate = ''.join(lines)
    try:
        if _same_yaml_values(yaml.safe_load(candidate), merged):
            return candidate
    except yaml.YAMLError:
        pass
    # 显式文档标记、块标量结尾空行等特殊布局也必须保留值和类型。
    return _serialize_templates(merged)


# ===== 路由处理 =====


async def handle_get_config(request: web.Request):
    """返回配置文件的原始内容（含环境变量占位符已解析）"""

    cdir = _config_dir()
    result = {}
    for name in ('bot', 'settings', 'templates'):
        path = os.path.join(cdir, f'{name}.yaml')
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                raw_text = f.read()
            # 解析 ${VAR_NAME:default} 环境变量占位符，避免前端显示原始占位符
            result[name] = cfg._resolve_env_vars(raw_text)
        else:
            result[name] = ''
    return ok(result)


def _save_yaml(path, content, expected):
    """在目标目录校验实际写入的 YAML，再原子替换原文件。"""
    fd, temp_path = tempfile.mkstemp(dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as tmp:
            tmp.write(content)
        with open(temp_path, encoding='utf-8') as saved:
            if not _same_yaml_values(yaml.safe_load(saved), expected):
                raise ValueError('保存后 YAML 内容或类型发生变化')
        if os.path.isfile(path):
            os.chmod(temp_path, stat.S_IMODE(os.stat(path).st_mode))
        os.replace(temp_path, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp_path)


async def handle_save_config(request: web.Request):
    try:
        body = await request.json()
        file_name = body.get('file', '')
        content = body.get('content', '')
        if file_name not in ('bot', 'settings', 'templates'):
            return error('无效的配置文件名', status=400)
        if not isinstance(content, str) or not content.strip():
            return error('内容不能为空', status=400)
        expected = yaml.safe_load(content)
        if not isinstance(expected, dict):
            return error('配置必须是 YAML 映射', status=400)

        path = os.path.join(_config_dir(), f'{file_name}.yaml')
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                original_text = f.read()
            if file_name == 'templates':
                # 面板允许提交部分模板，保留其他条目与原始注释。
                try:
                    existing = yaml.safe_load(original_text)
                except yaml.YAMLError:
                    existing = None
                if isinstance(existing, dict):
                    merged = {**existing, **expected}
                    # 源文件编辑器提交整份带注释的 YAML；可视化表单发送序列化后的数据。
                    if not (existing.keys() <= expected.keys() and _contains_yaml_comments(content)):
                        content = _merge_preserving_comments(original_text, existing, expected)
                    expected = merged
            with open(path + '.bak', 'w', encoding='utf-8') as backup:
                backup.write(original_text)

        _save_yaml(path, content, expected)
        if file_name in ('bot', 'settings'):
            cfg._do_reload(file_name, path, os.path.getmtime(path))

        return ok(message='配置已保存')
    except (ValueError, yaml.YAMLError) as e:
        return error(str(e), status=400)
    except Exception as e:
        return error(str(e), status=500)


# ===== 扫码快捷绑定机器人 =====

_BIND_URL = 'https://q.qq.com/qqbot/openclaw/connect.html?task_id={task_id}&source=elainabot&_wv=2'
_BIND_TASK_TTL = 600
_bind_tasks: dict = {}  # task_id -> (创建时间戳, 解密 key)


def _get_bind_api():
    return get_bot_api()


def _prune_bind_tasks():
    now = time.time()
    for tid in [t for t, (ts, _) in _bind_tasks.items() if now - ts > _BIND_TASK_TTL]:
        _bind_tasks.pop(tid, None)


def _decrypt_bind_secret(encrypted_b64: str, key_b64: str) -> str:
    """AES-256-GCM 解密: 密文 = nonce(12) + 正文 + tag(16)"""
    raw = base64.b64decode(encrypted_b64)
    key = base64.b64decode(key_b64)
    nonce, body = raw[:12], raw[12:]
    decrypted: bytes = AESGCM(key).decrypt(nonce, body, None)
    return decrypted.decode('utf-8')


async def _fetch_bot_profile(appid: str, secret: str) -> dict:
    """用绑定到的凭据请求 /users/@me, 提取机器人昵称和 QQ 号"""
    profile = {'name': '', 'robot_qq': ''}
    manager = TokenManager(appid, secret)
    try:
        await manager.ensure_token()
        response = await (await manager.get_client()).get(
            '/users/@me', headers={'Authorization': manager.authorization}
        )
        data = response.json() if response.status_code == 200 else {}
    finally:
        await manager.close()
    if not isinstance(data, dict):
        return profile
    profile['name'] = str(data.get('username', '') or '')
    for field in ('avatar', 'share_url'):
        m = re.search(r'[?&](?:nk|dst_uin|robot_uin|uin)=(\d+)', str(data.get(field, '') or ''))
        if m:
            profile['robot_qq'] = m.group(1)
            break
    return profile


def _apply_bound_bot(appid: str, secret: str, robot_qq: str = '') -> bool:
    """将绑定结果写入 bot.yaml 并热重载, 返回是否为新增机器人"""
    path = os.path.join(_config_dir(), 'bot.yaml')
    data: dict[str, object] = {}
    if os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            original = f.read()
        with open(path + '.bak', 'w', encoding='utf-8') as fb:
            fb.write(original)
        data = yaml.safe_load(original) or {}
    bots = data.get('bots')
    if not isinstance(bots, list):
        bots = []
    data['bots'] = bots
    created = True
    for bot in bots:
        if isinstance(bot, dict) and str(bot.get('appid') or '').strip() == appid:
            bot['secret'] = secret
            bot['enabled'] = True
            if robot_qq and not str(bot.get('robot_qq') or '').strip():
                bot['robot_qq'] = robot_qq
            if not isinstance(bot.get('websocket'), dict):
                bot['websocket'] = {'enabled': True}
            created = False
            break
    if created:
        bots.append(
            {
                'enabled': True,
                'appid': appid,
                'secret': secret,
                'api_version': DEFAULT_API_VERSION,
                'robot_qq': robot_qq,
                'owner_ids': [],
                'websocket': {'enabled': True},
            }
        )
    content = '# ===== 机器人配置 =====\n# 支持多机器人，每个机器人独立配置\n# 修改后自动热加载，无需重启\n\n' + yaml.dump(
        data, allow_unicode=True, sort_keys=False, default_flow_style=False
    )
    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)

    cfg._do_reload('bot', path, os.path.getmtime(path))
    return created


async def handle_qr_bind_start(request: web.Request):
    """创建扫码绑定任务, 返回二维码内容 URL"""
    api = _get_bind_api()
    key = base64.b64encode(secrets.token_bytes(32)).decode()
    resp = await api.create_bind_task(key)
    task_id = (resp.get('data') or {}).get('task_id') if resp.get('retcode') == 0 else None
    if not task_id:
        return error(resp.get('msg') or '创建绑定任务失败')
    _prune_bind_tasks()
    task_id = str(task_id)
    _bind_tasks[task_id] = (time.time(), key)
    return ok({'task_id': task_id, 'url': _BIND_URL.format(task_id=quote(task_id))})


async def handle_qr_bind_poll(request: web.Request):
    """轮询绑定结果; 扫码完成后解密 Secret 并自动写入 bot.yaml"""
    body = await request.json()
    task_id = str(body.get('task_id') or '')
    entry = _bind_tasks.get(task_id)
    if not entry:
        return error('绑定任务不存在或已过期', status=200, data={'status': 'not_found'})
    api = _get_bind_api()
    resp = await api.poll_bind_result(task_id)
    if resp.get('retcode') != 0:
        return error(resp.get('msg') or '查询绑定结果失败', status=200, data={'status': 'error'})
    d = resp.get('data') or {}
    status = d.get('status')
    if status == 2:  # COMPLETED
        _bind_tasks.pop(task_id, None)
        appid = str(d.get('bot_appid') or '')
        encrypted = d.get('bot_encrypt_secret') or ''
        if not appid or not encrypted:
            return error('绑定结果缺少 AppID/Secret', status=200, data={'status': 'error'})
        try:
            secret = _decrypt_bind_secret(encrypted, entry[1])
        except Exception as e:
            return error(f'解密 Secret 失败: {e}', status=200, data={'status': 'error'})
        robot_qq = ''
        with contextlib.suppress(Exception):
            robot_qq = (await _fetch_bot_profile(appid, secret)).get('robot_qq', '')
        try:
            created = _apply_bound_bot(appid, secret, robot_qq)
        except Exception as e:
            return error(f'写入配置失败: {e}', status=200, data={'status': 'error'})
        return ok({'status': 'completed', 'appid': appid, 'created': created})
    if status == 3:  # EXPIRED
        _bind_tasks.pop(task_id, None)
        return ok({'status': 'expired'})
    return ok({'status': 'waiting'})
