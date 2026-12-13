# -*- coding: utf-8 -*-
"""启动时的全账号同步。

目标：打开控制台之后不用手动做任何准备。每次启动按顺序走一遍：

    ① 每个号的 Tulpa 起来
    ② 每个号接管自己的 OneBot，拿到端口和 token
    ③ 把拿到的写进实例配置 + 那个 Tulpa 的 .env
    ④ 核对 Tulpa 现在连的确实是这个号（不是另一个号）
    ⑤ 拉一遍群列表

为什么要写进 Tulpa 的 .env
--------------------------
Tulpa 连 OneBot 用的是它自己目录下的 .env，不是我们的 config.ini。
两边不同步就会出现「配置里写 3100、Tulpa 还在连 3000」——之前知镜
被绑到鉴镜身上就是这么来的。所以接管完必须把 .env 对齐，对齐了要
重启 Tulpa 才生效。

为什么每步都要核对账号
----------------------
一个 SnowLuma 可以同时接管好几个 QQ。接错号的代价不是"没连上"，
而是**知镜以鉴镜的身份说话**。所以 take_over 要带 want_uin，
群列表回来还要逐条看 conversation_id 的账号前缀。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from . import snowluma_takeover as snow
from . import tulpa_launcher
from .config import Config, ConfigError

DEFAULT_PORT = 7861


def _port_of(url: str, default: int = DEFAULT_PORT) -> int:
    try:
        return urlparse(url).port or default
    except Exception:
        return default


# ---------------------------------------------------------------------------
# .env
# ---------------------------------------------------------------------------

def read_env(tdir: Path) -> dict[str, str]:
    path = tdir / '.env'
    out: dict[str, str] = {}
    if not path.exists():
        return out
    try:
        for line in path.read_text('utf-8', 'replace').splitlines():
            if '=' not in line or line.strip().startswith('#'):
                continue
            k, v = line.split('=', 1)
            out[k.strip()] = v.strip().strip("'\"")
    except OSError:
        return {}
    return out


def write_env(tdir: Path, updates: dict[str, str]) -> bool:
    """把几个键写进 .env。有变化才写，返回是否改了。"""
    path = tdir / '.env'
    old = ''
    if path.exists():
        try:
            old = path.read_text('utf-8', 'replace')
        except OSError:
            old = ''

    lines = old.splitlines()
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        key = line.split('=')[0].strip() if '=' in line else ''
        if key in updates:
            out.append(f'{key}={updates[key]}')
            seen.add(key)
        else:
            out.append(line)
    for key, value in updates.items():
        if key not in seen:
            out.append(f'{key}={value}')
    new = '\n'.join(out).rstrip('\n') + '\n'

    if new == old:
        return False
    try:
        if path.exists():
            backup = path.parent / f'{path.name}.bak-{time.strftime("%Y%m%d-%H%M%S")}'
            backup.write_bytes(path.read_bytes())
        path.write_text(new, 'utf-8')
    except OSError:
        return False
    return True


# ---------------------------------------------------------------------------
# 实例配置（保留注释的逐行改）
# ---------------------------------------------------------------------------

def set_ini(path: Path, section: str, key: str, value: str) -> None:
    """改 config.ini 里的一个键，保留原文件注释和顺序。

    不用 configparser 写回：它会把注释全丢掉，用户手写的说明就没了。
    """
    try:
        text = path.read_text('utf-8')
    except OSError:
        return
    lines = text.splitlines()
    out: list[str] = []
    in_section = False
    done = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('[') and stripped.endswith(']'):
            if in_section and not done:
                out.append(f'{key} = {value}')     # 段尾没这个键，补一行
                done = True
            in_section = stripped[1:-1].strip() == section
            out.append(line)
            continue
        if in_section and not done:
            body = stripped.split('=', 1)[0].strip() if '=' in stripped else ''
            if body == key and not stripped.startswith((';', '#')):
                out.append(f'{key} = {value}')
                done = True
                continue
        out.append(line)
    if in_section and not done:
        out.append(f'{key} = {value}')
        done = True

    if not done:
        # 整份配置里没有这个段
        out.append('')
        out.append(f'[{section}]')
        out.append(f'{key} = {value}')

    try:
        path.write_text('\n'.join(out).rstrip('\n') + '\n', 'utf-8')
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Tulpa 接口
# ---------------------------------------------------------------------------

def live_groups(port: int, timeout: float = 8.0) -> tuple[list[dict], str]:
    try:
        with urllib.request.urlopen(
                f'http://127.0.0.1:{port}/api/mcp/live-groups',
                timeout=timeout) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        return (data.get('items') or []), ''
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode('utf-8', 'replace')
        try:
            detail = json.loads(raw).get('detail') or raw
        except Exception:
            detail = raw
        return [], str(detail)[:160]
    except Exception as exc:
        return [], f'{type(exc).__name__}: {exc}'


def check_groups(items: list[dict], account: str) -> str:
    """群列表是不是这个号的。返回错误说明，空串表示对上了。"""
    if not items:
        return '群列表是空的（这个号一个群都没有？）'
    wrong = sorted({str(i.get('conversation_id', '')).split(':')[0]
                    for i in items
                    if not str(i.get('conversation_id', '')).startswith(f'{account}:')})
    if wrong:
        return f'Tulpa 连的是 {", ".join(wrong)}，不是 {account}'
    return ''


# ---------------------------------------------------------------------------
# 单个账号
# ---------------------------------------------------------------------------

def onebot_alive(url: str, token: str) -> bool:
    """直连探一下 OneBot 的 HTTP 是否认这个 token。"""
    if not url:
        return False
    try:
        import urllib.request
        req = urllib.request.Request(
            url.rstrip('/') + '/get_login_info', data=b'{}', method='POST',
            headers={'Content-Type': 'application/json',
                     'Authorization': f'Bearer {token}'})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        return isinstance(data, dict) and (
            data.get('status') == 'ok' or data.get('retcode') == 0)
    except Exception:
        return False


def sync_account(name: str, cfg_path: Path, log=print) -> dict:
    """把一个账号从"什么都没起"带到"群列表能拉出来"。"""
    def say(msg: str, level: str = 'info') -> None:
        log(f'[{name}] {msg}', level)

    try:
        cfg = Config(cfg_path)
    except ConfigError as exc:
        return dict(name=name, ok=False, error=str(exc).splitlines()[0])

    account = cfg.account
    if not account:
        return dict(name=name, ok=False,
                    error='[scope] account 没填，不知道要接哪个号')

    port = _port_of(cfg.tulpa_url)
    tdir = cfg.get('scope', 'tulpa_dir')

    # ① Tulpa
    say(f'① Tulpa {port}')
    ok = tulpa_launcher.ensure(port=port, tdir=tdir or None,
                              log=lambda m: say(f'   {m}'))
    if not ok:
        return dict(name=name, ok=False, error=f'Tulpa {port} 起不来')

    # ② OneBot：按后端决定是否接管
    from . import onebot_backends as ob
    ep = ob.endpoints(cfg)
    backend = ob.get_backend(cfg)
    if backend.name == 'snowluma':
        # 旧 SnowLuma：接管要登 WebUI；密码被改/限流会失败。
        # 如果配置里现成 token 直连能通，就不必接管。
        say(f'② 接管 OneBot（{account}）')
        try:
            info = snow.takeover(want_uin=account,
                                 log=lambda m: say(f'   {m}'))
        except snow.TakeoverError as exc:
            if onebot_alive(ep['url'], ep['token']):
                say(f'   接管失败（{str(exc).splitlines()[0]}），'
                    f'但现有 OneBot 直连正常，跳过接管', 'warn')
                info = {'http_port': _port_of(ep['url']),
                        'http_token': ep['token'],
                        'ws_port': _port_of(ep['url']) + 1,
                        'ws_token': ep['ws_token']}
            else:
                return dict(name=name, ok=False, error=str(exc).splitlines()[0])
        except Exception as exc:
            if onebot_alive(ep['url'], ep['token']):
                say(f'   接管异常（{type(exc).__name__}: {exc}），'
                    f'但现有 OneBot 直连正常，跳过接管', 'warn')
                info = {'http_port': _port_of(ep['url']),
                        'http_token': ep['token'],
                        'ws_port': _port_of(ep['url']) + 1,
                        'ws_token': ep['ws_token']}
            else:
                return dict(name=name, ok=False,
                            error=f'接管失败：{type(exc).__name__}: {exc}')
        http_url = f"http://127.0.0.1:{info['http_port']}"
        ws_url = f"ws://127.0.0.1:{info['ws_port']}"
        http_token = str(info['http_token'])
        ws_token = str(info['ws_token'])
    else:
        # manual / napcat：不启动、不接管，只检查用户配置的端点。
        say(f'② 检查 OneBot（{backend.name}）')
        if not onebot_alive(ep['url'], ep['token']):
            return dict(name=name, ok=False,
                        error=f'{backend.login_hint()}')
        http_url = ep['url']
        ws_url = ep['ws_url']
        http_token = ep['token']
        ws_token = ep['ws_token']

    if not ws_url:
        return dict(name=name, ok=False,
                    error='[onebot] ws_url 没填（NapCat 的 WS 端口不一定等于 HTTP+1）')

    # ③ 写实例配置
    set_ini(cfg_path, 'onebot', 'url', http_url)
    set_ini(cfg_path, 'onebot', 'token', http_token)
    set_ini(cfg_path, 'onebot', 'ws_url', ws_url)
    set_ini(cfg_path, 'onebot', 'ws_token', ws_token)

    # ③b 对齐 Tulpa 的 .env
    found = tulpa_launcher.tulpa_dir(tdir or None)
    if found is None:
        say(f'   ! 找不到 Tulpa 目录（{tdir or "默认位置"}），.env 没法对齐', 'err')
    else:
        changed = write_env(found, {
            'REPLY_ONEBOT_URL': http_url,
            'REPLY_ONEBOT_TOKEN': http_token,
            'REPLY_ONEBOT_WS_URL': ws_url,
            'REPLY_ONEBOT_WS_TOKEN': ws_token,
        })
        if changed:
            say('③ Tulpa 的 OneBot 配置变了，重启 Tulpa')
            if not tulpa_launcher.restart(port=port, tdir=str(found),
                                          log=lambda m: say(f'   {m}')):
                return dict(name=name, ok=False, error=f'Tulpa {port} 重启失败')
        else:
            say('③ Tulpa 的 OneBot 配置已经对上')

    # ④ 核对 + ⑤ 群列表
    say('④ 核对连接并拉群列表')
    items: list[dict] = []
    err = ''
    for attempt in range(3):
        items, err = live_groups(port)
        if items or not err:
            break
        time.sleep(2.0 + attempt * 2)

    if err:
        return dict(name=name, ok=False, error=f'群列表取不到：{err}')

    problem = check_groups(items, account)
    if problem:
        return dict(name=name, ok=False, error=problem)

    say(f'[OK] 就绪：{account}，{len(items)} 个群')
    return dict(name=name, ok=True, account=account,
                groups=items, http_url=http_url, ws_url=ws_url)


def sync_all(instances: list[tuple[str, Path]], log=print) -> list[dict]:
    """按顺序同步所有账号。一个失败不影响后面的。"""
    reports: list[dict] = []
    for name, path in instances:
        try:
            reports.append(sync_account(name, path, log=log))
        except Exception as exc:           # 一个号炸了不该拖死整轮
            reports.append(dict(name=name, ok=False,
                                error=f'{type(exc).__name__}: {exc}'))
    return reports
