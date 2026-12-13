# -*- coding: utf-8 -*-
"""一键配置某个账号的 OneBot。

为什么单独抽一个模块
-------------------
「一键接管 SnowLuma」原来写在 setup_gui.pyw 里，只能给当前正在编辑的那份
配置用，而且跟界面代码缠在一起。现在多个账号各有一份 config.ini，
需要一个**纯逻辑**的入口：给一个账号的配置路径，自动把 SnowLuma 的
HTTP/WS 端口和 token 配好并写回那份配置。

这个模块不 import tkinter / panel / console_web / setup_gui，
可以放心在命令行、启动脚本或界面线程之外调用。

端口由调用方传进来
-----------------
端口分配不在这里做（那是 accounts.py 的职责）。传 0 时照 SnowLuma 的
默认逻辑走：老账号查 PORT_MAP，新账号落到 DEFAULT_PORTS，可能跟别的
号冲突。所以传 0 会在返回的总结里明确提示「端口是默认值，如冲突请指定」。

用法
----
    from wanxiangge.onebot_setup import check, configure, configure_many

    print(check('知镜', Path('实例/知镜/config.ini')))
    result = configure('知镜', Path('实例/知镜/config.ini'),
                       http_port=3100, ws_port=3101)
    # result = {'ok': True, 'steps': [...],
    #           'onebot': {'url': 'http://127.0.0.1:3100',
    #                      'token': '...', 'ws_token': '...'},
    #           'msg': '已配置 <QQ号>：HTTP <端口> / WS <端口>'}
"""

from __future__ import annotations

import threading
from pathlib import Path

from . import snowluma_launcher as sl
from . import snowluma_takeover as tk
from . import startup
from .config import Config, ConfigError

__all__ = ['check', 'configure', 'configure_many']


def _first_line(text: str) -> str:
    """取异常消息的第一行。界面上显示整段 traceback 没人看。"""
    return (text or '').strip().splitlines()[0] if (text or '').strip() else ''


def _alive_brief(url: str, token: str, timeout: float = 2.0) -> bool:
    """快速探一下 OneBot HTTP 是否认这个 token。

    为什么不直接调 startup.onebot_alive：它内部固定 5 秒超时，
    而 check() 要求 2 秒内返回。这里放到后台线程里等一小会儿，
    拿到结果就用，拿不到就当没起来。用的是同一份探测逻辑，
    不会出现「check 说好、实际连不上」的口径差异。
    """
    if not url:
        return False
    box: dict[str, bool] = {}

    def work() -> None:
        try:
            box['ok'] = bool(startup.onebot_alive(url, token))
        except Exception:
            box['ok'] = False

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(timeout)
    return bool(box.get('ok', False))


# ---------------------------------------------------------------------------
# 只读检查
# ---------------------------------------------------------------------------

def check(name: str, cfg_path: Path) -> dict:
    """只读检查，不启动任何进程、不改配置。

    返回 {'account': 'QQ号', 'snowluma': bool, 'webui': bool, 'onebot': bool,
          'config_ok': bool, 'hint': '一句人话'}
    """
    cfg_path = Path(cfg_path)

    try:
        tdir = sl.snowluma_dir()
    except Exception:
        tdir = None

    try:
        cfg = Config(cfg_path)
    except Exception as exc:
        # 配置都读不出来，后面的检查没有意义。直接给一句人话。
        return {
            'account': '',
            'snowluma': tdir is not None,
            'webui': False,
            'onebot': False,
            'config_ok': False,
            'hint': _first_line(str(exc)) or '配置读不出来',
        }

    account = cfg.account
    backend = cfg.onebot_backend
    url = cfg.get('onebot', 'url')
    token = cfg.get('onebot', 'token')
    onebot = _alive_brief(url, token) if url else False

    if backend != 'snowluma':
        hint = (f'{account} 的 {backend} OneBot 已就绪'
                if onebot else
                f'{backend} 未连接：先在对应软件里登录并开启 HTTP/WS')
        return {
            'account': account,
            'backend': backend,
            'snowluma': False,
            'webui': False,
            'onebot': onebot,
            'config_ok': True,
            'hint': hint,
        }

    webui = False
    if tdir is not None:
        try:
            webui = bool(sl.webui_alive(sl.running_port(tdir)))
        except Exception:
            webui = False

    if not account:
        hint = '先在这份配置里填 QQ 号（[scope] account）'
    elif tdir is None:
        hint = '包里没有 snowluma 目录，重新解压或设 SNOWLUMA_DIR'
    elif not webui:
        hint = 'SnowLuma 没在运行，一键配置会自动启动它'
    elif not onebot:
        hint = 'OneBot 还没配好，点「一键配置」写端口和 token'
    else:
        hint = f'{account} 的 OneBot 已就绪'

    return {
        'account': account,
        'backend': backend,
        'snowluma': tdir is not None,
        'webui': webui,
        'onebot': onebot,
        'config_ok': True,
        'hint': hint,
    }


# ---------------------------------------------------------------------------
# 一键配置
# ---------------------------------------------------------------------------

def configure(name: str, cfg_path: Path, *, http_port: int = 0, ws_port: int = 0,
              log=print) -> dict:
    """一键配置这个账号的 OneBot。

    返回 {'ok': bool, 'steps': [{'step': str, 'ok': bool, 'msg': str}],
          'onebot': {'url','token','ws_token'} | None, 'msg': '总结一句'}

    任何一步失败都立即返回，steps 只包含走到的那几步。
    """
    cfg_path = Path(cfg_path)
    steps: list[dict] = []
    current = '读配置'

    def fail(msg: str) -> dict:
        steps.append({'step': current, 'ok': False, 'msg': msg})
        return {'ok': False, 'steps': steps, 'onebot': None, 'msg': msg}

    def done(msg: str = '') -> None:
        steps.append({'step': current, 'ok': True, 'msg': msg})

    try:
        # ① 读配置 ---------------------------------------------------------
        current = '读配置'
        try:
            cfg = Config(cfg_path)
        except (ConfigError, OSError, ValueError) as exc:
            return fail(_first_line(str(exc)) or '配置读不出来')
        except Exception as exc:                        # 配置格式坏掉等
            return fail(f'配置读不出来：{_first_line(str(exc))}')

        uin = cfg.account
        if not uin:
            return fail('先在这份配置里填 QQ 号（[scope] account）')
        done(f'账号 {uin}')

        if cfg.onebot_backend != 'snowluma':
            from . import onebot_backends
            current = '检查后端'
            ep = onebot_backends.endpoints(cfg)
            if not ep['url']:
                return fail('配置里没有 OneBot HTTP 地址')
            if onebot_backends.health(cfg):
                done(f'{cfg.onebot_backend} 已连接：{ep["url"]}')
                return {'ok': True, 'steps': steps,
                        'onebot': {'url': ep['url'], 'token': ep['token'],
                                   'ws_url': ep['ws_url'],
                                   'ws_token': ep['ws_token']},
                        'msg': f'{cfg.onebot_backend} 已连接'}
            return fail(f'{cfg.onebot_backend} 未连接：请在对应软件里登录，'
                        '并在配置里填好 url / token / ws_url / ws_token')

        # 端口：调用方没指定就自己分配一对连号端口。
        # 以前是交给 SnowLuma 的 DEFAULT_PORTS(3000/3001)，而那是鉴镜的
        # 端口——第二个新号起就会撞，所以改成跟加号逻辑用同一套分配。
        default_ports = False
        if not http_port:
            try:
                from wanxiangge import accounts
                http_port, ws_port = accounts.suggest_ports()
                log(f'没指定端口，自动分配 HTTP {http_port} / WS {ws_port}')
            except Exception as exc:
                # 分配不出来（清单损坏/端口全占）才退回 SnowLuma 默认值，
                # 并在总结里提醒可能撞端口。
                default_ports = True
                log(f'端口分配失败，交给 SnowLuma 默认值：{exc}')
        elif not ws_port:
            # WS 跟 HTTP 是两个独立节点，习惯上端口连号。
            ws_port = int(http_port) + 1

        # ② 找 SnowLuma ----------------------------------------------------
        current = '找 SnowLuma'
        try:
            tdir = sl.snowluma_dir()
        except Exception as exc:
            return fail(f'找 SnowLuma 目录出错：{_first_line(str(exc))}')
        if tdir is None:
            return fail('包里没有 snowluma 目录，重新解压或设 SNOWLUMA_DIR')
        done(str(tdir))

        # ③ 起 SnowLuma ----------------------------------------------------
        current = '起 SnowLuma'
        port = sl.running_port(tdir)
        if not sl.webui_alive(port):
            # 启动前先把密码播种好，免得它每次重启都随机生成。
            sl.ensure_webui_credentials(tdir)
            proc = sl.start(log=log)
            if not proc:
                return fail('SnowLuma 起不来，看 snowluma\\snowluma.log')
            # start() 可能因为端口被占而换端口，以 runtime.json 为准。
            port = sl.running_port(tdir)
            if not sl.webui_alive(port):
                return fail('SnowLuma 起不来，看 snowluma\\snowluma.log')
            done(f'已启动，WebUI 端口 {port}')
        else:
            done(f'已在运行，WebUI 端口 {port}')

        # ④ 密码 / 登录 ----------------------------------------------------
        current = '密码/登录'
        port = sl.running_port(tdir)
        if not sl.can_login(port):
            # 密码没改过的话，这里重置成已知密码后就能登了。
            sl.ensure_webui_credentials(tdir)
            if not sl.can_login(port):
                return fail('SnowLuma WebUI 登不上，先点「一键修复密码」')
        done('登录验证通过')

        # ⑤ 接管 -----------------------------------------------------------
        current = '接管'
        try:
            info = tk.takeover(want_uin=uin, http_port=http_port,
                               ws_port=ws_port, log=log)
        except tk.TakeoverError as exc:
            msg = str(exc).strip()
            # 没找到 QQ 进程 / 这个号没登录，是最常见的一种，给一句能照做的话。
            if '没找到' in msg or '进程' in msg:
                return fail('这个号还没登录 QQ，先在 QQ 客户端扫码登录，再点一次')
            return fail(msg or '接管失败')
        except Exception as exc:
            return fail(f'接管出错：{_first_line(str(exc))}')

        if not isinstance(info, dict):
            return fail('接管返回的数据不对，可能 SnowLuma 版本不匹配')
        done(f'接管到 {info.get("uin") or uin}')

        # ⑥ 写回配置 -------------------------------------------------------
        current = '写回配置'
        try:
            real_http = int(info['http_port'])
            real_ws = int(info['ws_port'])
            http_token = str(info['http_token'])
            ws_token = str(info['ws_token'])
            real_uin = str(info.get('uin') or uin)
        except (KeyError, TypeError, ValueError) as exc:
            return fail(f'接管返回的数据缺字段：{exc}')
        url = f'http://127.0.0.1:{real_http}'
        try:
            # 保留注释地逐键改，不要用 configparser 整份重写。
            startup.set_ini(cfg_path, 'onebot', 'url', url)
            startup.set_ini(cfg_path, 'onebot', 'token', http_token)
            startup.set_ini(cfg_path, 'onebot', 'ws_token', ws_token)
            startup.set_ini(cfg_path, 'scope', 'account', real_uin)
        except Exception as exc:
            return fail(f'写配置失败：{_first_line(str(exc))}')
        done(f'已写入 {cfg_path.name}')

        # ⑦ 验证 -----------------------------------------------------------
        current = '验证'
        try:
            alive = bool(startup.onebot_alive(url, http_token))
        except Exception:
            alive = False
        if not alive:
            return fail('配置已写入，但直连 OneBot 失败（端口没起或 token 不对）')
        done(f'直连 {url} 正常')

        summary = f'已配置 {real_uin}：HTTP {real_http} / WS {real_ws}'
        if default_ports:
            summary += '；端口是默认值，如冲突请指定'
        return {
            'ok': True,
            'steps': steps,
            'onebot': {'url': url, 'token': http_token, 'ws_token': ws_token},
            'msg': summary,
        }
    except Exception as exc:
        # 兜底：界面上永远不该看到 traceback。
        return fail(f'{current}出错：{_first_line(str(exc))}')


# ---------------------------------------------------------------------------
# 批量
# ---------------------------------------------------------------------------

def configure_many(items, *, limit: int = 3, log=print) -> list[dict]:
    """items = [(name, cfg_path), ...]，依次 configure，最多 limit 个。

    limit <= 0 视为 3。一个失败不影响后面的，每个账号前先打一行 [name] 日志。
    """
    try:
        cap = int(limit)
    except (TypeError, ValueError):
        cap = 3
    if cap <= 0:
        cap = 3

    results: list[dict] = []
    for item in items:
        if len(results) >= cap:
            break
        try:
            name, cfg_path = item
        except Exception:
            results.append({
                'ok': False, 'steps': [], 'onebot': None,
                'msg': '账号条目格式不对，应该是 (name, cfg_path)',
            })
            continue

        log(f'[{name}] 开始配置 OneBot…')
        try:
            results.append(configure(name, cfg_path, log=log))
        except Exception as exc:
            # configure 自己已经兜过底，这里只是最后一道保险。
            results.append({
                'ok': False, 'steps': [], 'onebot': None,
                'msg': f'[{name}] 配置出错：{_first_line(str(exc))}',
            })

    if not results:
        log('没有需要配置的账号')
    return results
