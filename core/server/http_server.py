"""HTTP 服务器管理 — aiohttp 启动/关闭/Web面板挂载"""

import asyncio
import contextlib
import errno
import json
import logging
import os
import socket
from ipaddress import ip_address
from typing import cast

import psutil
from aiohttp import web
from aiohttp.http_exceptions import BadHttpMessage
from aiohttp.web import AppRunner, TCPSite

from core.base.config import cfg
from core.base.restart import RESTART_RECOVERY_ENV
from core.base.retry import ExponentialBackoff
from core.network.api_errors import collect_api_errors, error_message, is_api_error, report_api_error
from core.server.webhook import request_appid

log = logging.getLogger('ElainaBot.http_server')


def _summarize_http2_preface(record: logging.LogRecord) -> bool:
    # aiohttp 在进入中间件前就会拒绝 HTTP/2 连接前言，只需记录来源和状态码。
    exc = record.exc_info[1] if record.exc_info else None
    if isinstance(exc, BadHttpMessage) and exc.message.startswith('Pause on PRI/Upgrade:'):
        peer = record.args[0] if isinstance(record.args, tuple) and record.args else '未知地址'
        log.info('HTTP/1.1 端口收到来自 %s 的 HTTP/2 连接，已返回 400', peer)
        return False
    return True


_request_log = logging.getLogger('aiohttp.server.ElainaBot')
_request_log.addFilter(_summarize_http2_preface)


def _record_response_error(request, response, seen):
    status = response.status
    body = getattr(response, 'body', None)
    is_json = response.content_type == 'application/json' or response.content_type.endswith('+json')
    # 正常 Webhook 中的 code 是交互应答。文件和显式成功的面板响应无需再次解码。
    if status < 400 and (
        request.path == '/' or not is_json or not isinstance(body, bytes)
        or body.startswith(b'{"success": true')
    ):
        return
    data = None
    if is_json and isinstance(body, bytes):
        with contextlib.suppress(ValueError, RecursionError):
            data = json.loads(body)
    if status < 400 and not is_api_error(data):
        return
    if data is None:
        text = body[:4096].decode(errors='replace') if isinstance(body, bytes) and response.content_type.startswith('text/') else ''
        data = {'message': text or response.reason}
    if error_message(data) in seen:
        return
    report_api_error(request.method, request.path, data, appid=request_appid(request), status=status, module='Webhook' if request.path == '/' else 'Web 接口')


@web.middleware
async def _api_error_middleware(request, handler):
    webhook_appid = ''
    if request.path == '/':
        if request.method != 'POST':
            return await handler(request)
        webhook_appid = request_appid(request)
        if not webhook_appid.strip():
            return await handler(request)
    elif request.path not in ('/health', '/ws/panel') and not request.path.startswith('/api/'):
        return await handler(request)
    with collect_api_errors() as seen:
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            _record_response_error(request, exc, seen)
            raise
        except Exception as exc:
            report_api_error(
                request.method, request.path, {'message': str(exc) or type(exc).__name__},
                appid=webhook_appid, status=500, module='Webhook' if webhook_appid else 'Web 接口',
            )
            raise
    _record_response_error(request, response, seen)
    return response


def _panel_hosts(host: str) -> list[str]:
    if host not in ('0.0.0.0', '::'):
        return [host]

    family = socket.AF_INET if host == '0.0.0.0' else socket.AF_INET6
    hosts = []
    try:
        for addresses in psutil.net_if_addrs().values():
            for address in addresses:
                if address.family == family:
                    ip = ip_address(address.address)
                    if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
                        hosts.append(address.address)
    except (OSError, psutil.Error):
        pass
    return hosts or ['127.0.0.1' if family == socket.AF_INET else '::1']


def _is_address_in_use(error: OSError) -> bool:
    return error.errno == errno.EADDRINUSE or getattr(error, 'winerror', None) == 10048


def _kill_port_listeners(port: int):
    """一次性杀掉监听指定端口的全部其他进程。"""
    listeners = []
    for process in psutil.process_iter():
        if process.pid == os.getpid():
            continue
        try:
            if any(
                conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port == port
                for conn in process.net_connections(kind='inet')
            ):
                listeners.append(process)
        except psutil.Error:
            pass

    killed = []
    for process in listeners:
        try:
            process.kill()
            killed.append(process.pid)
        except psutil.Error:
            pass
    if killed:
        log.warning(f'重启恢复: 已一次性杀掉端口 {port} 的占用进程 PID={killed}')
    return killed


class HttpServer:
    """管理 aiohttp HTTP 服务器生命周期"""

    def __init__(self, bot_manager, base_dir: str):
        self._bot_manager = bot_manager
        self._base_dir = base_dir
        self._panel_dist: str | None = None
        self._app: web.Application | None = None
        self._runner: AppRunner | None = None
        self._site: TCPSite | None = None
        self._sites: list[TCPSite] = []

    @property
    def app(self) -> web.Application:
        return cast(web.Application, self._app)

    def init_app(self) -> web.Application:
        """初始化 aiohttp Application (仅注册核心路由, Web 面板需在 bot_registry 就绪后调用 mount_web_panel)"""
        self._app = web.Application(
            client_max_size=20 * 1024 * 1024,
            middlewares=[_api_error_middleware],
            handler_args={'logger': _request_log},
        )
        assert self._app is not None
        self._app.router.add_post('/', self._bot_manager._handle_webhook)
        self._app.router.add_get('/health', self._bot_manager._handle_health)
        return self._app

    def mount_web_panel(self):
        """挂载 Web 面板 (路由 + 静态资源 + 鉴权), 需在 bot_registry 创建后调用以正确绑定 sender 回调"""
        try:
            from web.setup import setup_web
            self._panel_dist = setup_web(self._app, self._bot_manager, self._base_dir)
        except Exception as e:
            log.warning(f'Web 面板加载失败: {e}')

    async def start(self, bind_timeout: float = 30, retry_interval: float = 0.1):
        """启动 HTTP 服务器 (支持 IPv4/IPv6, host 可为字符串或列表)

        端口被占用时在 bind_timeout 内重试, 覆盖重启时旧进程/子进程尚未释放端口的窗口。
        """
        host = cfg.get('settings', 'server.host', '0.0.0.0')
        port = cfg.get('settings', 'server.port', 5200)

        self._runner = AppRunner(self.app)
        await self._runner.setup()

        hosts = host if isinstance(host, list) else [host]
        loop = asyncio.get_running_loop()
        deadline = loop.time() + bind_timeout
        retry = ExponentialBackoff(retry_interval if retry_interval > 0 else 0.1, maximum=1)
        pending = list(hosts)
        restart_recovery = os.environ.pop(RESTART_RECOVERY_ENV, '') == '1'
        while pending:
            failed: list = []
            address_in_use = False
            for h in pending:
                try:
                    site = TCPSite(self._runner, h, port, reuse_address=True)
                    await site.start()
                    self._sites.append(site)
                    log.info(f'HTTP 服务器已启动: http://{"[" + h + "]" if ":" in str(h) else h}:{port}')
                except OSError as e:
                    log.warning(f'绑定 {h}:{port} 失败: {e}')
                    failed.append(h)
                    address_in_use = address_in_use or _is_address_in_use(e)
            pending = failed

            if restart_recovery and address_in_use:
                log.warning(f'重启后端口 {port} 仍被占用，开始清理监听进程')
                try:
                    await asyncio.to_thread(_kill_port_listeners, port)
                except (psutil.Error, OSError) as e:
                    log.error(f'重启恢复: 清理端口 {port} 失败: {e}')

            remaining = deadline - loop.time()
            if not pending or remaining <= 0:
                break
            delay = min(remaining, retry.next_delay())
            log.info(f'等待端口释放, {delay}s 后重试绑定: {pending}:{port}')
            await asyncio.sleep(delay)

        if not self._sites:
            await self._runner.cleanup()
            self._runner = None
            raise RuntimeError(f'无法绑定任何地址 ({hosts}:{port})')

        # 兼容旧属性
        self._site = self._sites[0]

        if self._panel_dist:
            urls = []
            for address in self._runner.addresses:
                host, bound_port = address[:2]
                if len(address) == 4 and address[3] and '%' not in host:
                    host = f'{host}%{address[3]}'
                for panel_host in _panel_hosts(host):
                    authority = f'[{panel_host.replace("%", "%25")}]' if ':' in panel_host else panel_host
                    urls.append(f'http://{authority}:{bound_port}/web')
            logging.getLogger('ElainaBot.web').info(
                'Web 面板已挂载 (dist: %s) 访问地址: %s', self._panel_dist, ' '.join(dict.fromkeys(urls))
            )

    async def stop(self, timeout: float = 5):
        """关闭 HTTP 服务器: 先断开面板长连接, 再限时 cleanup"""
        try:
            from web.ws import get_broadcast

            get_broadcast().shutdown()
        except Exception as e:
            log.debug(f'关闭面板长连接失败: {e}')

        if self._sites:
            for site in self._sites:
                await site.stop()
            self._sites.clear()
        elif self._site:
            await self._site.stop()
        if self._runner:
            self._runner._shutdown_timeout = timeout
            await self._runner.cleanup()

        self._runner = None
        self._site = None
        log.info('HTTP 服务器已关闭')
