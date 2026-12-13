# -*- coding: utf-8 -*-
"""万象阁 · 明镜台 「alphaV0.2.0」：pywebview 窗口 + Python 桥接层。

为什么单独开一个入口
--------------------
旧面板 panel.pyw 是 Tkinter 写的，界面代码和业务代码搅在一起（2200 行）。
这里不改它，先把「新界面 + 老后端」跑通：网页负责好看，Python 负责
起进程、读写配置、调 Tulpa、接管 OneBot 这些脏活。

界面文件在 ui/ 下（index.html / style.css / app.js），双击 console_web.py
或 启动万象阁控制台.bat 打开。

桥接接口（JS 侧 window.pywebview.api.xxx）
------------------------------------------
    boot()                      一次性拿全部状态
    start(name) / stop(name)    起停 runner
    refresh_groups(name)        用临时连接拉群列表
    save_groups(name, ids)      存群 + 重建授权
    save_context(...)           上下文来源/注入条数
    save_behavior(...)          模式/试运行/等待/私聊
    save_persona(...)           人格/规则
    sync(name)                  启动同步（Tulpa→OneBot→核对→群列表）
    get_logs(name, offset)      增量取日志
    clear_logs(name)
    instruction(name, text)     投递一条控制台指令
    open_knowledge(name)        打开知识库目录
    open_config(name)           打开修改配置（setup_gui --config）
    quit()                      退出
"""

from __future__ import annotations

import configparser
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path

HERE = Path(__file__).resolve().parent
UI_DIR = HERE / 'ui'
sys.path.insert(0, str(HERE))

MAX_LOG = 4000


class NapcatCaptchaRequired(RuntimeError):
    """NapCat 密码登录需要人工完成验证码/新设备验证。"""

    def __init__(self, url: str = '', kind: str = 'captcha'):
        self.url = url
        self.kind = kind
        super().__init__('需要完成 QQ 验证')


# ---------------------------------------------------------------------------
# 复用旧面板里的模块级 helper（它们是纯函数，不碰 Tk）
# ---------------------------------------------------------------------------
def _load_panel():
    spec = importlib.util.spec_from_file_location('panel_helpers', HERE / 'panel.pyw')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)          # 只定义，不会跑 main()
    return mod


PANEL = _load_panel()
read_config = PANEL.read_config
update_config = PANEL.update_config
list_instances = PANEL.list_instances
CONFIG = PANEL.CONFIG
RUNNER = PANEL.RUNNER
VOICE_CONFIG = HERE.parent / 'voice' / 'config.ini'
BRIDGE_SCRIPT = HERE / 'mqtt_bridge.py'
BRIDGE_MUTEX = 'wanxiangge-mqtt-bridge'


def _bridge_mutex_handle():
    import ctypes
    try:
        return ctypes.windll.kernel32.OpenMutexW(0x00100000, False, BRIDGE_MUTEX)
    except Exception:
        return 0


def bridge_running() -> bool:
    """Bridge 是否在跑（命名互斥体存在就是活着）。"""
    import ctypes
    handle = _bridge_mutex_handle()
    if handle:
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    return False


def _request_json(url: str, method: str = 'GET', body=None,
                  headers: dict | None = None, timeout: float = 20.0):
    """请求一个 JSON 接口，返回 (status, data)；HTTP 错误也把 body 返回来。"""
    data = json.dumps(body).encode('utf-8') if body is not None else None
    hdr = {'Content-Type': 'application/json'}
    hdr.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=hdr)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', 'replace')
            try:
                return resp.status, json.loads(raw)
            except ValueError:
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode('utf-8', 'replace')
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw
    except urllib.error.URLError as exc:
        raise RuntimeError(f'连不上：{exc.reason}') from None


def _cfg_path(name: str) -> Path:
    return dict(PANEL.list_instances()).get(name, CONFIG)


def _persona_dirs(cfg_path: Path) -> list[Path]:
    out = [cfg_path.parent / 'personas']
    if out[0] != HERE / 'personas':
        out.append(HERE / 'personas')
    return [d for d in out if d.is_dir()]


def _list_personas(cfg_path: Path) -> list[str]:
    names: list[str] = []
    for d in _persona_dirs(cfg_path):
        for p in sorted(d.glob('*.md')):
            if p.name not in names:
                names.append(p.name)
    return names


def _list_agents(cfg_path: Path) -> list[str]:
    names: list[str] = []
    for d in _persona_dirs(cfg_path):
        for p in sorted(d.glob('AGENTS*.md')):
            if p.name not in names:
                names.append(p.name)
    return names


# ---------------------------------------------------------------------------
# Tulpa 桌面接口（跟 panel.pyw 同一套约定）
# ---------------------------------------------------------------------------
def tulpa_api(base: str, method: str, path: str, body=None,
              write: bool = False, timeout: float = 25):
    headers = {'Content-Type': 'application/json'}
    if write:
        headers['x-chatweave-ui'] = '1'
    data = json.dumps(body).encode('utf-8') if body is not None else None
    req = urllib.request.Request(f'{base}{path}', data=data,
                                 method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8')
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode('utf-8', 'replace')
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw
    except Exception as exc:
        return 0, {'error': f'{type(exc).__name__}: {exc}'}


def build_connection(base: str, conversations: list[str] | None):
    """建 MCP 连接。conversations=None 表示全量（探针用）。"""
    body = {
        'name': 'wanxiangge' if conversations else 'wanxiangge-probe',
        'platforms': ['qq'],
        'chat': True,
        'send': True,
        'chat_images': True,
    }
    if conversations:
        body['conversations'] = [['qq', cid] for cid in conversations]
    else:
        body['all_conversations'] = True
    code, data = tulpa_api(base, 'POST', '/api/mcp/connections', body, write=True)
    if code != 200 or not isinstance(data, dict) or not data.get('token'):
        if code == 0:
            detail = data.get('error') if isinstance(data, dict) else data
            raise RuntimeError(f'连不上 Tulpa（{base}）：{detail}')
        detail = data.get('detail') if isinstance(data, dict) else str(data)
        raise RuntimeError(f'建连接失败（HTTP {code}）：{detail}')
    return data


def revoke_connection(base: str, gid: str) -> None:
    tulpa_api(base, 'POST', f'/api/mcp/connections/{gid}/revoke', {}, write=True)


def mcp_url(base: str) -> str:
    code, st = tulpa_api(base, 'GET', '/api/mcp')
    url = st.get('url') if isinstance(st, dict) else ''
    if not url:
        raise RuntimeError('Tulpa 没返回 MCP 地址')
    return url


# ---------------------------------------------------------------------------
# 桥接对象
# ---------------------------------------------------------------------------
class Bridge:
    def __init__(self, auto_bring_up: bool = True):
        # 以前还有个 auto_preflight 参数，名字看着像「关掉启动预检」，实际
        # 全项目没有任何一处读它——真正做预检的是 bring_up()。已删掉，
        # 免得看代码的人以为传 False 能跳过自检。
        self.auto_bring_up = auto_bring_up
        self._brought_up = False
        self.lock = threading.Lock()
        self.instances: list[tuple[str, Path]] = list_instances()
        self.current = self.instances[0][0] if self.instances else '默认'
        self.procs: dict[str, subprocess.Popen] = {}
        self.logs: dict[str, deque] = {}
        self.exit_code: dict[str, int] = {}
        self.groups: dict[str, list[dict]] = {}
        self._admin_cache: dict[tuple, tuple] = {}
        self._chat_workers: dict[str, object] = {}
        self._chat_lock = threading.Lock()
        self._napcat_verify: dict[str, dict] = {}
        self.auto_restart = False

    # ---------------- 小工具 ----------------
    def _buf(self, name: str) -> deque:
        return self.logs.setdefault(name, deque(maxlen=MAX_LOG))

    def _log(self, name: str, text: str, tag: str = '',
             group: str = '') -> None:
        line = dict(t=time.strftime('%H:%M:%S'), text=str(text), tag=tag,
                    group=group)
        with self.lock:
            self._buf(name).append(line)

    def _running(self, name: str) -> bool:
        p = self.procs.get(name)
        return bool(p and p.poll() is None)

    def _cfg(self, name: str) -> dict:
        return read_config(_cfg_path(name))

    # ---------------- 状态 ----------------
    def boot(self):
        self.instances = list_instances()
        if self.current not in dict(self.instances):
            self.current = self.instances[0][0] if self.instances else '默认'
        if self.auto_bring_up and self.instances and not self._brought_up:
            self._brought_up = True
            self.bring_up(self.current)
        return self.state()

    def bring_up(self, name: str | None = None):
        """拉起：Bridge 进程 + Tulpa + OneBot。后台执行，界面不卡。"""
        name = name or self.current

        def work() -> None:
            self._log(name, '[控制台] 拉起服务：Tulpa / OneBot / Bridge…', 'dim')
            # 控制台启动时先把各实例的 NapCat/QQ 拉起来；否则后面的
            # OneBot 自检只会看到“未连接”，用户还得手动开 NapCat。
            targets = self._auto_targets()
            for target_name, target_path in targets:
                try:
                    from wanxiangge.config import Config
                    from wanxiangge.napcat_autostart import ensure_napcat
                    tcfg = Config(target_path)
                    if tcfg.onebot_backend == 'napcat':
                        self._log(target_name,
                                  '[控制台] 检查并拉起 NapCat…', 'dim')
                        ensure_napcat(
                            tcfg,
                            log=lambda m, n=target_name: self._log(n, m, 'dim'))
                        self._capture_napcat_captcha(target_name, tcfg)
                except Exception as exc:
                    self._log(target_name,
                              f'[控制台] NapCat 自动拉起失败：{exc}', 'err')
            if bridge_running():
                self._log(name, '[控制台] Bridge 已在运行', 'dim')
            else:
                try:
                    self._start_bridge()
                    self._log(name, '[控制台] Bridge 已启动', 'dim')
                except Exception as exc:
                    self._log(name, f'[控制台] Bridge 启动失败：{exc}', 'err')
            # Bridge 自己启动时会做一遍自检；等它起来，避免两边重复拉起。
            for _ in range(10):
                if bridge_running():
                    break
                time.sleep(1)
            if bridge_running():
                self._log(name, '[控制台] 自检交给 Bridge 进程', 'dim')
                self._auto_refresh_groups(name)
                return
            # Bridge 没起来才由控制台兜底
            try:
                from wanxiangge.preflight import ensure_all
                targets = self._auto_targets()
                reports = ensure_all(targets,
                                     log=lambda m: self._log(name, m, 'dim'))
                ok = sum(1 for r in reports if r.get('tulpa') and r.get('onebot'))
                self._log(name, f'[控制台] 服务自检完成：{ok}/{len(reports)} 就绪', 'dim')
            except Exception as exc:
                self._log(name, f'[控制台] 服务自检失败：{exc}', 'err')
            self._auto_refresh_groups(name)

        threading.Thread(target=work, daemon=True,
                         name='console-bring-up').start()
        return {'ok': True, 'bridge': bridge_running()}

    def _auto_targets(self) -> list[tuple[str, Path]]:
        """「自动」流程处理哪些账号：启用的、且不超过 start_max 个。

        上限来自 `实例\\accounts.ini` 的 `[auto] start_max`。一个号一套
        Tulpa + OneBot，账号多了同时拉起既慢又吃内存；超出的账号只是
        不自动处理，界面上照样显示，手动点启动不受影响。
        """
        try:
            from wanxiangge import accounts
            items, st = accounts.load(HERE)
            by_name = {a.name: a for a in items}
            cap = max(0, int(st.start_max))
        except Exception:
            return list(self.instances)
        out: list[tuple[str, Path]] = []
        for n, p in self.instances:
            acc = by_name.get(n)
            if acc is not None:
                if not acc.enabled:
                    continue
                if len(out) >= cap:
                    continue
            out.append((n, p))
        return out

    def _capture_napcat_captcha(self, name: str, cfg) -> None:
        """自动启动失败后检查是否卡在验证码，给前端弹窗用。"""
        if name in getattr(self, '_napcat_verify', {}):
            return
        try:
            target = Path(str(cfg.get('onebot', 'napcat_dir', '') or
                              r'C:\TulpaMCP\NapCat'))
            webui = str(cfg.get('onebot', 'napcat_webui', '') or '').rstrip('/')
            if not webui or not self._wait_napcat_webui(webui, seconds=1):
                return
            cred = self._napcat_webui_credential(target, webui)
            from wanxiangge.napcat_autostart import _password_md5
            md5 = _password_md5(
                str(cfg.get('onebot', 'napcat_quick_password_md5', '') or ''),
                str(cfg.get('onebot', 'napcat_quick_password', '') or ''))
            try:
                self._napcat_quick_login(webui, cred, cfg.account, md5)
            except NapcatCaptchaRequired as exc:
                self._napcat_verify[name] = {
                    'need_captcha': True,
                    'captcha_kind': exc.kind,
                    'captcha_url': exc.url,
                    'webui': webui,
                }
                self._log(name, '[控制台] 检测到 QQ 验证码，等待人工验证',
                          'err')
        except Exception:
            pass

    def _auto_refresh_groups(self, name: str) -> None:
        """启动后自动刷新群列表（每个实例一次）。

        新群/退群只在 Tulpa 那边变，控制台这边不刷就一直是旧列表，
        点「从 Tulpa 刷新」才更新——每次启动自动刷一遍省得漏。
        """
        if not self.instances:
            return
        self._log(name, '[控制台] 自动刷新群列表…', 'dim')
        total = 0
        for inst, _path in self._auto_targets():
            verify = getattr(self, '_napcat_verify', {}).get(inst)
            if verify and verify.get('need_captcha'):
                self._log(name, f'[控制台] {inst} 正在等待 QQ 验证，'
                                '暂停自动连接/重试', 'dim')
                continue
            try:
                result = self.refresh_groups(inst)
                if result.get('ok'):
                    total += len(result.get('groups') or [])
                else:
                    self._log(name, f'[控制台] {inst} 群列表刷新失败：'
                                    f'{result.get("msg") or "未知原因"}', 'dim')
            except Exception as exc:
                self._log(name, f'[控制台] {inst} 群列表刷新异常：{exc}', 'dim')
        self._log(name, f'[控制台] 群列表刷新完成（共 {total} 个群）', 'dim')

    def _start_bridge(self) -> None:
        py = Path(sys.executable)
        if py.name.lower() == 'python.exe':
            pyw = py.with_name('pythonw.exe')
            if pyw.exists():
                py = pyw
        subprocess.Popen(
            [str(py), str(BRIDGE_SCRIPT)],
            cwd=str(HERE),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            close_fds=True)

    def _make_plugin_loader(self, name: str):
        from wanxiangge.config import Config
        from wanxiangge.plugin_loader import PluginLoader
        cache = getattr(self, '_plugin_loaders', None)
        if cache is None:
            cache = self._plugin_loaders = {}
            self._plugin_loaders_lock = threading.Lock()
        with self._plugin_loaders_lock:
            loader = cache.get(name)
            if loader is not None:
                return loader
            cfg = Config(_cfg_path(name))
            loader = PluginLoader(
                [HERE / 'plugins'],
                cfg.data_dir(), account=cfg.account,
                log=lambda m: self._log(name, m, 'dim'),
                services={'config': cfg}, require_ui=True)
            cache[name] = loader
            return loader

    def _ready_plugin_loader(self, name: str):
        loader = self._make_plugin_loader(name)
        if not getattr(loader, '_loaded_once', False):
            loader.load_all()
        return loader

    def _plugin_runtime(self, name: str) -> dict:
        try:
            from wanxiangge.config import Config
            path = Config(_cfg_path(name)).data_dir() / 'plugins' / 'plugin-runtime.json'
            return json.loads(path.read_text('utf-8-sig'))
        except Exception:
            return {}

    def plugin_ui(self, name: str):
        """控制台 UI 扩展：面板 + 声明式按钮。"""
        name = name or self.current
        try:
            loader = self._ready_plugin_loader(name)
            panels = loader.panels() + loader.ui_panels()
            buttons = loader.ui_buttons()
            widgets = loader.ui_widgets()
            tabs = loader.ui_tabs()
            theme = loader.ui_theme()
            return {'ok': True, 'panels': panels, 'buttons': buttons,
                    'widgets': widgets, 'tabs': tabs, 'theme': theme,
                    'plugins': loader.all_info(),
                    'runtime': self._plugin_runtime(name)}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    def plugin_action(self, name: str, plugin_id: str, action: str,
                      args: dict | None = None, confirmed: bool = False):
        name = name or self.current
        try:
            from wanxiangge.plugin_loader import PluginConfirmRequired
            loader = self._ready_plugin_loader(name)
            result = loader.invoke_action(str(plugin_id), str(action),
                                          args or {}, bool(confirmed))
            return {'ok': True, 'result': result}
        except PluginConfirmRequired as exc:
            return {'ok': False, 'need_confirm': True, 'msg': str(exc)}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    def plugin_state(self, name: str):
        """返回插件列表、启用状态、配置和 config_schema。"""
        name = name or self.current
        try:
            loader = self._ready_plugin_loader(name)
            return {'ok': True, 'plugins': loader.all_info(),
                    'runtime': self._plugin_runtime(name)}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    def plugin_save_config(self, name: str, plugin_id: str, config: dict):
        name = name or self.current
        if not isinstance(config, dict):
            return {'ok': False, 'msg': 'config 必须是对象'}
        try:
            loader = self._ready_plugin_loader(name)
            record = loader.save_config(str(plugin_id), config)
            return {'ok': True, 'status': record.status,
                    'plugins': loader.all_info()}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    def state(self, name: str | None = None):
        # 每次都重读账号清单：在配置界面加了号，前端 5 秒一轮的轮询就能
        # 看到，不用重开控制台。读一个 ini 而已，不值得为它做缓存。
        self.instances = list_instances()
        table = dict(self.instances)
        if name and name not in table:
            name = None            # 传了个已经被删掉的名字：退回当前号
        name = name or self.current
        if name not in table:
            name = self.instances[0][0] if self.instances else '默认'
            self.current = name
        items = []
        for n, p in self.instances:
            cfg = read_config(p)
            scope = cfg.get('scope', {})
            items.append({
                'name': n,
                'account': scope.get('account', ''),
                'running': self._running(n),
                'groups_selected': [g for g in
                                    cfg.get('behavior', {}).get('groups', '').split(',')
                                    if g.strip()],
            })
        cfg = self._cfg(name)
        scope = cfg.get('scope', {})
        behavior = cfg.get('behavior', {})
        context = cfg.get('context', {})
        llm = cfg.get('llm', {})
        webc = cfg.get('web', {})
        safety = cfg.get('safety', {})
        selected = [g.strip() for g in behavior.get('groups', '').split(',') if g.strip()]
        if name not in self.groups:
            self.groups[name] = [
                {'id': g, 'name': g} for g in selected]
        return {
            'current': name,
            'instances': items,
            'groups': self.groups.get(name, []),
            'selected': selected,
            'config': {
                'account': scope.get('account', ''),
                'context_source': context.get('source', 'both'),
                'context_messages': context.get('context_messages', '12'),
                'summary_attach': context.get('summary_attach', '10'),
                'compress_threshold': context.get('compress_threshold', '30'),
                'persona': behavior.get('persona', ''),
                'agents': behavior.get('agents', 'AGENTS.md'),
                'mode': behavior.get('mode', 'natural'),
                'wait_seconds': behavior.get('wait_seconds', '15'),
                'friends': behavior.get('friends', ''),
                'owner_qq': behavior.get('owner_qq', ''),
                'onebot_backend': cfg.get('onebot', {}).get('backend', 'napcat'),
                'onebot_ws_url': cfg.get('onebot', {}).get('ws_url', ''),
                'dry_run': safety.get('dry_run', 'false'),
                'daily_cap': safety.get('daily_cap', '300'),
                'reasoning': llm.get('reasoning_effort', 'off'),
                'reasoning_instruction':
                    llm.get('reasoning_effort_instruction', '')
                    or llm.get('reasoning_effort', 'off'),
                'vision': llm.get('vision', 'false'),
                'web_mode': webc.get('mode', 'fallback') if webc.get('enabled') == 'true' else 'off',
            },
            'bridge_running': bridge_running(),
            'napcat_verify': self._napcat_verify.get(name),
            'personas': _list_personas(_cfg_path(name)),
            'agents': _list_agents(_cfg_path(name)),
            'auto_restart': bool(self.auto_restart),
            'logs_count': len(self.logs.get(name, ())),
            'log_groups': sorted(
                {f'群 {g}' for g in selected}
                | {line.get('group') for line in self.logs.get(name, ())
                   if line.get('group')}),
        }

    # ---------------- 日志 ----------------
    def get_logs(self, name: str, offset: int = 0):
        with self.lock:
            buf = list(self._buf(name))
        return {'lines': buf[offset:], 'offset': len(buf)}

    def clear_logs(self, name: str):
        with self.lock:
            self._buf(name).clear()
        return {'ok': True}

    # ---------------- 进程 ----------------
    def start(self, name: str):
        name = name or self.current
        if self._running(name):
            return {'ok': False, 'msg': '已经在运行'}
        cfg_path = _cfg_path(name)
        if not cfg_path.is_file():
            return {'ok': False, 'msg': f'没有这份配置：{cfg_path}'}
        env = dict(os.environ)
        env['PYTHONIOENCODING'] = 'utf-8'
        env['PYTHONUTF8'] = '1'
        cmd = [sys.executable, '-u', str(RUNNER)]
        if cfg_path != CONFIG:
            cmd += ['--config', str(cfg_path)]
        self._log(name, '[控制台] 启动进程…', 'dim')
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(HERE), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, env=env, text=True,
                encoding='utf-8', errors='replace',
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except OSError as exc:
            self._log(name, f'[控制台] 启动失败：{exc}', 'err')
            return {'ok': False, 'msg': str(exc)}
        self.procs[name] = proc
        self._log(name, f'[控制台] PID {proc.pid}', 'dim')
        threading.Thread(target=self._pump, args=(name, proc), daemon=True).start()
        return {'ok': True, 'state': self.state(name)}

    def _pump(self, name: str, proc: subprocess.Popen) -> None:
        for line in proc.stdout or []:
            text = line.rstrip()
            tag = ''
            if '已发' in text:
                tag = 'sent'
            elif '试运行' in text or '[只读]' in text:
                tag = 'dry'
            elif '失败' in text or '错误' in text or '出错' in text:
                tag = 'err'
            elif '工具：' in text:
                tag = 'tool'
            # 多 target 时 runner 每行都带 [群 123] / [私聊 456] 前缀；
            # 抽出来给日志页做筛选。
            group = ''
            if text.startswith('[群 '):
                group = text.split(']', 1)[0][1:]
            elif text.startswith('[私聊 '):
                group = text.split(']', 1)[0][1:]
            self._log(name, text, tag, group=group)
        code = proc.wait()
        self.exit_code[name] = code
        self.procs.pop(name, None)
        self._log(name, f'[控制台] 进程退出，代码 {code}',
                  'dim' if code == 0 else 'err')
        if code != 0 and self.auto_restart:
            self._log(name, '[控制台] 3 秒后自动重启', 'dim')
            time.sleep(3)
            if not self._running(name):
                self.start(name)

    def stop(self, name: str):
        name = name or self.current
        if not self._running(name):
            return {'ok': False, 'msg': '没在运行'}

        def work():
            self._log(name, '[控制台] 释放会话…', 'dim')
            n = self._release_sessions(name)
            if n:
                self._log(name, f'[控制台] 已释放 {n} 个会话', 'dim')
            proc = self.procs.get(name)
            try:
                if proc:
                    proc.terminate()
            except Exception:
                pass
            # 3 秒还没退就强杀
            deadline = time.time() + 3
            while time.time() < deadline and self._running(name):
                time.sleep(0.1)
            if self._running(name) and proc:
                try:
                    proc.kill()
                    self._log(name, '[控制台] 强制结束', 'err')
                except Exception:
                    pass
            self._log(name, '[控制台] 已停止', 'dim')

        threading.Thread(target=work, daemon=True).start()
        return {'ok': True}

    def _release_sessions(self, name: str) -> int:
        n = 0
        try:
            cfg = self._cfg(name)
            base = (cfg.get('scope', {}).get('tulpa_url')
                    or 'http://127.0.0.1:7861').rstrip('/')
            code, data = tulpa_api(base, 'GET', '/api/mcp/chats')
            rows = data.get('sessions') if isinstance(data, dict) else data
            for row in (rows or []):
                if not isinstance(row, dict) or not row.get('active'):
                    continue
                tulpa_api(base, 'POST', f"/api/mcp/chats/{row['id']}/stop",
                          {}, write=True)
                n += 1
        except Exception as exc:
            self._log(name, f'[控制台] 释放会话失败（继续停进程）：{exc}', 'dim')
        return n

    # ---------------- 群 / 授权 ----------------
    def refresh_groups(self, name: str):
        name = name or self.current
        cfg = self._cfg(name)
        scope = cfg.get('scope', {})
        base = (scope.get('tulpa_url') or 'http://127.0.0.1:7861').rstrip('/')
        account = scope.get('account', '') or '?'
        self._log(name, f'[控制台] 拉群列表（{account}）…', 'dim')
        try:
            from wanxiangge.mcp_client import MCPClient
            temp = build_connection(base, None)
            try:
                client = MCPClient(mcp_url(base), temp['token'])
                client.initialize()
                data = client.call('list_chat_groups')
            finally:
                revoke_connection(base, temp['id'])
            rows = (data.get('items') or data.get('groups') or []) \
                if isinstance(data, dict) else []
            out = []
            for g in rows:
                cid = str(g.get('conversation_id') or '')
                if cid:
                    out.append({'id': cid,
                                'name': str(g.get('name') or g.get('group_name') or cid.split(':')[-1])})
            self.groups[name] = out
            self._log(name, f'[控制台] 拿到 {len(out)} 个群', 'dim')
            return {'ok': True, 'groups': out}
        except Exception as exc:
            msg = f'{type(exc).__name__}: {exc}'
            self._log(name, f'[控制台] 拉群失败：{msg}', 'err')
            return {'ok': False, 'msg': msg}

    def _clean(self, s: str) -> str:
        return ','.join(x.strip() for x in (s or '').split(',') if x.strip())

    def _regrant(self, name: str):
        """按配置里的 groups + friends 重建授权。范围没变就沿用。"""
        cfg = self._cfg(name)
        scope = cfg.get('scope', {})
        beh = cfg.get('behavior', {})
        base = (scope.get('tulpa_url') or 'http://127.0.0.1:7861').rstrip('/')
        account = (scope.get('account') or '').strip()
        groups = self._clean(beh.get('groups', ''))
        friends = self._clean(beh.get('friends', ''))
        ids: list[str] = []
        if account:
            ids += [f'{account}:group:{g}' for g in groups.split(',') if g]
            ids += [f'{account}:direct:{f}' for f in friends.split(',') if f]
        if not ids:
            # 清空所有群/好友是合法操作：配置已经写了，只是没有会话可授权
            return {'ok': True, 'unchanged': True,
                    'msg': '已清空，没有会话需要授权'}
        if not account:
            return {'ok': False, 'msg': '配置里没有账号'}

        def _norm(s: str) -> set:
            return {x.strip() for x in (s or '').split(',') if x.strip()}

        if (_norm(scope.get('scope_groups')) == _norm(groups)
                and _norm(scope.get('scope_friends')) == _norm(friends)
                and scope.get('scope_caps') == 'chat,chat_images,send'
                and scope.get('mcp_token')):
            self._log(name, '[控制台] 授权范围没变，沿用现有连接', 'dim')
            return {'ok': True, 'unchanged': True}

        self._log(name, f'[控制台] 重建授权（{len(ids)} 个会话）…', 'dim')
        try:
            conn = build_connection(base, ids)
            url = mcp_url(base)
        except Exception as exc:
            msg = f'{type(exc).__name__}: {exc}'
            self._log(name, f'[控制台] 授权失败：{msg}', 'err')
            return {'ok': False, 'msg': msg}
        p = _cfg_path(name)
        update_config('scope', 'mcp_url', url, p)
        update_config('scope', 'mcp_token', conn['token'], p)
        update_config('scope', 'scope_groups', groups, p)
        update_config('scope', 'scope_friends', friends, p)
        update_config('scope', 'scope_caps', 'chat,chat_images,send', p)
        self._log(name, '[控制台] 授权完成', 'dim')
        return {'ok': True}

    def save_groups(self, name: str, ids: list[str]):
        name = name or self.current
        cfg = self._cfg(name)
        account = (cfg.get('scope', {}) or {}).get('account', '')
        if not account:
            return {'ok': False, 'msg': '配置里没有账号'}
        short = [str(x).split(':')[-1] for x in (ids or []) if x]
        try:
            update_config('behavior', 'groups', ','.join(short), _cfg_path(name))
            r = self._regrant(name)
            if not r.get('ok'):
                return {'ok': False, 'msg': r.get('msg') or '授权失败'}
            return {'ok': True, 'state': self.state(name)}
        except Exception as exc:
            msg = f'{type(exc).__name__}: {exc}'
            self._log(name, f'[控制台] 授权失败：{msg}', 'err')
            return {'ok': False, 'msg': msg}

    # ---------------- 配置 ----------------
    def save_context(self, name: str, source: str, messages: str,
                     summary: str):
        p = _cfg_path(name)
        update_config('context', 'source', str(source), p)
        update_config('context', 'context_messages', str(messages), p)
        update_config('context', 'summary_attach', str(summary), p)
        self._log(name, f'[控制台] 上下文：{source} · 注入 {messages} / 摘要 {summary}',
                  'dim')
        return {'ok': True, 'state': self.state(name)}

    def save_behavior(self, name: str, mode: str, dry_run: bool,
                      wait_seconds: str, friends_enabled: bool,
                      auto_restart: bool):
        p = _cfg_path(name)
        update_config('behavior', 'mode', str(mode), p)
        update_config('behavior', 'wait_seconds', str(wait_seconds), p)
        update_config('safety', 'dry_run', 'true' if dry_run else 'false', p)
        cfg = read_config(p)
        friends = cfg.get('behavior', {}).get('friends', '')
        if friends_enabled and not friends.strip():
            self._log(name, '[控制台] 好友私聊已开，但好友列表是空的（去配置里填）', 'err')
        self.auto_restart = bool(auto_restart)
        self._log(name, f'[控制台] 行为已保存（模式 {mode}，试运行 '
                        f'{"开" if dry_run else "关"}）', 'dim')
        return {'ok': True, 'state': self.state(name)}

    def save_persona(self, name: str, persona: str, agents: str):
        p = _cfg_path(name)
        if persona:
            update_config('behavior', 'persona', str(persona), p)
        if agents:
            update_config('behavior', 'agents', str(agents), p)
        self._log(name, f'[控制台] 人格 {persona} · 规则 {agents}', 'dim')
        return {'ok': True, 'state': self.state(name)}

    # ---------------- 好友私聊 ----------------
    def friends_state(self, name: str):
        """已选好友 + Tulpa 在线好友列表。"""
        name = name or self.current
        cfg = self._cfg(name)
        scope = cfg.get('scope', {}) or {}
        beh = cfg.get('behavior', {}) or {}
        base = (scope.get('tulpa_url') or 'http://127.0.0.1:7861').rstrip('/')
        account = (scope.get('account') or '').strip()
        saved = [x.strip() for x in (beh.get('friends') or '').split(',')
                 if x.strip()]
        out = {'ok': True, 'saved': saved, 'friends': [],
               'account': account, 'online': False, 'msg': ''}
        code, data = tulpa_api(base, 'GET', '/api/mcp/live-friends', timeout=8)
        if code != 200 or not isinstance(data, dict):
            out['msg'] = f'读好友列表失败（HTTP {code}）：Tulpa 和 QQ 都要在线'
            return out
        items = data.get('items') or []
        accts = {str(it.get('conversation_id', '')).split(':')[0] for it in items}
        wrong = sorted(a for a in accts if a and account and a != account)
        if wrong:
            out['msg'] = (f'好友列表来自账号 {", ".join(wrong)}，'
                          f'和本实例的 {account} 对不上')
            return out
        rows = []
        for it in items:
            cid = str(it.get('conversation_id') or '')
            uid = cid.split(':')[-1]
            if not uid or uid == account:      # 自己/设备不算好友
                continue
            rows.append({'uid': uid, 'name': str(it.get('name') or uid)})
        out['friends'] = rows
        out['online'] = True
        return out

    def friends_save(self, name: str, uids: list[str]):
        name = name or self.current
        uids = [str(x).strip() for x in (uids or []) if str(x).strip()]
        try:
            update_config('behavior', 'friends', ','.join(uids), _cfg_path(name))
            self._log(name, '[控制台] 私聊好友已保存：'
                            + (','.join(uids) or '（无）'), 'dim')
            r = self._regrant(name)
            warn = ''
            if not r.get('ok') and uids:
                warn = f'配置已保存，但授权没建成：{r.get("msg") or "失败"}'
                self._log(name, f'[控制台] {warn}', 'err')
            return {'ok': True, 'state': self.friends_state(name), 'msg': warn}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    # ---------------- 群要求 ----------------
    def _reqs(self, name: str):
        loader = self._ready_plugin_loader(name)
        service = loader.services.get('group-requirements')
        if service is None:
            raise RuntimeError('群要求插件未加载')
        cfg = self._cfg(name)
        owner = (cfg.get('behavior', {}).get('owner_qq') or '').strip()
        return service, owner

    def req_state(self, name: str):
        """群要求列表：每个群是否有内容、多少字、署名、更新时间。"""
        name = name or self.current
        try:
            reqs, owner = self._reqs(name)
            cfg = self._cfg(name)
            ids: list[str] = []
            for g in cfg.get('behavior', {}).get('groups', '').split(','):
                g = g.strip()
                if g and g not in ids:
                    ids.append(g)
            for g in self.groups.get(name, []):
                gid = str(g.get('id', '')).split(':')[-1]
                if gid and gid not in ids:
                    ids.append(gid)
            try:
                for f in sorted((_cfg_path(name).parent / '群要求').glob('*.md')):
                    gid = f.stem
                    if gid not in ids:
                        ids.append(gid)
            except OSError:
                pass
            rows = []
            for gid in ids:
                info = reqs.info(gid)
                rows.append({
                    'id': gid,
                    'content': info.get('text', ''),
                    'chars': info.get('chars', 0),
                    'exists': info.get('has', False),
                    'owner': info.get('owner', ''),
                    'updated': info.get('updated', ''),
                })
            return {'ok': True, 'groups': rows, 'owner': owner,
                    'dir': str(_cfg_path(name).parent / '群要求')}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    def req_save(self, name: str, group: str, text: str):
        name = name or self.current
        group = str(group or '').strip()
        if not group.isdigit():
            return {'ok': False, 'msg': '群号不对'}
        try:
            reqs, owner = self._reqs(name)
            body = (text or '').strip()
            if not body:
                reqs.clear(group)
                self._log(name, f'[控制台] 清空群要求 {group}', 'dim')
            else:
                reqs.save(group, body, owner=owner or None)
                self._log(name, f'[控制台] 群要求已保存 {group}（{len(body)} 字）',
                          'dim')
            return {'ok': True, 'state': self.req_state(name)}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    # ---------------- 快捷回复 ----------------
    def quick_state(self, name: str):
        """列出快捷命令：关键词、类型、模式、内容预览、内容文件路径。"""
        name = name or self.current
        try:
            from wanxiangge.quick_reply import MODE_LABEL, QuickReply
            q = QuickReply(_cfg_path(name).parent)
            q.ensure_defaults()
            cmds = []
            for c in q.commands():
                cmds.append({
                    'id': c['id'],
                    'label': c['label'],
                    'keyword': c['keyword'],
                    'type': c['type'],
                    'mode': c['mode'],
                    'mode_label': MODE_LABEL.get(c['mode'], c['mode']),
                    'content': c['content'],
                    'content_file': c['content_file'],
                    'enabled': c['enabled'],
                })
            return {'ok': True, 'commands': cmds,
                    'dir': str(_cfg_path(name).parent / '快捷回复')}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    def quick_save(self, name: str, items: list[dict]):
        """保存关键词和语音模式。内容固定，不在这里改。"""
        name = name or self.current
        try:
            from wanxiangge.quick_reply import QuickReply
            q = QuickReply(_cfg_path(name).parent)
            q.ensure_defaults()
            for item in (items or []):
                cid = str(item.get('id') or '')
                if not cid:
                    continue
                kw = str(item.get('keyword') or '')
                q.set_keyword(cid, kw)
                mode = str(item.get('mode') or '')
                if mode in ('once', 'toggle'):
                    q.set_mode(cid, mode)
            cmds = [(c['id'], c['keyword'], c['mode']) for c in q.commands()]
            self._log(name, '[控制台] 快捷回复已保存：'
                            + '、'.join('/' + k for _, k, _ in cmds), 'dim')
            return {'ok': True, 'state': self.quick_state(name)}
        except ValueError as exc:
            return {'ok': False, 'msg': str(exc)}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    # ---------------- 账号管理 ----------------
    @staticmethod
    def _acc_error(exc: Exception) -> str:
        """把异常变成一句人话。清单模块抛的 AccountError 本身就是人话。"""
        text = str(exc).strip()
        if type(exc).__name__ == 'AccountError' and text:
            return text
        return f'{type(exc).__name__}: {text}' if text else '操作失败'

    def _rename_tables(self, old: str, new: str) -> None:
        """进程 / 日志 / 群列表 / 退出码都跟着改名，日志缓冲保留。"""
        for table in (self.procs, self.logs, self.groups, self.exit_code):
            if old in table:
                table[new] = table.pop(old)

    def accounts_state(self) -> dict:
        """账号清单 + 每个号的运行状态。给左栏「账号管理」弹窗用。

        数据只来自 wanxiangge.accounts（实例\\accounts.ini），不碰
        _cfg_path 的现有行为。
        """
        try:
            from wanxiangge import accounts
            items, st = accounts.load(HERE)
            rows = []
            for item in items:
                cfg = read_config(item.config) if item.exists else {}
                scope = cfg.get('scope', {}) or {}
                beh = cfg.get('behavior', {}) or {}
                groups = [g for g in (beh.get('groups') or '').split(',')
                          if g.strip()]
                rows.append({
                    'name': item.name,
                    'account': scope.get('account', ''),
                    'key': item.key,
                    'enabled': bool(item.enabled),
                    'exists': bool(item.exists),
                    'running': self._running(item.name),
                    'config': str(item.config),
                    'groups': len(groups),
                })
            return {
                'ok': True,
                'accounts': rows,
                'settings': {'start_max': st.start_max,
                             'snowluma_max': st.snowluma_max},
                'untracked': accounts.untracked(HERE),
            }
        except Exception as exc:
            return {
                'ok': False,
                'msg': self._acc_error(exc),
                'accounts': [],
                'settings': {'start_max': 3, 'snowluma_max': 3},
                'untracked': [],
            }

    def account_add(self, name: str, qq: str = '',
                    copy_from: str = '') -> dict:
        try:
            from wanxiangge import accounts
            acc = accounts.add(name, qq, copy_from=copy_from or None,
                               root=HERE)
            self._log(acc.name, f'[控制台] 已添加账号 {acc.name}', 'dim')
            return {'ok': True, 'msg': f'已添加 {acc.name}',
                    'state': self.state()}
        except Exception as exc:
            return {'ok': False, 'msg': self._acc_error(exc)}

    def account_rename(self, old: str, new: str) -> dict:
        try:
            if self._running(old):
                return {'ok': False, 'msg': '这个号还在运行，先停止再改名'}
            from wanxiangge import accounts
            acc = accounts.rename(old, new, root=HERE)
            self._rename_tables(old, acc.name)
            if self.current == old:
                self.current = acc.name
            self._log(acc.name, f'[控制台] 账号改名：{old} → {acc.name}', 'dim')
            return {'ok': True, 'msg': f'已改名 {old} → {acc.name}',
                    'state': self.state()}
        except Exception as exc:
            return {'ok': False, 'msg': self._acc_error(exc)}

    def account_remove(self, name: str, purge: bool = False) -> dict:
        try:
            if self._running(name):
                return {'ok': False, 'msg': '这个号还在运行，先停止再删'}
            from wanxiangge import accounts
            accounts.remove(name, purge=bool(purge), root=HERE)
            for table in (self.procs, self.logs, self.groups, self.exit_code):
                table.pop(name, None)
            if self.current == name:
                self.current = ''
            st = self.state()
            self._log(st['current'], f'[控制台] 已删除账号 {name}', 'dim')
            return {'ok': True, 'msg': f'已删除 {name}', 'state': st}
        except Exception as exc:
            return {'ok': False, 'msg': self._acc_error(exc)}

    def account_toggle(self, name: str) -> dict:
        try:
            from wanxiangge import accounts
            items, st = accounts.load(HERE)
            target = None
            for item in items:
                if item.name.casefold() == str(name).strip().casefold():
                    target = item
                    break
            if target is None:
                return {'ok': False, 'msg': f'账号不存在：{name}'}
            switched = [
                accounts.Account(i.name, i.config, i.key,
                                 (not i.enabled)
                                 if i.name.casefold() == target.name.casefold()
                                 else i.enabled)
                for i in items
            ]
            accounts.save(switched, st, HERE)
            verb = '停用' if target.enabled else '启用'
            self._log(target.name,
                      f'[控制台] 账号已{verb}（重启自动启动流程后生效）', 'dim')
            return {'ok': True, 'msg': f'{target.name} 已{verb}',
                    'state': self.state()}
        except Exception as exc:
            return {'ok': False, 'msg': self._acc_error(exc)}

    def account_import(self) -> dict:
        """把 实例\\ 下未登记（untracked）的目录全部加进 accounts.ini。"""
        try:
            from wanxiangge import accounts
            names = accounts.untracked(HERE)
            if not names:
                return {'ok': True, 'msg': '没有发现未登记的账号目录',
                        'state': self.state()}
            items, st = accounts.load(HERE)
            known = {i.name.casefold() for i in items}
            used = {i.key.casefold() for i in items}
            # migrate() 会按目录名算出不冲突的 key；只借它的 key 映射。
            keyed = {a.name.casefold(): a.key for a in accounts.migrate(HERE)}
            added = 0
            skipped = []
            for raw in names:
                try:
                    name = accounts.validate_name(raw)
                except Exception:
                    skipped.append(raw)
                    continue
                if name.casefold() in known:
                    continue
                key = keyed.get(name.casefold(), '')
                if not key:
                    n = 1
                    while f'a{n}' in used:
                        n += 1
                    key = f'a{n}'
                elif key.casefold() in used:
                    base = key
                    n = 2
                    while f'{base}{n}'.casefold() in used:
                        n += 1
                    key = f'{base}{n}'
                used.add(key.casefold())
                cfg = (HERE / '实例' / name / 'config.ini').resolve()
                items.append(accounts.Account(name, cfg, key, False))
                known.add(name.casefold())
                added += 1
            if added:
                accounts.save(items, st, HERE)
            if added:
                msg = f'已导入 {added} 个账号（默认不自动启动）'
            else:
                msg = '没有可导入的账号'
            if skipped:
                msg += f'，跳过 {len(skipped)} 个非法目录名'
            return {'ok': True, 'msg': msg, 'state': self.state()}
        except Exception as exc:
            return {'ok': False, 'msg': self._acc_error(exc)}

    # ---------------- NapCat 一键部署 ----------------
    NAPCAT_DEFAULT_URL = (
        'https://github.com/NapNeko/NapCatQQ/releases/latest/download/NapCat.Shell.zip')
    # 2026-11-12 上游删除了全部 Release；官方地址失效时退回社区存档，
    # 并强制核对这个版本原资产的 SHA-256。
    NAPCAT_FALLBACK_URL = (
        'https://github.com/kongdaokeji/NapCatQQ/releases/download/'
        'v4.18.42/NapCat.Shell.zip')
    NAPCAT_FALLBACK_SHA256 = (
        '02e5ff0f79916c1e04c81c1b4590056406fb4293f1f1300c955e71fd08b2829d')
    NAPCAT_DOCS = 'https://napneko.pages.dev/guide/boot/Shell'
    NAPCAT_WEBUI = 'http://127.0.0.1:6099'

    def _find_napcat_launcher(self, root: Path) -> Path | None:
        if not root.is_dir():
            return None
        for name in ('launcher.bat', 'launcher-win10.bat', 'napcat.bat',
                     'NapCatWinBootMain.exe'):
            for hit in root.rglob(name):
                if hit.is_file():
                    return hit
        return None

    def _wait_napcat_webui(self, url: str, seconds: float = 25.0) -> bool:
        import urllib.request
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                req = urllib.request.Request(
                    url, headers={'User-Agent': 'wanxiangge/napcat-deploy'})
                with urllib.request.urlopen(req, timeout=2) as resp:
                    if resp.status < 500:
                        return True
            except Exception:
                time.sleep(1)
        return False

    def _napcat_api(self, base: str, path: str, body=None,
                    credential: str = ''):
        import urllib.request
        url = base.rstrip('/') + path
        data = json.dumps(body or {}).encode('utf-8')
        headers = {'Content-Type': 'application/json',
                   'User-Agent': 'wanxiangge/napcat-provision'}
        if credential:
            headers['Authorization'] = 'Bearer ' + credential
        req = urllib.request.Request(url, data=data, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode('utf-8', 'replace'))
        if not isinstance(payload, dict) or payload.get('code') != 0:
            raise RuntimeError(str((payload or {}).get('message') or payload))
        return payload.get('data')

    def _napcat_webui_credential(self, target: Path, webui: str) -> str:
        import hashlib
        try:
            info = json.loads((target / 'config' / 'webui.json')
                              .read_text('utf-8'))
            token = str(info.get('token') or '')
        except Exception as exc:
            raise RuntimeError(f'读不到 NapCat WebUI token：{exc}')
        if not token:
            raise RuntimeError('NapCat WebUI 没有配置 token')
        digest = hashlib.sha256((token + '.napcat').encode()).hexdigest()
        data = self._napcat_api(webui, '/api/auth/login', {'hash': digest})
        cred = str((data or {}).get('Credential') or '')
        if not cred:
            raise RuntimeError('NapCat WebUI 登录失败')
        return cred

    def _napcat_quick_login(self, webui: str, cred: str,
                            account: str, password_md5: str = '') -> bool:
        """尝试快速登录；没有快速登录态时用配置的密码登录。"""
        try:
            rows = self._napcat_api(
                webui, '/api/QQLogin/GetQuickLoginList', {}, cred) or []
            found = []
            for row in rows if isinstance(rows, list) else []:
                uin = str(row.get('uin') if isinstance(row, dict) else row)
                if uin == account:
                    found.append(uin)
            if found:
                try:
                    self._napcat_api(webui, '/api/QQLogin/SetQuickLogin',
                                     {'uin': account}, cred)
                    self._log(self.current,
                              f'[控制台] 尝试快速登录 {account}', 'dim')
                    st = self._napcat_api(
                        webui, '/api/QQLogin/CheckLoginStatus', {}, cred) or {}
                    if st.get('coreReady'):
                        return True
                except Exception:
                    pass
            if password_md5:
                try:
                    data = self._napcat_api(
                        webui, '/api/QQLogin/PasswordLogin',
                        {'uin': account, 'passwordMd5': password_md5}, cred)
                    if isinstance(data, dict) and (
                            data.get('needCaptcha')
                            or data.get('needNewDevice')):
                        if data.get('needCaptcha'):
                            raise NapcatCaptchaRequired(
                                str(data.get('proofWaterUrl') or ''),
                                'captcha')
                        raise NapcatCaptchaRequired(
                            str(data.get('jumpUrl') or ''), 'new_device')
                    self._log(self.current,
                              f'[控制台] 尝试密码登录 {account}', 'dim')
                    return True
                except NapcatCaptchaRequired:
                    raise
                except Exception:
                    pass
            return False
        except NapcatCaptchaRequired:
            raise
        except Exception:
            return False

    def _wait_napcat_ready(self, webui: str, cred: str,
                           timeout: float = 35.0) -> dict:
        """等 NapCat 从“已登录但 core 未 online”过渡到可接 OneBot。

        实测 NapCat 扫码/快速登录后，WebUI 已经显示登录成功，
        但 coreReady 仍可能短暂为 false（isLogin=true、online=false）。
        原实现只查一次就报“还没登录完成”，用户实际已经登录。
        """
        import time
        deadline = time.time() + max(1.0, timeout)
        status = {}
        while time.time() < deadline:
            status = self._napcat_api(
                webui, '/api/QQLogin/CheckLoginStatus', {}, cred) or {}
            if isinstance(status, dict) and status.get('coreReady'):
                return status
            time.sleep(1.0)
        if not isinstance(status, dict):
            status = {}
        phase = str(status.get('loginPhase') or 'unknown')
        login = bool(status.get('isLogin'))
        offline = bool(status.get('isOffline'))
        if login and not offline:
            raise RuntimeError(
                'NapCat 已登录，但核心还没有 online'
                f'（loginPhase={phase}）。请确认 NapCat 窗口已经进入 QQ 主界面，'
                '再点一次。')
        if login and offline:
            raise RuntimeError(
                'NapCat 已登录，但 QQ 当前显示离线'
                f'（loginPhase={phase}）。请检查 NapCat 窗口网络/重新登录后再试。')
        raise RuntimeError(
            'NapCat 还没有完成 QQ 登录'
            f'（loginPhase={phase}）。普通 QQ 客户端登录不算，'
            '请在 NapCat WebUI 里扫码登录它自己启动的 QQ，'
            '确认窗口进入主界面后再点一次。')

    def _check_onebot_token(self, cfg_path: Path) -> bool:
        """一键部署前先验证实例里的 OneBot token 是否还能用。"""
        from wanxiangge.config import Config
        from wanxiangge import startup
        try:
            cfg = Config(cfg_path)
            if not cfg.onebot_url or not cfg.onebot_token:
                return False
            ok = startup.onebot_alive(cfg.onebot_url, cfg.onebot_token)
            self._log(self.current,
                      ('[控制台] OneBot token 检查：正常' if ok
                       else '[控制台] OneBot token 检查：不可用，部署时重新同步'),
                      'dim' if ok else 'err')
            return ok
        except Exception as exc:
            self._log(self.current,
                      f'[控制台] OneBot token 检查跳过：{exc}', 'dim')
            return False

    def _sync_tulpa_tokens(self, cfg_path: Path, ep: dict) -> None:
        """把新 OneBot token 同步到实例对应的 Tulpa .env。"""
        from wanxiangge.config import Config
        from wanxiangge import startup, tulpa_launcher
        try:
            cfg = Config(cfg_path)
            tdir = cfg.get('scope', 'tulpa_dir', '') or None
            found = tulpa_launcher.tulpa_dir(tdir)
            if found is None:
                self._log(self.current,
                          '[控制台] 找不到 Tulpa 目录，跳过 .env token 同步',
                          'err')
                return
            changed = startup.write_env(found, {
                'REPLY_ONEBOT_URL': ep['url'],
                'REPLY_ONEBOT_TOKEN': ep['token'],
                'REPLY_ONEBOT_WS_URL': ep['ws_url'],
                'REPLY_ONEBOT_WS_TOKEN': ep['ws_token'],
            })
            if not changed:
                return
            port = 7861
            try:
                from urllib.parse import urlsplit
                port = int(urlsplit(cfg.get('scope', 'tulpa_url') or '').port
                           or 7861)
            except Exception:
                pass
            self._log(self.current,
                      f'[控制台] Tulpa .env token 已同步，重启 {port}', 'dim')
            tulpa_launcher.restart(port=port, tdir=str(found),
                                   log=lambda m: self._log(self.current, m, 'dim'))
        except Exception as exc:
            self._log(self.current,
                      f'[控制台] Tulpa .env token 同步失败：{exc}', 'err')

    def _napcat_provision(self, cfg_path: Path, target: Path, webui: str):
        """把 NapCat 当前登录号的 OneBot HTTP/WS/token 写回实例配置。

        只允许当前 NapCat 登录号 == 实例 account，避免一个 NapCat 被两个
        实例共用时把知镜的请求发到鉴镜的 WS 上。
        """
        from wanxiangge.config import Config
        from wanxiangge import startup, ini_util
        import secrets
        from urllib.parse import urlsplit

        cfg = Config(cfg_path)
        account = (cfg.account or '').strip()
        if not account:
            raise RuntimeError('实例没有填 [scope] account，无法确认 NapCat 账号')
        cred = self._napcat_webui_credential(target, webui)
        from wanxiangge.napcat_autostart import _password_md5
        login_md5 = _password_md5(
            str(cfg.get('onebot', 'napcat_quick_password_md5', '') or ''),
            str(cfg.get('onebot', 'napcat_quick_password', '') or ''))
        self._napcat_quick_login(webui, cred, account, login_md5)
        self._wait_napcat_ready(webui, cred)
        info = self._napcat_api(webui, '/api/QQLogin/GetQQLoginInfo', {}, cred)
        napcat_uin = str((info or {}).get('uin') or '').strip()
        if napcat_uin != account:
            raise RuntimeError(
                f'NapCat 当前登录的是 {napcat_uin or "未知"}，'
                f'但实例要的是 {account}。一个 NapCat 实例只能接一个号，'
                '请为另一个号单独部署 NapCat 和端口')

        data = self._napcat_api(webui, '/api/OB11Config/GetConfig', {}, cred)
        if not isinstance(data, dict):
            raise RuntimeError('NapCat OneBot 配置读取失败')
        net = data.setdefault('network', {})
        http_servers = net.setdefault('httpServers', [])
        ws_servers = net.setdefault('websocketServers', [])

        http = next((x for x in http_servers
                     if isinstance(x, dict) and x.get('enable')), None)
        if http is None:
            port = 0
            try:
                port = int(urlsplit(cfg.onebot_url).port or 0)
            except Exception:
                port = 0
            if not port:
                from wanxiangge import accounts
                port, _ = accounts.suggest_ports(HERE)
            http = {'name': 'http-server', 'enable': True, 'port': port,
                    'host': '127.0.0.1', 'enableCors': True,
                    'enableWebsocket': False, 'messagePostFormat': 'array',
                    'token': secrets.token_urlsafe(24), 'debug': False}
            http_servers.append(http)
        if not str(http.get('token') or '').strip():
            http['token'] = secrets.token_urlsafe(24)
        if not http.get('port'):
            raise RuntimeError('NapCat HTTP 端口为空')

        ws = next((x for x in ws_servers
                   if isinstance(x, dict) and x.get('enable')), None)
        if ws is None:
            port = 0
            try:
                port = int(urlsplit(cfg.onebot_ws_url).port or 0)
            except Exception:
                port = 0
            if not port:
                port = int(http['port']) + 1
            ws = {'name': 'websocket-server', 'enable': True,
                  'host': '127.0.0.1', 'port': port,
                  'messagePostFormat': 'array', 'reportSelfMessage': False,
                  'token': secrets.token_urlsafe(24),
                  'enableForcePushEvent': True, 'debug': False,
                  'heartInterval': 30000}
            ws_servers.append(ws)
        if not str(ws.get('token') or '').strip():
            ws['token'] = secrets.token_urlsafe(24)
        if not ws.get('port'):
            raise RuntimeError('NapCat WS 端口为空')

        self._napcat_api(webui, '/api/OB11Config/SetConfig',
                         {'config': json.dumps(data, ensure_ascii=False)},
                         cred)
        url = f"http://127.0.0.1:{int(http['port'])}"
        ws_url = f"ws://127.0.0.1:{int(ws['port'])}"
        http_token = str(http['token'])
        ws_token = str(ws['token'])
        for _ in range(10):
            if startup.onebot_alive(url, http_token):
                break
            time.sleep(1)
        else:
            raise RuntimeError(f'NapCat OneBot HTTP {url} 没起来，检查端口是否被占用')
        text = cfg_path.read_text('utf-8-sig')
        text = ini_util.set_many(text, [
            ('onebot', 'backend', 'napcat'),
            ('onebot', 'url', url),
            ('onebot', 'token', http_token),
            ('onebot', 'ws_url', ws_url),
            ('onebot', 'ws_token', ws_token),
            ('onebot', 'napcat_dir', str(target)),
            ('onebot', 'napcat_webui', webui),
        ])
        ini_util.write_text_atomic(cfg_path, text)
        ep = {'url': url, 'token': http_token, 'ws_url': ws_url,
              'ws_token': ws_token, 'account': napcat_uin}
        self._sync_tulpa_tokens(cfg_path, ep)
        return ep

    def napcat_webui_info(self, name: str):
        """返回 NapCat WebUI 地址、token，以及登录链接。"""
        name = name or self.current
        try:
            ob = self._cfg(name).get('onebot', {}) or {}
            webui = str(ob.get('napcat_webui') or self.NAPCAT_WEBUI).rstrip('/')
            target = Path(str(ob.get('napcat_dir') or '').strip()
                          or r'C:\TulpaMCP\NapCat')
            token = str(json.loads(
                (target / 'config' / 'webui.json').read_text('utf-8')
            ).get('token') or '')
            login_url = webui + '/'
            return {'ok': True, 'webui': webui, 'token': token,
                    'login_url': login_url}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    def open_napcat_webui(self, name: str):
        name = name or self.current
        try:
            import webbrowser
            info = self.napcat_webui_info(name)
            if not info.get('ok'):
                return info
            webbrowser.open(info['login_url'])
            return {'ok': True, 'url': info['login_url']}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    def napcat_deploy(self, name: str):
        """配置页「一键部署 NapCat」：找本地/下载 Shell，启动并切到 napcat 后端。

        不代替用户在 NapCat WebUI 里扫码登录和开启 OneBot；那一步完成后
        再把 HTTP/WS 地址和 token 填回本配置。
        """
        name = name or self.current
        import tempfile
        import urllib.request
        import webbrowser
        import zipfile
        try:
            cp = _cfg_path(name)
            cfg = read_config(cp)
            ob = cfg.get('onebot', {}) or {}
            self._check_onebot_token(cp)
            target = Path(str(ob.get('napcat_dir') or '').strip()
                          or r'C:\TulpaMCP\NapCat')
            docs = self.NAPCAT_DOCS
            launcher = self._find_napcat_launcher(target)
            if launcher is None:
                url = str(ob.get('napcat_download_url') or
                          self.NAPCAT_DEFAULT_URL).strip()
                urls = [url]
                if self.NAPCAT_FALLBACK_URL not in urls:
                    urls.append(self.NAPCAT_FALLBACK_URL)
                fd, tmp_name = tempfile.mkstemp(suffix='.zip',
                                                 prefix='napcat-')
                os.close(fd)
                tmp = Path(tmp_name)
                last_exc = None
                for attempt_url in urls:
                    try:
                        self._log(name, f'[控制台] 下载 NapCat：{attempt_url}',
                                  'dim')
                        req = urllib.request.Request(
                            attempt_url,
                            headers={'User-Agent': 'wanxiangge/napcat-deploy'})
                        with urllib.request.urlopen(req, timeout=60) as resp:
                            total = int(resp.headers.get('Content-Length') or 0)
                            if total > 300 * 1024 * 1024:
                                raise RuntimeError('安装包超过 300MB，已中止')
                            with tmp.open('wb') as fh:
                                while True:
                                    chunk = resp.read(1024 * 1024)
                                    if not chunk:
                                        break
                                    fh.write(chunk)
                        if attempt_url == self.NAPCAT_FALLBACK_URL:
                            import hashlib
                            digest = hashlib.sha256(tmp.read_bytes()).hexdigest()
                            if digest != self.NAPCAT_FALLBACK_SHA256:
                                raise RuntimeError(
                                    f'社区存档 SHA-256 不匹配：{digest}')
                        target.mkdir(parents=True, exist_ok=True)
                        with zipfile.ZipFile(tmp) as z:
                            for info in z.infolist():
                                parts = Path(info.filename).parts
                                if (info.filename.startswith(('/', '\\'))
                                        or '..' in parts):
                                    continue
                                z.extract(info, target)
                        last_exc = None
                        break
                    except Exception as exc:
                        last_exc = exc
                        self._log(name,
                                  f'[控制台] NapCat 下载源失败：{exc}', 'err')
                        try:
                            tmp.unlink(missing_ok=True)
                        except Exception:
                            pass
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
                if last_exc is not None:
                    webbrowser.open(docs)
                    return {'ok': False,
                            'msg': (f'自动下载 NapCat 失败：{type(last_exc).__name__}: {last_exc}\n\n'
                                    '已打开官方安装文档。请下载 NapCat.Shell.zip，'
                                    f'解压到 {target}，再点一次「一键部署 NapCat」。'),
                            'dir': str(target)}
                launcher = self._find_napcat_launcher(target)
            if launcher is None:
                webbrowser.open(docs)
                return {'ok': False,
                        'msg': (f'下载完成但没找到 launcher.bat。请把 NapCat.Shell '
                                f'解压到 {target}，或查看官方文档：{docs}'),
                        'dir': str(target)}

            webui = str(ob.get('napcat_webui') or self.NAPCAT_WEBUI).rstrip('/')
            if self._wait_napcat_webui(webui, seconds=2):
                try:
                    ep = self._napcat_provision(cp, target, webui)
                except NapcatCaptchaRequired as exc:
                    webbrowser.open(webui)
                    return {'ok': False, 'need_captcha': True,
                            'captcha_kind': exc.kind,
                            'captcha_url': exc.url, 'webui': webui,
                            'msg': ('NapCat 密码登录需要完成 QQ 验证。'
                                    '已在 WebUI 打开验证页面，完成后点“重新检测”。')}
                except Exception as exc:
                    webbrowser.open(webui)
                    return {'ok': False,
                            'msg': (f'NapCat 已在运行，但自动填充 OneBot 失败：'
                                    f'{type(exc).__name__}: {exc}\n\n'
                                    '没有切换后端。请确认 NapCat 里登录的是本实例的 QQ，'
                                    '再点一次。'),
                            'dir': str(target), 'webui': webui}
                webbrowser.open(webui)
                getattr(self, '_napcat_verify', {}).pop(name, None)
                return {'ok': True,
                        'msg': (f'NapCat 已经在运行，WebUI：{webui}\n\n'
                                f"HTTP：{ep['url']}\nWS：{ep['ws_url']}\n"
                                'HTTP/WS token 已分别写入实例配置。'),
                        'dir': str(target), 'webui': webui,
                        'onebot': ep}

            self._log(name, f'[控制台] 启动 NapCat：{launcher}', 'dim')
            account = str((cfg.get('scope', {}) or {}).get('account') or '').strip()
            quick = str(ob.get('napcat_quick_login', 'true')).strip().lower()
            quick = quick not in ('0', 'false', 'no', 'off', '否', '关')
            md5 = str(ob.get('napcat_quick_password_md5') or '').strip()
            plain = str(ob.get('napcat_quick_password') or '')
            from wanxiangge.napcat_autostart import build_launch_env
            env = build_launch_env(account, md5, plain)
            creation = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
            if launcher.suffix.lower() == '.bat':
                cmd = ['cmd.exe', '/c', str(launcher)]
            else:
                cmd = [str(launcher)]
            if quick and account.isdigit():
                cmd += ['-q', account]
            proc = subprocess.Popen(cmd, cwd=str(launcher.parent),
                                    env=env,
                                    creationflags=creation)
            webui = str(ob.get('napcat_webui') or self.NAPCAT_WEBUI).rstrip('/')
            up = self._wait_napcat_webui(webui)
            webbrowser.open(webui)
            try:
                ep = self._napcat_provision(cp, target, webui)
            except NapcatCaptchaRequired as exc:
                return {'ok': False, 'need_captcha': True,
                        'captcha_kind': exc.kind,
                        'captcha_url': exc.url, 'webui': webui,
                        'pid': proc.pid,
                        'msg': ('NapCat 密码登录需要完成 QQ 验证。'
                                '请在 WebUI 完成验证后点“重新检测”。')}
            except Exception as exc:
                return {'ok': False,
                        'msg': (f'NapCat 已启动（PID {proc.pid}），但 OneBot 自动配置失败：'
                                f'{type(exc).__name__}: {exc}\n\n'
                                '没有切换后端。请先在 WebUI 登录 QQ，再点一次。'),
                        'dir': str(target), 'webui': webui, 'pid': proc.pid}
            self._log(name, f'[控制台] NapCat 已接管 {ep.get("account")}，'
                             f'HTTP {ep["url"]} / WS {ep["ws_url"]}', 'dim')
            msg = (f'NapCat 已启动（PID {proc.pid}）并接管 {ep.get("account")}。\n\n'
                   f"HTTP：{ep['url']}\nWS：{ep['ws_url']}\n"
                   'HTTP/WS token 已分别写入实例配置。')
            if not up:
                msg += '\nWebUI 25 秒内还没响应，稍等后手动刷新。'
            return {'ok': True, 'msg': msg, 'dir': str(target),
                    'webui': webui, 'pid': proc.pid, 'onebot': ep}
        except Exception as exc:
            return {'ok': False,
                    'msg': f'NapCat 部署失败：{type(exc).__name__}: {exc}'}

    def onebot_configure(self, name: str) -> dict:
        """按后端配置/检查 OneBot：SnowLuma 走旧接管，NapCat/manual 只检查端点。"""
        name = str(name or '').strip()
        try:
            from wanxiangge import accounts, onebot_setup
            items, _ = accounts.load(HERE)
            target = next((a for a in items
                           if a.name.casefold() == name.casefold()), None)
            if target is None:
                return {'ok': False, 'msg': f'账号不存在：{name}', 'log': []}
            if not target.config.is_file():
                return {'ok': False,
                        'msg': f'配置文件不存在：{target.config}', 'log': []}
            from wanxiangge.config import Config
            from wanxiangge import onebot_backends
            cfg_obj = Config(target.config)
            if cfg_obj.onebot_backend != 'snowluma':
                ep = onebot_backends.endpoints(cfg_obj)
                if onebot_backends.health(cfg_obj):
                    return {'ok': True,
                            'msg': f'OneBot（{cfg_obj.onebot_backend}）已连接：'
                                   f'{ep["url"]}',
                            'log': []}
                return {'ok': False,
                        'msg': (f'当前后端是 {cfg_obj.onebot_backend}：'
                                '不会自动接管 SnowLuma。请先启动后端，并在'
                                '「修改配置 → OneBot」填好 '
                                'url / token / ws_url / ws_token。'),
                        'log': []}
            # suggest_ports 返回的就是**一对连号**端口（3200, 3201）：
            # 两个都试绑过，直接用，不能再 +1。
            http_port, ws_port = accounts.suggest_ports(HERE)
            self._log(target.name,
                      f'[控制台] 一键配置 OneBot（HTTP {http_port} / '
                      f'WS {ws_port}）…', 'dim')
            result = onebot_setup.configure(
                target.name, target.config,
                http_port=http_port, ws_port=ws_port,
                log=lambda m: self._log(target.name, f'[控制台] {m}', 'dim'))
            steps = result.get('steps') or []
            lines = []
            for step in steps:
                if not isinstance(step, dict):
                    continue
                mark = '✓' if step.get('ok') else '✗'
                detail = str(step.get('msg') or '').strip()
                text = f"{mark} {step.get('step') or ''}"
                lines.append(f'{text}：{detail}' if detail else text)
            ok = bool(result.get('ok'))
            if not lines:
                lines = [str(result.get('msg') or
                             ('配置完成' if ok else '配置失败'))]
            elif not ok and result.get('msg'):
                lines.append(str(result.get('msg')))
            self._log(target.name,
                      f"[控制台] OneBot 配置{'完成' if ok else '失败'}："
                      f"{result.get('msg') or ''}",
                      'dim' if ok else 'err')
            return {'ok': ok, 'msg': '\n'.join(lines), 'log': steps}
        except Exception as exc:
            return {'ok': False, 'msg': self._acc_error(exc), 'log': []}

    # ---------------- 同步 / 指令 / 目录 ----------------
    def sync(self, name: str):
        name = name or self.current
        p = _cfg_path(name)

        def work():
            self._log(name, '[控制台] 启动同步：Tulpa → OneBot → 核对 → 群列表',
                      'dim')
            try:
                from wanxiangge import startup
                r = startup.sync_account(
                    name, p, lambda m, *a: self._log(name, m, 'dim'))
                # 以前不看返回值，失败了也记「同步完成」，排查时白跑一趟。
                if isinstance(r, dict) and r.get('ok') is False:
                    self._log(name, '[控制台] 同步失败：'
                                    f'{r.get("error") or "未知原因"}', 'err')
                    return
                self._log(name, '[控制台] 同步完成', 'dim')
            except Exception as exc:
                self._log(name, f'[控制台] 同步失败：{exc}', 'err')

        threading.Thread(target=work, daemon=True).start()
        return {'ok': True}

    # ---------------- 控制台对话 ----------------
    def _ensure_mcp(self, name: str) -> dict:
        """确保当前实例的 MCP 连接可用；Tulpa 重启后旧 token 会失效。"""
        from wanxiangge.config import Config
        from wanxiangge.mcp_client import MCPClient
        cfg = Config(_cfg_path(name))
        if cfg.mcp_url and cfg.mcp_token:
            try:
                MCPClient(cfg.mcp_url, cfg.mcp_token).initialize()
                return {'ok': True, 'reused': True}
            except Exception:
                pass
        raw = self._cfg(name)
        scope = raw.get('scope', {}) or {}
        beh = raw.get('behavior', {}) or {}
        base = str(scope.get('tulpa_url') or 'http://127.0.0.1:7861').rstrip('/')
        account = str(scope.get('account') or '').strip()
        ids = []
        if account:
            ids += [f'{account}:group:{g.strip()}'
                    for g in str(beh.get('groups') or '').split(',') if g.strip()]
            ids += [f'{account}:direct:{f.strip()}'
                    for f in str(beh.get('friends') or '').split(',') if f.strip()]
        conn = build_connection(base, ids or None)
        url = mcp_url(base)
        update_config('scope', 'mcp_url', url, _cfg_path(name))
        update_config('scope', 'mcp_token', conn['token'], _cfg_path(name))
        self._log(name, '[控制台] 已重建 MCP 连接', 'dim')
        return {'ok': True, 'reused': False}

    def _chat_worker(self, name: str):
        worker = self._chat_workers.get(name)
        if worker is not None:
            return worker
        from wanxiangge.config import Config
        from wanxiangge.runner import InstructionWorker, load_prompt_texts
        self._ensure_mcp(name)
        cfg = Config(_cfg_path(name))
        persona, agents = load_prompt_texts(cfg)
        worker = InstructionWorker(
            cfg, log=lambda m: self._log(name, m, 'dim'),
            persona_text=persona, agents_text=agents)
        try:
            loader = self._ready_plugin_loader(name)
            chat_service = loader.services.get('console-chat')
            if chat_service is not None:
                worker.chat_service = chat_service
                worker.admin_ctx = chat_service.admin_ctx
                worker.chat_ctx = chat_service.chat_ctx
        except Exception as exc:
            self._log(name, f'[控制台] 对话插件加载失败：{exc}', 'err')
        self._chat_workers[name] = worker
        return worker

    def _console_chat_service(self, name: str):
        loader = self._ready_plugin_loader(name)
        service = loader.services.get('console-chat')
        if service is None:
            raise RuntimeError('控制台对话插件未加载')
        return service

    def chat_state(self, name: str):
        name = name or self.current
        try:
            service = self._console_chat_service(name)
            return {'ok': True, 'messages': service.chat_ctx.items(100)}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    def chat_send(self, name: str, text: str):
        name = name or self.current
        text = str(text or '').strip()
        if not text:
            return {'ok': False, 'msg': '消息是空的'}
        try:
            with self._chat_lock:
                mcp = self._ensure_mcp(name)
                if name in self._chat_workers and not mcp.get('reused'):
                    self._chat_workers.pop(name, None)
                worker = self._chat_worker(name)
                reply = worker.chat_reply(
                    text, owner=str(self._cfg(name).get('scope', {})
                                    .get('account') or ''))
            return {'ok': True, 'reply': reply}
        except Exception as exc:
            msg = f'{type(exc).__name__}: {exc}'
            self._log(name, f'[控制台] 对话失败：{msg}', 'err')
            return {'ok': False, 'msg': msg}

    def chat_clear(self, name: str):
        name = name or self.current
        try:
            self._console_chat_service(name).chat_ctx.clear()
            return {'ok': True}
        except Exception as exc:
            return {'ok': False, 'msg': str(exc)}

    def instruction(self, name: str, text: str):
        text = (text or '').strip()
        if not text:
            return {'ok': False, 'msg': '指令是空的'}
        try:
            from wanxiangge.config import Config
            from wanxiangge.instruction import InstructionQueue
            queue = InstructionQueue(Config(_cfg_path(name)).data_dir())
            job = queue.submit(text, source='控制台')
            self._log(name, f'[控制台] 指令已投递：{text[:40]}', 'dim')
            return {'ok': True, 'job': job}
        except Exception as exc:
            msg = f'{type(exc).__name__}: {exc}'
            self._log(name, f'[控制台] 指令投递失败：{msg}', 'err')
            return {'ok': False, 'msg': msg}

    def instruction_list(self, name: str, limit: int = 20):
        """最近的指令：排队中的 + 已完成的（新的在前）。"""
        name = name or self.current
        try:
            from wanxiangge.config import Config
            from wanxiangge.instruction import InstructionQueue
            q = InstructionQueue(Config(_cfg_path(name)).data_dir())
            q._ensure()
            rows = []

            def read(p: Path, status: str, source: dict | None = None):
                try:
                    data = json.loads(p.read_text('utf-8'))
                except (OSError, json.JSONDecodeError):
                    return
                item = {
                    'id': str(data.get('id') or p.stem),
                    'status': status,
                    'text': str(data.get('text') or ''),
                    'reply': str(data.get('reply') or ''),
                    'error': str(data.get('error') or ''),
                    'ok': bool(data.get('ok', True)),
                    'at': float(data.get('at') or 0),
                }
                if source:
                    item['source'] = source
                rows.append(item)

            for f in sorted(q.outbox.glob('*.json'),
                            key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
                read(f, 'done')
            for f in sorted(q.inbox.glob('*.json'),
                            key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
                read(f, 'pending')
            rows.sort(key=lambda r: r['at'] or 0, reverse=True)
            for r in rows:
                r['time'] = (time.strftime('%m-%d %H:%M:%S',
                                           time.localtime(r['at']))
                             if r['at'] else '')
            return {'ok': True, 'jobs': rows[:limit],
                    'pending': q.pending()}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    def repair_snowluma(self, name: str):
        """一键修复：重置 SnowLuma 的 WebUI 密码（会重启 SnowLuma）。"""
        name = name or self.current
        try:
            from wanxiangge.config import Config
            if Config(_cfg_path(name)).onebot_backend != 'snowluma':
                return {'ok': False,
                        'msg': '当前不是 SnowLuma 后端，没有可修复的 WebUI 密码'}
            from wanxiangge import snowluma_launcher as sl
            self._log(name, '[控制台] 开始修复 SnowLuma WebUI 密码…', 'dim')
            r = sl.repair_webui_password(
                log=lambda m: self._log(name, f'[控制台] {m}', 'dim'))
            self._log(name, f"[控制台] {r.get('msg')}",
                      'dim' if r.get('ok') else 'err')
            return r
        except Exception as exc:
            msg = f'{type(exc).__name__}: {exc}'
            self._log(name, f'[控制台] 修复失败：{msg}', 'err')
            return {'ok': False, 'msg': msg}

    # ---------------- 网页配置 ----------------
    @staticmethod
    def _ws_from_http(url: str) -> str:
        url = (url or '').strip().rstrip('/')
        if url.startswith('https://'):
            base = 'wss://' + url[len('https://'):]
        elif url.startswith('http://'):
            base = 'ws://' + url[len('http://'):]
        else:
            return ''
        head, sep, port = base.rpartition(':')
        return f'{head}:{int(port) + 1}' if sep and port.isdigit() else base

    def _voice_cfg(self):
        cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
        try:
            cfg.read(VOICE_CONFIG, encoding='utf-8')
        except Exception:
            pass
        return cfg

    def config_state(self, name: str):
        name = name or self.current
        try:
            cp = _cfg_path(name)
            cfg = read_config(cp)
            vcfg = self._voice_cfg()
            llm = cfg.get('llm', {}) or {}
            ob = cfg.get('onebot', {}) or {}
            scope = cfg.get('scope', {}) or {}
            beh = cfg.get('behavior', {}) or {}
            safe = cfg.get('safety', {}) or {}
            web = cfg.get('web', {}) or {}
            enabled = str(web.get('enabled', 'false')).lower() in (
                '1', 'true', 'yes', 'on')
            web_mode = ('off' if not enabled else
                        'always' if str(web.get('mode', '')).lower() == 'always'
                        else 'fallback')
            vmode = str(vcfg.get('general', 'mode', fallback='auto')).strip().lower()
            return {
                'ok': True, 'name': name, 'config_path': str(cp),
                'tulpa_url': str(scope.get('tulpa_url') or ''),
                'onebot_backend': str(ob.get('backend') or 'napcat'),
                'onebot_url': str(ob.get('url') or ''),
                'onebot_token': str(ob.get('token') or ''),
                'onebot_ws_url': str(ob.get('ws_url') or ''),
                'onebot_ws_token': str(ob.get('ws_token') or ''),
                'napcat_dir': str(ob.get('napcat_dir') or ''),
                'napcat_webui': str(ob.get('napcat_webui') or ''),
                'napcat_quick_password_md5': str(
                    ob.get('napcat_quick_password_md5') or ''),
                'napcat_quick_password': str(
                    ob.get('napcat_quick_password') or ''),
                'api_key': str(llm.get('api_key') or ''),
                'reasoning_effort': str(llm.get('reasoning_effort') or 'off'),
                'reasoning_effort_instruction': str(
                    llm.get('reasoning_effort_instruction') or 'off'),
                'web_mode': web_mode,
                'owner_qq': str(beh.get('owner_qq') or ''),
                'dry_run': str(safe.get('dry_run', 'true')).lower() in (
                    '1', 'true', 'yes', 'on'),
                'voice': {
                    'mode': vmode if vmode in ('auto', 'edge', 'off') else 'auto',
                    'key': str(vcfg.get('aliyun', 'api_key', fallback='')),
                    'name': str(vcfg.get('aliyun', 'voice', fallback='')),
                    'instruct': str(vcfg.get('aliyun', 'instruct', fallback='')),
                },
                'running': self._running(name),
            }
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    def config_save(self, name: str, data: dict | None = None):
        """网页配置保存：写本机 config.ini + voice/config.ini。"""
        name = name or self.current
        d = data or {}
        tulpa = str(d.get('tulpa_url') or '').strip().rstrip('/')
        ob_url = str(d.get('onebot_url') or '').strip().rstrip('/')
        ob_backend = str(d.get('onebot_backend') or 'napcat').strip().lower()
        if ob_backend not in ('snowluma', 'napcat', 'manual'):
            ob_backend = 'napcat'
        ob_ws_url = str(d.get('onebot_ws_url') or '').strip().rstrip('/')
        napcat_dir = str(d.get('napcat_dir') or '').strip()
        napcat_webui = str(d.get('napcat_webui') or '').strip().rstrip('/')
        napcat_password_md5 = str(
            d.get('napcat_quick_password_md5') or '').strip()
        napcat_password = str(d.get('napcat_quick_password') or '')
        api_key = str(d.get('api_key') or '').strip()
        problems = []
        if not tulpa:
            problems.append('Tulpa 地址没填')
        if not ob_url:
            problems.append('OneBot 地址没填')
        if ob_backend in ('napcat', 'manual') and not ob_ws_url:
            problems.append('这个后端必须填 OneBot WS 地址（ws_url）')
        if ob_ws_url and not (ob_ws_url.startswith('ws://')
                              or ob_ws_url.startswith('wss://')):
            problems.append('OneBot WS 地址必须以 ws:// 或 wss:// 开头')
        if not api_key or api_key.startswith('在这里填'):
            problems.append('模型 API Key 没填')
        if problems:
            return {'ok': False, 'msg': '；'.join(problems)}

        warning = ''
        # 1) 先把 OneBot 写进 Tulpa；Tulpa 没开只提醒，不耽误存本地
        try:
            body = {'sender_url': ob_url,
                    'sender_token': str(d.get('onebot_token') or '').strip()}
            ws_url = ob_ws_url
            if not ws_url and ob_backend == 'snowluma':
                ws_url = self._ws_from_http(ob_url)
            if ws_url:
                body['events_url'] = ws_url
                ws_token = str(d.get('onebot_ws_token') or '').strip()
                if ws_token:
                    body['events_token'] = ws_token
            code, payload = _request_json(
                f'{tulpa}/api/desktop/settings', 'PUT', body,
                headers={'x-chatweave-ui': '1'})
            if code != 200:
                detail = (payload.get('detail') if isinstance(payload, dict)
                          else str(payload))
                warning = f'写进 Tulpa 失败：{detail}（本地配置已保存）'
        except Exception as exc:
            warning = f'连不上 Tulpa：{exc}（OneBot 没写进去，本地配置已保存）'

        # 2) 本机 config.ini：逐键改，保留注释
        cp = _cfg_path(name)
        try:
            from wanxiangge import ini_util
            text = cp.read_text('utf-8-sig')
            web = str(d.get('web_mode') or 'fallback')
            updates = [
                ('scope', 'tulpa_url', tulpa),
                ('onebot', 'backend', ob_backend),
                ('onebot', 'url', ob_url),
                ('onebot', 'token', str(d.get('onebot_token') or '').strip()),
                ('onebot', 'ws_url', ob_ws_url),
                ('onebot', 'ws_token', str(d.get('onebot_ws_token') or '').strip()),
                ('onebot', 'napcat_dir', napcat_dir),
                ('onebot', 'napcat_webui', napcat_webui),
                ('onebot', 'napcat_quick_password_md5',
                 napcat_password_md5),
                ('onebot', 'napcat_quick_password', napcat_password),
                ('llm', 'api_key', api_key),
                ('llm', 'reasoning_effort',
                 str(d.get('reasoning_effort') or 'off').strip()),
                ('llm', 'reasoning_effort_instruction',
                 str(d.get('reasoning_effort_instruction') or 'off').strip()),
                ('web', 'enabled', 'false' if web == 'off' else 'true'),
                ('web', 'mode', 'always' if web == 'always' else 'fallback'),
                ('behavior', 'owner_qq', str(d.get('owner_qq') or '').strip()),
                ('safety', 'dry_run', 'true' if d.get('dry_run') else 'false'),
            ]
            text = ini_util.set_many(text, updates)
            ini_util.write_text_atomic(cp, text)
        except Exception as exc:
            return {'ok': False, 'msg': f'写 config.ini 失败：{exc}'}

        # 3) 语音配置（全局 voice/config.ini）
        try:
            vmode = str(d.get('voice_mode') or 'auto').strip()
            if vmode not in ('auto', 'edge', 'off'):
                vmode = 'auto'
            vcfg = self._voice_cfg()
            for sec in ('general', 'aliyun'):
                if not vcfg.has_section(sec):
                    vcfg.add_section(sec)
            vcfg.set('general', 'mode', vmode)
            if not vcfg.has_option('general', 'fallback_edge_tts'):
                vcfg.set('general', 'fallback_edge_tts', 'true')
            if not vcfg.has_option('general', 'max_chars'):
                vcfg.set('general', 'max_chars', '500')
            vcfg.set('aliyun', 'api_key',
                     str(d.get('voice_key') or '').strip())
            vname = str(d.get('voice_name') or '').strip()
            if vname:
                vcfg.set('aliyun', 'voice', vname)
            vcfg.set('aliyun', 'instruct',
                     str(d.get('voice_instruct') or '').strip())
            if not vcfg.has_option('aliyun', 'model'):
                vcfg.set('aliyun', 'model', 'cosyvoice-v3-flash')
            VOICE_CONFIG.parent.mkdir(parents=True, exist_ok=True)
            tmp = VOICE_CONFIG.with_name(VOICE_CONFIG.name + '.tmp')
            with tmp.open('w', encoding='utf-8') as fh:
                vcfg.write(fh)
            tmp.replace(VOICE_CONFIG)
        except Exception as exc:
            warning = (warning + '；' if warning else '') + f'语音配置没写成：{exc}'

        self._log(name, '[控制台] 网页配置已保存', 'dim')
        return {'ok': True, 'state': self.config_state(name),
                'msg': '配置已保存' + ('，但有提醒' if warning else ''),
                'warning': warning}

    def config_test(self, name: str, kind: str, data: dict | None = None):
        """测试 Tulpa / OneBot / 模型 / 语音；data 用当前输入，不要求先保存。"""
        name = name or self.current
        d = data or {}
        cfg = read_config(_cfg_path(name))
        kind = str(kind or '')
        try:
            if kind == 'tulpa':
                base = str(d.get('tulpa_url') or '').strip().rstrip('/')
                if not base:
                    return {'ok': False, 'msg': '先填 Tulpa 地址'}
                code, payload = _request_json(base + '/api/desktop/status')
                if code != 200:
                    return {'ok': False, 'msg': f'Tulpa 返回 HTTP {code}'}
                info = payload if isinstance(payload, dict) else {}
                mcp_ok = bool((info.get('settings') or {}).get('sender_url'))
                return {'ok': True,
                        'msg': f"Tulpa {info.get('version', '?')} 正常"
                               + ('' if mcp_ok else '（OneBot 还没配）')}

            if kind == 'onebot':
                url = str(d.get('onebot_url') or '').strip().rstrip('/')
                token = str(d.get('onebot_token') or '').strip()
                if not url:
                    return {'ok': False, 'msg': '先填 OneBot 地址'}
                code, payload = _request_json(
                    url + '/get_login_info', 'POST', {},
                    headers={'Authorization': f'Bearer {token}'}, timeout=6)
                if code == 401:
                    return {'ok': False, 'msg': 'OneBot 连上了，但 token 不对（401）'}
                data2 = payload.get('data') if isinstance(payload, dict) else None
                if code == 200 and isinstance(data2, dict):
                    return {'ok': True,
                            'msg': f"OneBot 已连接：{data2.get('nickname') or '?'}"
                                   f"（{data2.get('user_id')}）"}
                return {'ok': False, 'msg': f'OneBot 返回 HTTP {code}：'
                                            f'{str(payload)[:100]}'}

            if kind == 'llm':
                key = str(d.get('api_key') or '').strip()
                if not key or key.startswith('在这里填'):
                    return {'ok': False, 'msg': '先填 API Key'}
                llm = cfg.get('llm', {}) or {}
                base = str(llm.get('api_base') or 'https://api.deepseek.com/v1')
                model = str(llm.get('model') or 'deepseek-chat')
                code, payload = _request_json(
                    base.rstrip('/') + '/chat/completions', 'POST',
                    {'model': model,
                     'messages': [{'role': 'user', 'content': 'hi'}],
                     'max_tokens': 4},
                    headers={'Authorization': f'Bearer {key}'}, timeout=25)
                if code == 200:
                    return {'ok': True, 'msg': f'模型可用（{model}）'}
                detail = payload.get('error') if isinstance(payload, dict) else payload
                return {'ok': False, 'msg': f'模型返回 HTTP {code}：{str(detail)[:120]}'}

            if kind == 'voice':
                mode = str(d.get('voice_mode') or 'auto').strip()
                key = str(d.get('voice_key') or '').strip()
                if mode == 'off':
                    return {'ok': False, 'msg': '语音已关闭（配置里选的）'}
                try:
                    import edge_tts  # noqa: F401
                    edge = True
                except ImportError:
                    edge = False
                if mode != 'edge' and key:
                    try:
                        loader = self._ready_plugin_loader(name)
                        voice_service = loader.services.get('voice')
                        if (voice_service is not None
                                and voice_service._engine() is not None):
                            return {'ok': True, 'msg': 'CosyVoice 可用'}
                    except Exception:
                        pass
                if edge:
                    return {'ok': True, 'msg': 'Edge TTS 可用'}
                return {'ok': False, 'msg': '没装 edge-tts，也没有可用的 CosyVoice'}

            return {'ok': False, 'msg': f'不认识的测试类型：{kind}'}
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    # ---------------- 关系网 ----------------
    def _relations_center(self, name: str):
        cfg = read_config(_cfg_path(name))
        scope = cfg.get('scope', {}) or {}
        beh = cfg.get('behavior', {}) or {}
        account = str(scope.get('account') or '').strip()
        owner = str(beh.get('owner_qq') or '').split(',')[0].strip()
        return account, owner, name

    def _relations_meta(self, name: str):
        cfg = read_config(_cfg_path(name))
        scope = cfg.get('scope', {}) or {}
        beh = cfg.get('behavior', {}) or {}
        account = str(scope.get('account') or '').strip()
        owners = [x.strip() for x in str(beh.get('owner_qq') or '')
                  .replace('，', ',').split(',') if x.strip()]
        owner = owners[0] if owners else ''
        selected = [x.strip() for x in str(beh.get('groups') or '').split(',')
                    if x.strip()]
        return account, owner, owners, selected

    def _onebot_admin_roles(self, name: str, group_ids: list[str]):
        """从 OneBot 拉群成员角色，返回 ({群id: {uid: {role,name}}}, {uid: {...}})。

        失败/没开 OneBot 时返回空表，不影响关系网；结果缓存 90 秒。
        """
        cfg = self._cfg(name)
        ob = cfg.get('onebot', {}) or {}
        base = str(ob.get('url') or '').rstrip('/')
        token = str(ob.get('token') or '').strip()
        if not base or not group_ids:
            return {}, {}
        key = (base, tuple(group_ids))
        now = time.time()
        cache = getattr(self, '_admin_cache', None)
        if cache is None:
            cache = self._admin_cache = {}
        cached = cache.get(key)
        if cached and now - cached[0] < 90:
            return cached[1], cached[2]

        def probe(gid: str):
            headers = {'Authorization': f'Bearer {token}'} if token else {}
            try:
                code, data = _request_json(
                    base + '/get_group_member_list', 'POST',
                    {'group_id': int(gid)}, headers=headers, timeout=2.0)
            except Exception:
                return gid, {}
            if code != 200 or not isinstance(data, dict):
                return gid, {}
            found = {}
            for m in (data.get('data') or []):
                if not isinstance(m, dict):
                    continue
                role = str(m.get('role') or '')
                uid = str(m.get('user_id') or '').strip()
                if role not in ('owner', 'admin') or not uid:
                    continue
                found[uid] = {
                    'role': role,
                    'name': str(m.get('card') or m.get('nickname') or uid),
                }
            return gid, found

        per_group: dict[str, dict] = {}
        all_roles: dict[str, dict] = {}
        try:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=min(4, len(group_ids))) as pool:
                for gid, found in pool.map(probe, group_ids):
                    if not found:
                        continue
                    per_group[gid] = found
                    for uid, meta in found.items():
                        item = all_roles.setdefault(
                            uid, {'role': meta['role'], 'name': meta['name'],
                                  'groups': set()})
                        item['groups'].add(gid)
                        if meta['role'] == 'owner':
                            item['role'] = 'owner'
        except Exception:
            pass
        self._admin_cache[key] = (now, per_group, all_roles)
        return per_group, all_roles

    @staticmethod
    def _merge_admin_roles(graph: dict, roles: dict, group_id: str = '') -> dict:
        """把 OneBot 群主/管理员补进图里：已发言的标 admin，没发言的补节点。"""
        if not graph or not roles:
            return graph
        center = (graph.get('center') or {}).get('id', '')
        by_id = {n.get('id'): n for n in (graph.get('nodes') or [])}
        for uid, meta in roles.items():
            if not uid or uid == center:
                continue
            role = str(meta.get('role') or 'admin')
            name = str(meta.get('name') or uid)
            node = by_id.get(uid)
            if node:
                node['admin'] = True
                node['role'] = role
                continue
            groups = meta.get('groups') or ([group_id] if group_id else [])
            node = {
                'id': uid, 'name': name, 'count': 0, 'groups': sorted(groups),
                'last': 0, 'center': False, 'admin': True, 'role': role,
            }
            graph.setdefault('nodes', []).append(node)
            graph.setdefault('edges', []).append({
                'a': center, 'b': uid,
                'label': '群主' if role == 'owner' else '群管理员',
                'detail': 'OneBot 群成员角色',
                'kind': 'center', 'weight': 0,
            })
            by_id[uid] = node
        return graph

    def _relations_graphs(self, name: str):
        """每个已知的群一张图（不只勾选接话的），外加跨群汇总图。"""
        from wanxiangge import relations as rel
        base = _cfg_path(name).parent
        account, owner, owners, selected = self._relations_meta(name)
        cname = name

        name_map = {}
        ids = list(selected)
        for item in getattr(self, 'groups', {}).get(name, []):
            gid = str(item.get('id', '')).split(':')[-1]
            if gid:
                name_map[gid] = str(item.get('name') or gid)
                if gid not in ids:
                    ids.append(gid)

        per_group, all_roles = self._onebot_admin_roles(name, ids)
        cross_admins = set(owners) | set(all_roles)
        cross = rel.build_graph(base, owner_qq=owner,
                                center_account=account, center_name=cname,
                                admins=sorted(cross_admins))
        cross = self._merge_admin_roles(cross, all_roles)
        groups = []
        for gid in ids:
            group_admins = set(owners) | set(per_group.get(gid, {}))
            g = rel.build_graph(base, owner_qq=owner,
                                center_account=account, center_name=cname,
                                group=gid, admins=sorted(group_admins))
            g = self._merge_admin_roles(g, per_group.get(gid, {}), gid)
            g['group_id'] = gid
            g['group_name'] = name_map.get(gid, gid)
            groups.append(g)
        return cross, groups

    @staticmethod
    def _relations_payload(cross: dict, groups: list[dict], **extra) -> dict:
        data = {
            'ok': True,
            'center': cross.get('center'),
            'nodes': cross.get('nodes') or [],
            'edges': cross.get('edges') or [],
            'cross': cross,
            'groups': groups,
            'message_count': cross.get('message_count', 0),
            'source': extra.pop('source', 'local'),
        }
        data.update(extra)
        return data

    def relations_state(self, name: str):
        """每个群一张关系图 + 一张跨群图（本地统计，不调模型）。"""
        name = name or self.current
        try:
            cross, groups = self._relations_graphs(name)
            if not cross.get('nodes') and not groups:
                return {'ok': True, 'center': None, 'nodes': [], 'edges': [],
                        'groups': [], 'cross': {}, 'msg': '还没有可用的本地聊天记录'}
            return self._relations_payload(cross, groups)
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    def relations_generate(self, name: str):
        """给跨群图生成具体关系描述（群图保留本地统计）。"""
        name = name or self.current
        try:
            from wanxiangge import relations as rel
            base = _cfg_path(name).parent
            cfg = read_config(_cfg_path(name))
            cross, groups = self._relations_graphs(name)
            if not cross.get('nodes'):
                return {'ok': False, 'msg': '没有本地聊天记录，先生成不了关系网'}
            llm = cfg.get('llm', {}) or {}
            key = str(llm.get('api_key') or '').strip()
            if not key:
                return {'ok': False, 'msg': '没有配置模型 API Key'}
            base_url = str(llm.get('api_base') or 'https://api.deepseek.com/v1')
            model = str(llm.get('model') or 'deepseek-chat')
            messages = rel.load_messages(base)
            payload = rel.prompt_payload(cross, messages)
            prompt = rel.describe_prompt(payload)
            body = {'model': model, 'temperature': 0.3, 'max_tokens': 2200,
                    'response_format': {'type': 'json_object'},
                    'messages': [{'role': 'user', 'content': prompt}]}
            code, data = _request_json(
                base_url.rstrip('/') + '/chat/completions', 'POST', body,
                headers={'Authorization': f'Bearer {key}'}, timeout=60)
            if code != 200:
                body.pop('response_format', None)
                code, data = _request_json(
                    base_url.rstrip('/') + '/chat/completions', 'POST', body,
                    headers={'Authorization': f'Bearer {key}'}, timeout=60)
            if code != 200:
                detail = data.get('error') if isinstance(data, dict) else data
                return {'ok': False, 'msg': f'模型返回 HTTP {code}：{str(detail)[:120]}'}
            content = ''
            try:
                content = data['choices'][0]['message']['content'] or ''
            except (KeyError, IndexError, TypeError):
                pass
            text = content.strip()
            if text.startswith('```'):
                text = text.strip('`')
                text = text.split('\n', 1)[1] if '\n' in text else text
            try:
                parsed = json.loads(text)
            except ValueError:
                m = __import__('re').search(r'\{.*\}', text, __import__('re').S)
                parsed = json.loads(m.group(0)) if m else {}
            rel.apply_labels(cross, parsed)
            self._log(name, f'[控制台] 跨群关系网已生成（{len(cross.get("nodes", []))} 人）', 'dim')
            return self._relations_payload(cross, groups, source='model')
        except Exception as exc:
            return {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

    def open_knowledge(self, name: str):
        try:
            from wanxiangge.config import Config
            kd = Config(_cfg_path(name)).knowledge_dir()
            kd.mkdir(parents=True, exist_ok=True)
            os.startfile(str(kd))
            return {'ok': True}
        except Exception as exc:
            return {'ok': False, 'msg': str(exc)}

    def open_config(self, name: str):
        p = _cfg_path(name)
        try:
            subprocess.Popen([sys.executable, str(HERE / 'setup_gui.pyw'),
                              '--config', str(p)], cwd=str(HERE))
            return {'ok': True}
        except Exception as exc:
            return {'ok': False, 'msg': str(exc)}

    def quit(self):
        for name, proc in list(self.procs.items()):
            try:
                proc.terminate()
            except Exception:
                pass
        os._exit(0)

    # ---------------- 窗口 ----------------
    def run(self) -> int:
        import webview
        index = UI_DIR / 'index.html'
        if not index.exists():
            raise SystemExit(f'缺少界面文件：{index}')
        url = str(index) + (os.environ.get('CONSOLE_WEB_HASH', '') or '')
        webview.create_window(
            '万象阁 · 明镜台 「alphaV0.2.0」', url=url, js_api=self,
            width=1600, height=1000, min_size=(1100, 700),
            resizable=True, background_color='#0d1017')
        webview.start(debug=False)
        return 0


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass
    return Bridge().run()


if __name__ == '__main__':
    sys.exit(main())
