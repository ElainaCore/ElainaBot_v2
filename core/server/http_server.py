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


def _kill_port_listeners(port: int) -> list[int]:
    """仅在绑定冲突后强制结束监听该 TCP 端口的其他进程。"""

    def listening(conn):
        return conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port == port

    own_pid = os.getpid()
    pids = {
        conn.pid for conn in psutil.net_connections(kind='tcp')
        if conn.pid is not None and conn.pid > 0 and conn.pid != own_pid and listening(conn)
    }
    killed = []
    for pid in sorted(pids):
        try:
            process = psutil.Process(pid)
            # 枚举后进程可能退出、PID 被复用或监听已经关闭，操作前重新核实。
            if not any(listening(conn) for conn in process.net_connections(kind='tcp')):
                continue
            process.kill()
            killed.append(process)
        except psutil.NoSuchProcess:
            continue
        except (psutil.Error, OSError) as exc:
            log.error('无法强制结束端口 %s 的监听进程 PID=%s: %s', port, pid, exc)
    if not killed:
        return []
    # Windows 的强制终止是异步的。发出全部 kill 后只同步进程退出，避免与套接字回收竞争。
    gone, alive = psutil.wait_procs(killed, timeout=1)
    if alive:
        log.warning('端口 %s 的进程尚未退出 PID=%s', port, [p.pid for p in alive])
    terminated = sorted(p.pid for p in gone)
    if terminated:
        log.warning('已强制结束端口 %s 的监听进程 PID=%s', port, terminated)
    return terminated


class HttpServer:
    """管理 aiohttp HTTP 服务器生命周期"""

    def __init__(self, bot_manager, base_dir: str):
        self._bot_manager = bot_manager
        self._base_dir = base_dir
        self._panel_dist: str | None = None
        self._app: web.Application | None = None
        self._runner: AppRunner | None = None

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

    async def start(self):
        """启动 HTTP 服务器。首次绑定冲突时立即清理监听进程并重新绑定一次。"""
        host = cfg.get('settings', 'server.host', '0.0.0.0')
        port = int(cfg.get('settings', 'server.port', 5200))

        runner = AppRunner(self.app, shutdown_timeout=5)
        self._runner = runner
        hosts = host if isinstance(host, list) else [host]
        try:
            await runner.setup()
            await self._bind(runner, hosts, port)
        except BaseException:
            await runner.cleanup()
            self._runner = None
            raise

        if self._panel_dist:
            urls = []
            for address in runner.addresses:
                host, bound_port = address[:2]
                if len(address) == 4 and address[3] and '%' not in host:
                    host = f'{host}%{address[3]}'
                for panel_host in _panel_hosts(host):
                    authority = f'[{panel_host.replace("%", "%25")}]' if ':' in panel_host else panel_host
                    urls.append(f'http://{authority}:{bound_port}/web')
            logging.getLogger('ElainaBot.web').info(
                'Web 面板已挂载 (dist: %s) 访问地址: %s', self._panel_dist, ' '.join(dict.fromkeys(urls))
            )

    @staticmethod
    async def _bind(runner, hosts, port):
        """同一端口只清理一次，保留已成功绑定的站点。"""
        pending = list(dict.fromkeys(hosts))
        for attempt in range(2):
            busy = []
            for host in pending:
                # 使用 asyncio 的平台默认策略，避免 Windows 上共享已占用的监听端口。
                site = TCPSite(runner, host, port)
                try:
                    await site.start()
                except OSError as exc:
                    # aiohttp 在绑定 socket 之前就注册站点，失败的尝试也必须释放。
                    if site in runner.sites:
                        await site.stop()
                    if attempt == 0 and port and _is_address_in_use(exc):
                        busy.append(host)
                    else:
                        log.warning('绑定 %s:%s 失败: %s', host, port, exc)
                else:
                    log.info('HTTP 服务器已启动: %s', site.name)
            if not busy:
                break
            try:
                await asyncio.to_thread(_kill_port_listeners, port)
            except (psutil.Error, OSError) as exc:
                log.error('清理端口 %s 失败: %s', port, exc)
            pending = busy
        if not runner.sites:
            raise RuntimeError(f'无法绑定任何地址 ({hosts}:{port})')

    async def stop(self, timeout: float | None = None):
        """断开面板长连接，由 AppRunner 关闭全部站点。调用方可额外限制总等待时长。"""
        try:
            from web.ws import get_broadcast

            get_broadcast().shutdown()
        except Exception as e:
            log.debug(f'关闭面板长连接失败: {e}')

        if self._runner is not None:
            async with asyncio.timeout(timeout):
                await self._runner.cleanup()
            self._runner = None
        log.info('HTTP 服务器已关闭')
