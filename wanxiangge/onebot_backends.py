# -*- coding: utf-8 -*-
"""OneBot 后端适配层。

业务代码只认 OneBot 11 的 HTTP/WS；SnowLuma、NapCat、手工配置都只是
「谁提供这组端点」的不同实现。把差异收在这里，runner / Tulpa / 关系网
不需要知道后面接的是哪套软件。

约定：
- manual   只认 config.ini 里的 url/token/ws_url/ws_token，不启动任何程序
- napcat   同样只认端点；能做的自动动作只有健康检查/提示，不猜 NapCat 的私有接口
- snowluma 保留旧行为和一键接管，作为回退
"""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

from .config import Config

BACKENDS = ('snowluma', 'napcat', 'manual')


def ws_from_http(url: str) -> str:
    """http(s)://host:port -> ws(s)://host:port+1。

    只用于旧 SnowLuma 配置的兼容回退；新配置应显式写 [onebot] ws_url。
    """
    text = (url or '').strip().rstrip('/')
    if not text:
        return ''
    parsed = urlsplit(text)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return ''
    scheme = 'wss' if parsed.scheme == 'https' else 'ws'
    port = parsed.port
    if port is not None:
        netloc = f'{parsed.hostname}:{port + 1}'
    else:
        netloc = parsed.hostname
    return urlunsplit((scheme, netloc, parsed.path or '', '', ''))


def endpoints(cfg: Config) -> dict:
    """当前配置对应的 OneBot 端点。

    ws_url 优先用显式值；只有没填且后端是 snowluma 时才退回 HTTP+1，
    避免 NapCat 的独立 WS 端口被写错。
    """
    ws_url = (cfg.onebot_ws_url or '').strip()
    if not ws_url and cfg.onebot_backend == 'snowluma':
        ws_url = ws_from_http(cfg.onebot_url)
    return {
        'url': (cfg.onebot_url or '').strip().rstrip('/'),
        'token': (cfg.onebot_token or '').strip(),
        'ws_url': ws_url.rstrip('/'),
        'ws_token': (cfg.onebot_ws_token or '').strip(),
        'backend': cfg.onebot_backend,
    }


def health(cfg: Config) -> bool:
    """直连 /get_login_info，判断端点是否可用。"""
    from . import startup
    ep = endpoints(cfg)
    return bool(ep['url'] and startup.onebot_alive(ep['url'], ep['token']))


class Backend:
    name = ''

    def __init__(self, cfg: Config):
        self.cfg = cfg

    def ensure_running(self, log=print) -> bool:
        return health(self.cfg)

    def login_hint(self) -> str:
        return '请在 OneBot 软件里登录 QQ 并开启 HTTP/WS'


class ManualBackend(Backend):
    name = 'manual'

    def ensure_running(self, log=print) -> bool:
        if health(self.cfg):
            return True
        log('手工 OneBot 模式：不会自动启动程序，请自行启动 OneBot 服务')
        return False

    def login_hint(self) -> str:
        return ('手工模式：请启动你的 OneBot 11 服务，并在 config.ini 填写 '
                'url / token / ws_url / ws_token')


class NapCatBackend(Backend):
    name = 'napcat'

    def ensure_running(self, log=print) -> bool:
        if health(self.cfg):
            return True
        log('NapCat 未连接：请在 NapCat WebUI 登录 QQ，并开启 OneBot HTTP/WS')
        return False

    def login_hint(self) -> str:
        return ('NapCat：打开 NapCat WebUI 扫码登录，确认 HTTP/WS 已开启，'
                '再把端口和 token 填进配置')


class SnowLumaBackend(Backend):
    name = 'snowluma'

    def ensure_running(self, log=print) -> bool:
        """旧后端：只负责把 SnowLuma 进程拉起来，账号接管仍走 takeover。"""
        if health(self.cfg):
            return True
        try:
            from . import snowluma_launcher as sl
            if sl.start(log=log) is None:
                return False
            return health(self.cfg)
        except Exception as exc:
            log(f'SnowLuma 启动失败：{type(exc).__name__}: {exc}')
            return False

    def login_hint(self) -> str:
        return 'SnowLuma：在 QQ 客户端扫码登录，再点控制台的一键配置/修复密码'


_CLASSES = {
    'manual': ManualBackend,
    'napcat': NapCatBackend,
    'snowluma': SnowLumaBackend,
}


def get_backend(cfg: Config) -> Backend:
    return _CLASSES.get(cfg.onebot_backend, SnowLumaBackend)(cfg)
