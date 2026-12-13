# -*- coding: utf-8 -*-
"""启动自检：把 Tulpa 和 OneBot（按 backend：SnowLuma / NapCat / manual）拉起来。

什么时候用
----------
- 桌面 bridge 启动时
- 万象阁控制台启动时
- runner 启动时（autochat.py 的 main）

为什么不直接调 startup.sync_account()
-------------------------------------
sync_account 是「一键同步」：还会接管 OneBot、写配置、拉群列表。
启动自检只做必要的事：进程不在就拉起来、env 不对就对齐。
接管和拉群放到同步里，免得每次开机都去动 SnowLuma、触发限流。

幂等：已经运行就不动；Tulpa env 已经对上就不重启。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from . import snowluma_launcher, startup, tulpa_launcher
from .config import Config, ConfigError

_LOCK = threading.Lock()


def ensure_instance(name: str, cfg_path: Path, log=print,
                    wait_onebot_seconds: int = 30) -> dict:
    """检查一个实例的 Tulpa / OneBot，不在就拉起来。返回报告。"""
    report: dict = {'name': name, 'tulpa': False, 'snowluma': False,
                    'onebot': False, 'takeover': False,
                    'restarted_tulpa': False, 'errors': []}
    try:
        cfg = Config(cfg_path)
    except (ConfigError, OSError) as exc:
        report['errors'].append(f'配置读不了：{exc}')
        log(f'[启动自检] {name}：{report["errors"][-1]}')
        return report

    def say(msg: str) -> None:
        log(f'[{name}] {msg}')

    # ---- Tulpa ----
    port = startup._port_of(cfg.tulpa_url)
    tdir_cfg = cfg.get('scope', 'tulpa_dir')
    try:
        report['tulpa'] = bool(tulpa_launcher.ensure(
            port=port, tdir=tdir_cfg or None, log=say))
    except Exception as exc:
        report['errors'].append(f'Tulpa 启动异常：{exc}')
        report['tulpa'] = False
    if not report['tulpa']:
        report['errors'].append(f'Tulpa {port} 拉不起来')

    # ---- OneBot / 后端 ----
    from . import onebot_backends as ob
    ep = ob.endpoints(cfg)
    backend = ob.get_backend(cfg)
    report['backend'] = backend.name
    if backend.name != 'snowluma':
        # Tulpa 的 managed SnowLuma 会覆盖外部 OneBot，提前提醒一句。
        say('使用外部 OneBot：如 Tulpa 仍启用 SnowLuma 托管，请先撤销托管')
    if backend.name != 'snowluma' and not ep['ws_url']:
        report['errors'].append(
            f'{backend.name} 后端缺少 [onebot] ws_url，Tulpa 收不到事件')
        say(f'{backend.name} 后端缺少 WS 地址（[onebot] ws_url）')
        onebot_ok = False
    else:
        onebot_ok = ob.health(cfg)
    if not onebot_ok and backend.name == 'snowluma':
        # 旧 SnowLuma：启动 WebUI + 接管账号。NapCat/manual 不走这段。
        try:
            tdir_sl = snowluma_launcher.snowluma_dir()
            sl_port = (snowluma_launcher.running_port(tdir_sl)
                       if tdir_sl else snowluma_launcher.DEFAULT_PORT)
            if not snowluma_launcher.webui_alive(sl_port):
                say(f'SnowLuma 未运行（端口 {sl_port}），启动…')
                proc = snowluma_launcher.start(tdir_sl, log=say)
                report['snowluma'] = proc is not None
            else:
                report['snowluma'] = True
            for _ in range(max(1, wait_onebot_seconds // 2)):
                if ob.health(cfg):
                    onebot_ok = True
                    break
                time.sleep(2)
        except Exception as exc:
            report['errors'].append(f'SnowLuma 启动异常：{exc}')

    # 端口通了但账号没加载时，SnowLuma 里不会有监听；用接管流程加载进程。
    # 只在 OneBot 确实不通时做，避免每次开机都登 WebUI 触发限流。
    if not onebot_ok and backend.name == 'snowluma' and cfg.account:
        try:
            from . import snowluma_takeover as snow
            say(f'OneBot 不通，尝试接管账号 {cfg.account} 加载进程…')
            snow.takeover(want_uin=cfg.account, log=say)
            report['takeover'] = True
            for _ in range(10):
                if ob.health(cfg):
                    onebot_ok = True
                    break
                time.sleep(2)
        except Exception as exc:
            report['errors'].append(f'接管 OneBot 失败：{exc}')
    elif not onebot_ok:
        say(f'{backend.name} 未连接：{backend.login_hint()}')

    report['onebot'] = onebot_ok
    if not onebot_ok:
        report['errors'].append(
            f'OneBot {ep["url"] or "（未填地址）"} 不通（后端 {backend.name}）')

    # ---- Tulpa .env 对齐（变了才重启） ----
    try:
        found = tulpa_launcher.tulpa_dir(tdir_cfg or None)
        if found is not None and ep['url'] and ep['token'] and (
                ep['ws_url'] or backend.name == 'snowluma'):
            ws_url = ep['ws_url']
            want = {
                'REPLY_ONEBOT_URL': ep['url'],
                'REPLY_ONEBOT_TOKEN': ep['token'],
                'REPLY_ONEBOT_WS_URL': ws_url,
                'REPLY_ONEBOT_WS_TOKEN': ep['ws_token'],
            }
            current = startup.read_env(found)
            if any(current.get(k) != v for k, v in want.items()):
                say('Tulpa 的 OneBot 配置对不上，写入并重启 Tulpa')
                startup.write_env(found, want)
                report['restarted_tulpa'] = bool(tulpa_launcher.restart(
                    port=port, tdir=str(found), log=say))
    except Exception as exc:
        report['errors'].append(f'对齐 Tulpa env 失败：{exc}')

    state = '就绪' if report['onebot'] and report['tulpa'] else '异常'
    say(f'自检{state}：Tulpa {"[OK]" if report["tulpa"] else "[X]"} · '
        f'OneBot {"[OK]" if report["onebot"] else "[X]"}'
        + (f' · {"; ".join(report["errors"])}' if report['errors'] else ''))
    return report


def ensure_all(instances: list[tuple[str, Path]], log=print) -> list[dict]:
    """按顺序检查多个实例。同一进程内串行，避免并发抢着启同一个进程。"""
    with _LOCK:
        reports = []
        for name, cfg_path in instances:
            try:
                reports.append(ensure_instance(name, cfg_path, log=log))
            except Exception as exc:          # 一个实例炸了不拖死别的
                log(f'[启动自检] {name} 异常：{type(exc).__name__}: {exc}')
                reports.append({'name': name, 'errors': [str(exc)],
                                'tulpa': False, 'onebot': False})
        return reports


def ensure_async(instances: list[tuple[str, Path]], log=print) -> None:
    """后台跑自检，不阻塞启动（控制台 / bridge 用）。"""
    def work() -> None:
        try:
            ensure_all(instances, log=log)
        except Exception as exc:
            log(f'[启动自检] 后台自检失败：{type(exc).__name__}: {exc}')

    threading.Thread(target=work, daemon=True,
                     name='startup-preflight').start()


def _ws_url(http_url: str) -> str:
    """http(s)://host:port → ws(s)://host:port+1（跟 startup 的约定一致）。"""
    text = (http_url or '').strip().rstrip('/')
    if text.startswith('https://'):
        base = 'wss://' + text[len('https://'):]
    elif text.startswith('http://'):
        base = 'ws://' + text[len('http://'):]
    else:
        return ''
    head, sep, tail = base.rpartition(':')
    if sep and tail.isdigit():
        return f'{head}:{int(tail) + 1}'
    return base
