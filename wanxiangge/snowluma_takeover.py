# -*- coding: utf-8 -*-
"""一键接管 SnowLuma —— 用户只需要在 QQ 客户端扫码。

为什么需要这个
--------------
SnowLuma 的架构是「注入已经在运行的 QQ 客户端」，它自己不做扫码登录。
用户原来的操作是：

    打开 QQ 客户端扫码 → 回 SnowLuma 网页输密码 → 点「加载」
    → 去「网络」页手动开 HTTP/WS → 手填两个 token → 回来填配置

WebUI 界面上的每一步，其实都有对应的 HTTP 接口，只是没有导出成
明显的位置。这个模块把它们串起来，让用户只剩一件事：

    **在 QQ 客户端里扫一次码**

能自动的（都验证过接口存在）
--------------------------
    ✓ 启动 SnowLuma
    ✓ 免密登录 WebUI（POST /api/login，用预设密码换 token）
    ✓ 列出可加载的 QQ 进程（GET /api/processes）
    ✓ 加载进程（POST /api/processes/:pid/load）
    ✓ 等它认出 QQ 号（GET /api/qq-list）
    ✓ 写 HTTP/WS 配置（POST /api/config/:uin，支持热重载）
    ✓ 读回端口和 token

不能自动的
----------
    ✗ 扫码登录 QQ。SnowLuma 没有二维码接口，扫码只在 QQ 客户端里发生。
      这不是我们偷懒，是架构决定的。

用法
----
    from wanxiangge.snowluma_takeover import takeover
    result = takeover(log=print)
    # result = {'uin': '<QQ号>', 'http_port': <端口>,
    #           'http_token': '...', 'ws_port': 3101, 'ws_token': '...'}
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import snowluma_launcher as sl

# 接管时给 HTTP / WS 分配什么端口。
# 默认从通用端口开始；需要固定端口时由配置/调用方指定。
# 不再硬编码具体账号。
PORT_MAP = {}
DEFAULT_PORTS = (3000, 3001)


class TakeoverError(RuntimeError):
    """接管失败。消息直接给人看。"""


def _new_token() -> str:
    """生成一个 access token。

    SnowLuma 自己的 token 是 43 位的 urlsafe base64（32 字节），
    这里照同样的规格生成，免得它嫌弃长度或字符集。
    """
    import secrets
    return secrets.token_urlsafe(32)


# ---------------------------------------------------------------------------
# HTTP 小工具
# ---------------------------------------------------------------------------

def _api(base: str, method: str, path: str, body=None,
         token: str = '', timeout: float = 15.0):
    """调 SnowLuma 的 WebUI 接口。返回 (状态码, 解析后的 JSON 或 {}）。"""
    url = base.rstrip('/') + path
    data = json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header('Content-Type', 'application/json')
    if token:
        req.add_header('Authorization', f'Bearer {token}')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', 'replace')
            try:
                return resp.status, (json.loads(raw) if raw.strip() else {})
            except ValueError:
                return resp.status, {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode('utf-8', 'replace')
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {'message': raw[:200]}
    except Exception as e:
        return 0, {'message': str(e)}


def base_url(tdir: Path | None = None) -> str:
    port = sl.running_port(tdir)
    return f'http://{sl.DEFAULT_HOST}:{port}'


# ---------------------------------------------------------------------------
# 每一步
# ---------------------------------------------------------------------------

def login(tdir: Path | None = None, password: str = '',
          log=print) -> str:
    """登录 WebUI，拿一个 token。

    密码优先用 BOOTSTRAP_PASSWORD，不行再试文件里记的那个
    （用户改过密码的情况）。
    """
    base = base_url(tdir)
    candidates = [password or sl.BOOTSTRAP_PASSWORD]

    # 用户可能改过密码，试着从记录文件里读
    tdir = tdir or sl.snowluma_dir()
    if tdir:
        for name in ('WebUI登录.txt', 'webui-登录信息.txt'):
            p = tdir / name
            if p.exists():
                try:
                    for line in p.read_text('utf-8', 'replace').splitlines():
                        if '密码' in line and '=' in line:
                            v = line.split('=', 1)[1].strip()
                            if v and v not in candidates:
                                candidates.append(v)
                except OSError:
                    pass

    last = ''
    for pw in candidates:
        code, data = _api(base, 'POST', '/api/login', {'password': pw})
        if code == 200 and isinstance(data, dict) and data.get('token'):
            log('WebUI 登录成功')
            return data['token']
        last = (data.get('message') if isinstance(data, dict) else '') or f'HTTP {code}'
        log(f'  密码不对（{last}），换下一个')

    raise TakeoverError(
        '登录 SnowLuma 失败，密码对不上。\n'
        f'试过：{len(candidates)} 个。\n'
        '如果手动改过密码，删掉 snowluma\\config\\webui.json 再启动，'
        f'会按 {sl.BOOTSTRAP_PASSWORD} 重新生成。')


def list_processes(token: str, tdir: Path | None = None, log=print) -> list[dict]:
    """列出可以被接管的 QQ 进程。"""
    code, data = _api(base_url(tdir), 'GET', '/api/processes', token=token)
    if code != 200:
        msg = data.get('message') if isinstance(data, dict) else ''
        raise TakeoverError(f'列 QQ 进程失败（HTTP {code}）{msg}')
    rows = data.get('list') if isinstance(data, dict) else data
    return rows if isinstance(rows, list) else []


def _qq_process_count() -> int:
    """在系统层面数一下 QQ 进程有几个。

    只用来区分「QQ 没开」和「QQ 开着但 SnowLuma 看不到」。
    后者的典型原因是权限不对：SnowLuma 跑在低完整性级别，
    枚举不到普通权限的 QQ。这种情况光提示"请打开 QQ"没用。
    """
    try:
        import subprocess
        out = subprocess.run(
            ['tasklist', '/FI', 'IMAGENAME eq QQ.exe', '/NH'],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return sum(1 for line in out.stdout.splitlines()
                   if 'QQ.exe' in line.upper())
    except Exception:
        return 0


def pick_process(procs: list[dict], want_uin: str = '') -> dict:
    """挑一个要加载的进程。

    want_uin 非空时**只认这个号**，找不到就报错，绝不退而求其次。
    这里踩过：配置里写着一个号，但当时只有另一个号登录，
    于是挑中了鉴镜的进程，把知镜的 Tulpa 绑到了鉴镜的 OneBot 上——
    之后知镜的群列表全是鉴镜的群，勾选还把鉴镜的号写进了知镜配置。
    """
    if not procs:
        n = _qq_process_count()
        if n:
            raise TakeoverError(
                f'QQ 开着（{n} 个进程），但 SnowLuma 看不到它。\n\n'
                '这是权限问题：SnowLuma 跑在低完整性级别时，枚举不到\n'
                '普通权限的 QQ 进程。常见原因：\n'
                '  - SnowLuma 和 QQ 用了不同权限启动（一个管理员一个普通用户）\n'
                '  - snowluma\\ 目录被安全软件/沙箱限制了\n\n'
                '解决办法：把 SnowLuma 和 QQ 用同一种方式启动（都双击、\n'
                '都不开管理员）。如果目录受限，把 snowluma\\ 复制到一个\n'
                '普通目录，再设环境变量 SNOWLUMA_DIR 指过去。')
        raise TakeoverError(
            '没有检测到可以接管的 QQ 进程。\n\n'
            'SnowLuma 不能自己扫码登录——它是接管一个**已经登录**的 QQ 客户端。\n'
            '请先打开 QQ 并扫码登录，然后再点一次。')
    if want_uin:
        for p in procs:
            if str(p.get('uin') or '') == want_uin:
                return p
            acct = p.get('account') or {}
            if str(acct.get('uin') or '') == want_uin:
                return p
        logged = []
        for p in procs:
            u = process_uin(p)
            if u:
                logged.append(u)
        raise TakeoverError(
            f'{want_uin} 没有登录。\n\n'
            f'当前 QQ 里登录的是：{"、".join(logged) or "（认不出账号）"}\n'
            f'请先在 QQ 客户端里登录 {want_uin} 再点接管。')
    for p in procs:
        if p.get('uin') or (p.get('account') or {}).get('uin'):
            return p
    return procs[0]


def process_uin(proc: dict) -> str:
    """从进程条目里取 QQ 号。

    SnowLuma 有几种返回形态：顶层 uin、或者嵌套在 account 里。
    """
    uin = str(proc.get('uin') or '')
    if uin and uin != '0':
        return uin
    acct = proc.get('account') or {}
    uin = str(acct.get('uin') or '')
    return '' if uin == '0' else uin


def load_process(pid, token: str, tdir: Path | None = None,
                 log=print) -> dict:
    """让 SnowLuma 接管这个 QQ 进程。"""
    log(f'加载 QQ 进程 {pid}…')
    code, data = _api(base_url(tdir), 'POST', f'/api/processes/{pid}/load',
                      {}, token=token, timeout=60)
    if code != 200 or (isinstance(data, dict) and data.get('success') is False):
        msg = data.get('message') if isinstance(data, dict) else ''
        raise TakeoverError(f'加载失败（HTTP {code}）{msg}')
    return data if isinstance(data, dict) else {}


def wait_uin(token: str, tdir: Path | None = None,
             timeout: float = 40.0, want_uin: str = '',
             log=print) -> str:
    """等 SnowLuma 认出 QQ 号。

    want_uin 非空时，必须等到**这个号**出现，不能拿到列表第一个就返回。
    踩过：两个 QQ 同时在线时，加载了鉴镜的进程，但 qq-list 里知镜排在
    前面，结果配网络配到了知镜头上。
    """
    deadline = time.time() + timeout
    seen: list[str] = []
    while time.time() < deadline:
        code, data = _api(base_url(tdir), 'GET', '/api/qq-list', token=token)
        rows = data.get('list') if isinstance(data, dict) else []
        seen = []
        for row in (rows or []):
            if not isinstance(row, dict):
                continue
            uin = str(row.get('uin') or '')
            if not uin or uin == '0':
                continue
            seen.append(uin)
            if want_uin and uin != want_uin:
                continue
            nick = row.get('nickname') or ''
            log(f'认出账号 {uin} {nick}')
            return uin
        time.sleep(1.0)

    if want_uin:
        raise TakeoverError(
            f'加载了进程，但 {timeout:.0f} 秒内没认出指定的号 {want_uin}。\n'
            f'当前 SnowLuma 认得的是：{"、".join(seen) or "（一个都没有）"}\n'
            '确认这个号已经在 QQ 客户端里登录。')
    raise TakeoverError(
        f'加载了进程，但 {timeout:.0f} 秒内没认出 QQ 号。\n'
        '确认 QQ 已经登录（不是停在登录界面）。')


def apply_network(token: str, uin: str, http_port: int, ws_port: int,
                  http_token: str = '', ws_token: str = '',
                  tdir: Path | None = None, log=print) -> dict:
    """给这个号配 HTTP 和 WS 两个节点。

    读现有配置 → 改 networks → 写回去。SnowLuma 会热重载。

    token 规则：
      - 显式传了就用传的
      - 没传但原来有，保留原来的
      - 没传且原来是空的，**自动生成一个**

    为什么要自动生成：HTTP 和 WS 是**独立节点、独立 token**，
    让用户自己去 WebUI 里抄两个随机串，是这套流程里最容易出错的
    一步（内部版就踩过：把 HTTP 的 token 给 WS，报「认证被拒绝」）。
    既然我们有权限写配置，就没必要让用户手工抄。
    """
    base = base_url(tdir)
    code, data = _api(base, 'GET', f'/api/config/{uin}', token=token)
    cfg = data.get('config') if isinstance(data, dict) else None
    if code != 200 or not isinstance(cfg, dict):
        # 新号第一次配，可能还没有 onebot_{uin}.json。
        # 这时候给一个空骨架，后面按默认值填，不算失败。
        log(f'  读到配置失败（HTTP {code}），按新号处理')
        cfg = {}

    net = cfg.setdefault('networks', {})

    def _pick_token(given: str, existing: str) -> str:
        if given:
            return given
        if existing:
            return existing
        return _new_token()

    # HTTP 节点
    http = [n for n in (net.get('httpServers') or []) if isinstance(n, dict)]
    if http:
        http[0]['port'] = int(http_port)
        http[0]['enableWebSocket'] = False
        http[0]['accessToken'] = _pick_token(
            http_token, str(http[0].get('accessToken') or ''))
    else:
        http = [{'port': int(http_port),
                 'accessToken': _pick_token(http_token, ''),
                 'enableWebSocket': False}]
    net['httpServers'] = http

    # WS 节点。它跟 HTTP 是两个独立服务，token 必须分开生成，
    # 不能复用 HTTP 那个。
    ws = [n for n in (net.get('wsServers') or []) if isinstance(n, dict)]
    if ws:
        ws[0]['port'] = int(ws_port)
        ws[0].setdefault('role', 'Universal')
        ws[0]['accessToken'] = _pick_token(
            ws_token, str(ws[0].get('accessToken') or ''))
    else:
        ws = [{'port': int(ws_port),
               'accessToken': _pick_token(ws_token, ''),
               'role': 'Universal'}]
    net['wsServers'] = ws

    log(f'配网络：HTTP {http_port} + WS {ws_port}')
    code, res = _api(base, 'POST', f'/api/config/{uin}', cfg, token=token, timeout=30)
    if code != 200 or (isinstance(res, dict) and res.get('success') is False):
        msg = res.get('message') if isinstance(res, dict) else ''
        raise TakeoverError(f'写配置失败（HTTP {code}）{msg}')
    log((res.get('message') if isinstance(res, dict) else '') or '配置已写入')
    return cfg


def read_back(uin: str, config_dir: Path | None = None) -> dict:
    """从 onebot_{uin}.json 读回端口和 token。"""
    cdir = config_dir
    if cdir is None:
        cdir = (sl.snowluma_dir() or Path('.')) / 'config'
    path = cdir / f'onebot_{uin}.json'
    if not path.exists():
        raise TakeoverError(f'没找到 {path.name}，配置可能没落盘')
    data = json.loads(path.read_text('utf-8-sig'))
    net = data.get('networks') or {}
    http = (net.get('httpServers') or [{}])[0]
    ws = (net.get('wsServers') or [{}])[0]
    return {
        'uin': uin,
        'http_port': int(http.get('port') or 0),
        'http_token': str(http.get('accessToken') or ''),
        'ws_port': int(ws.get('port') or 0),
        'ws_token': str(ws.get('accessToken') or ''),
    }


# ---------------------------------------------------------------------------
# 一步到位
# ---------------------------------------------------------------------------

def takeover(want_uin: str = '', http_port: int = 0, ws_port: int = 0,
             log=print) -> dict:
    """从零接管到可用。用户只需要事先在 QQ 客户端里扫码登录好。

    返回值就是 setup_gui 要往里填的东西。
    """
    tdir = sl.snowluma_dir()
    if tdir is None:
        raise TakeoverError('包里没有 snowluma 目录')

    # ① 确保进程在跑
    if not sl.webui_alive(sl.running_port(tdir)):
        log('启动 SnowLuma…')
        if not sl.start(log=log):
            raise TakeoverError('SnowLuma 起不来，看 snowluma\\snowluma.log')

    # ② 登录
    token = login(tdir, log=log)

    # ③ 找进程并加载
    procs = list_processes(token, tdir, log=log)
    log(f'发现 {len(procs)} 个 QQ 进程')
    proc = pick_process(procs, want_uin)
    pid = proc.get('pid')
    # 这个进程本来就认得出账号的话，用它；否则等加载后再认
    expect = process_uin(proc) or want_uin
    if pid:
        load_process(pid, token, tdir, log=log)

    # ④ 等认出账号
    uin = wait_uin(token, tdir, want_uin=expect, log=log)

    # ⑤ 定端口：优先用户指定，其次按账号查表
    if not http_port:
        http_port, default_ws = PORT_MAP.get(uin, DEFAULT_PORTS)
        ws_port = ws_port or default_ws
    elif not ws_port:
        ws_port = http_port + 1

    # ⑥ 配网络
    apply_network(token, uin, http_port, ws_port, tdir=tdir, log=log)

    # ⑦ 读回
    time.sleep(1.0)
    result = read_back(uin, tdir / 'config')
    log(f'完成：{uin}  HTTP {result["http_port"]}  WS {result["ws_port"]}')
    return result
