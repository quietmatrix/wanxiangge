# -*- coding: utf-8 -*-
"""qq-autochat 配置界面 —— 一次把 Tulpa、OneBot、模型 Key 都配好。

为什么不分散到几个窗口
----------------------
用户不用理解「谁连谁」：
    OneBot  跟 QQ 说话
    Tulpa   坐在 OneBot 和本程序之间
    本程序   决定说什么

他们只需要知道「填好这几格，点测试，绿了就下一步」。

这里做四件事：
    ① Tulpa 地址        —— 找到 Tulpa
    ② OneBot 地址/token —— 写进 Tulpa（本程序不直连 OneBot）
    ③ 模型 Key          —— 写进本程序（本程序自己调模型）
    ④ 保存 + 测试

群、人格、节奏不在这里配。那些等程序跑起来在控制台里调，
那时候用户已经看得见实际效果，调这些才有意义。

配置原文默认不展开。想手改就点「查看并修改原文」。
"""

from __future__ import annotations

import configparser
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import tkinter as tk
from tkinter import messagebox, ttk

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
CONFIG = HERE / 'config.ini'
VOICE_CONFIG = HERE.parent / 'voice' / 'config.ini'

# 账号清单的唯一入口。accounts 不 import tkinter / panel，可以安全放在顶层；
# 主窗口只加一个按钮，账号相关的读写全在 accounts.py 里。
from qq_autochat import accounts, ini_util

# --config 指定要编辑哪一份配置。
#
# 为什么需要：控制台有多个实例（实例\知镜、实例\鉴镜），每个一份
# config.ini。以前面板是把实例配置**复制到根 config.ini** 再打开这个
# 窗口，关窗后写回。窗口被强杀就写不回去，根配置会停在临时状态。
# 现在直接传路径，谁的就是谁的，不碰根配置。
if '--config' in sys.argv:
    _i = sys.argv.index('--config')
    if _i + 1 < len(sys.argv):
        _p = Path(sys.argv[_i + 1])
        CONFIG = _p if _p.is_absolute() else (HERE / _p)

DEFAULT_TEXT = """\
[llm]
api_key = 在这里填你的 API Key
api_base = https://api.deepseek.com/v1
model = deepseek-chat
max_tokens = 400
temperature = 0.9

[onebot]
url = http://127.0.0.1:3000
token =

[behavior]
groups =
owner_qq =
persona = persona.md
mode = natural
context_messages = 30
wait_seconds = 120

[context]
source = both
recent = 50
summary_attach = 10
compress_threshold = 30
compress_keep_recent = 50
compress_batch = 100

[scope]
tulpa_url = http://127.0.0.1:7861
mcp_url =
mcp_token =
account =
scope_groups =
persona_preset =

[safety]
send_enabled = true
dry_run = true
daily_cap = 200
"""


class SetupWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title('QQ-autochat控制台 「alphaV0.1.6」 · 配置')
        root.geometry('660x790')
        root.minsize(620, 700)

        self.dirty = False
        self.syncing = False
        self.show_raw = False
        self.busy = False
        self.snow_busy = False          # 正在等 SnowLuma 登录
        self.snow_cancel = False        # 用户点了取消
        self._proc_snow = None
        self.vars: dict[str, tk.StringVar] = {}

        self._build()
        self.load()
        root.protocol('WM_DELETE_WINDOW', self.on_close)
        # 界面上来先检查 Tulpa：打包版里 Tulpa 是跟着走的，
        # 用户不该为了配置它先去学怎么启动 Tulpa。
        self.root.after(200, self.ensure_tulpa)

    # ---------- Tulpa ----------
    def ensure_tulpa(self):
        """Tulpa 没起来就拉起来。已经在跑就只更新状态。"""
        try:
            from qq_autochat import tulpa_launcher
        except Exception:
            return
        if tulpa_launcher.alive():
            self._mark('test_tulpa', True, 'Tulpa 已在运行')
            self.ensure_mcp()
            if not (HERE / 'tulpa').exists():
                self._mark('test_tulpa', True,
                           'Tulpa 已在运行（外部实例）')
            return

        self._mark('test_tulpa', False, 'Tulpa 没起来，正在启动…')

        def work():
            ok = tulpa_launcher.ensure(log=lambda m: None)
            msg = 'Tulpa 已启动' if ok else 'Tulpa 起不来，看看 tulpa\\tulpa.log'
            self.root.after(0, lambda: self._mark('test_tulpa', ok, msg))
            if ok:
                self.root.after(0, lambda: self.vars['tulpa_url'].set(
                    'http://127.0.0.1:7861'))
                self.root.after(300, self.ensure_mcp)
        threading.Thread(target=work, daemon=True).start()

    def ensure_mcp(self):
        """确保 Tulpa 的 MCP 服务开着。

        打包版刚解压时 MCP 是关的（enabled=False）。控制台靠 MCP 跟 Tulpa
        说话，不开就什么都做不了，用户也看不到原因。所以这里主动开。

        MCP 端口存在 Tulpa 自己的数据库里，这里只负责把开关打开——
        端口沿用 Tulpa 里已有的值，不改。
        """
        def work():
            try:
                code, data = self._tulpa('GET', '/api/mcp')
            except RuntimeError:
                return
            if code != 200 or not isinstance(data, dict):
                return
            if data.get('running'):
                self.root.after(0, lambda: self._mark(
                    'mcp', True, f'已开在 {data.get("port")}'))
                return
            port = data.get('port') or 18777
            try:
                code, res = self._tulpa('PUT', '/api/mcp',
                                        {'enabled': True, 'port': port},
                                        write=True)
            except RuntimeError as exc:
                self.root.after(0, lambda: self._mark('mcp', False, str(exc)))
                return
            if code == 200 and isinstance(res, dict) and res.get('running'):
                self.root.after(0, lambda: self._mark(
                    'mcp', True, f'已开在 {res.get("port")}'))
            else:
                msg = (res.get('error') if isinstance(res, dict) else str(res))
                self.root.after(0, lambda: self._mark(
                    'mcp', False, msg or f'开不起来 HTTP {code}'))
        threading.Thread(target=work, daemon=True).start()

    # ---------- 界面 ----------
    def _build(self):
        pad = dict(padx=16, pady=4)

        head = tk.Frame(self.root)
        head.pack(fill='x', **pad)
        tk.Label(head, text='按顺序填，每项右边点「测试」变绿就对了。',
                 anchor='w', fg='#444',
                 font=('Microsoft YaHei UI', 9)).pack(side='left')
        self.state = tk.Label(head, text='', anchor='e',
                              font=('Microsoft YaHei UI', 9))
        self.state.pack(side='right')

        # 配置项越加越多，660x1020 也放不下了：body 放进 Canvas 里滚动。
        # 底部保存按钮和配置原文留在滚动区外，随时能点到。
        scroll_host = tk.Frame(self.root)
        scroll_host.pack(fill='both', expand=True, **pad)
        self.body_canvas = tk.Canvas(scroll_host, highlightthickness=0, bd=0)
        body_scroll = ttk.Scrollbar(scroll_host, orient='vertical',
                                    command=self.body_canvas.yview)
        self.body_canvas.configure(yscrollcommand=body_scroll.set)
        body_scroll.pack(side='right', fill='y')
        self.body_canvas.pack(side='left', fill='both', expand=True)
        body = tk.Frame(self.body_canvas)
        self.body_window = self.body_canvas.create_window(
            (0, 0), window=body, anchor='nw')
        body.bind('<Configure>', self._on_body_configure)
        self.body_canvas.bind('<Configure>', self._on_canvas_configure)
        self.body_canvas.bind('<Enter>', self._bind_body_wheel)
        self.body_canvas.bind('<Leave>', self._unbind_body_wheel)

        # ---- ① Tulpa ----
        self._section(body, '① Tulpa')
        self._field(body, 'tulpa_url', 'Tulpa 地址', 'http://127.0.0.1:7861',
                    'Tulpa 界面跑在哪个地址，一般本机 7861')
        self._test_row(body, '测试 Tulpa', self.test_tulpa)
        # MCP 要开着控制台才能用，这里显示状态，上面会自动开
        self._test_row(body, '', None, key='mcp')

        # ---- ② OneBot（用包里带的 SnowLuma）----
        self._section(body, '② OneBot（包里的 SnowLuma）')
        self._field(body, 'onebot_url', 'OneBot 地址', 'http://127.0.0.1:3000',
                    'SnowLuma 的 HTTP 端口，一般 3000')
        self._field(body, 'onebot_token', 'OneBot token', '',
                    'HTTP 服务的 Token', secret=True)
        self._field(body, 'onebot_ws_token', 'WS token', '',
                    'WebSocket 服务的 Token。跟 HTTP 是两个独立节点、独立 token，'
                    '一键接管会自动生成', secret=True)

        srow = tk.Frame(body)
        srow.pack(fill='x', pady=(8, 0))
        self.btn_snow = tk.Button(srow, text='一键接管 SnowLuma',
                                  command=self.start_snowluma, width=20)
        self.btn_snow.pack(side='left')
        self.btn_repair = tk.Button(srow, text='一键修复密码',
                                    command=self.repair_snow, width=14)
        self.btn_repair.pack(side='left', padx=(6, 0))
        self.lbl_snow = tk.Label(srow, text='', anchor='w', justify='left',
                                 wraplength=620,
                                 font=('Microsoft YaHei UI', 9))
        self.lbl_snow.pack(side='left', padx=8)

        self._test_row(body, '测试 OneBot', self.test_onebot)

        # ---- ③ 模型 ----
        self._section(body, '③ 模型')
        self._field(body, 'api_key', 'API Key', '在这里填你的 API Key',
                    'DeepSeek 等 OpenAI 兼容接口的密钥', secret=True)
        self._test_row(body, '测试模型', self.test_llm)
        self._choice(body, 'reasoning_effort', '推理强度',
                     ['off', 'low', 'medium', 'high'],
                     '聊天用。off 最快最省；开了会先想一会儿再答，'
                     'token 约 2–3 倍。改完重启 runner 生效')
        self._choice(body, 'reasoning_effort_instruction', '指令推理',
                     ['off', 'low', 'medium', 'high'],
                     '控制台指令 / 考勤统计用。群里接话建议 off，'
                     '指令可以给 high；留空跟聊天那档一致')
        self._choice(body, 'web_mode', '联网',
                     ['关', '本地查不到再联网', '总是允许'],
                     '默认「本地查不到再联网」：先查知识库，查不到才上网。'
                     '服务端执行，只算 token（约 8k/次）')

        # ---- ④ 语音（全局，写 voice/config.ini）----
        self._section(body, '④ 语音（/talk 与快捷语音）')
        self._choice(body, 'voice_mode', '语音合成',
                     ['自动（有 Key 用 CosyVoice）', '仅 Edge TTS', '关闭语音'],
                     '自动：有百炼 Key 就用 CosyVoice，没有就 Edge TTS。'
                     '仅 Edge：完全不用你的 Key。关闭：不合成语音，文字照常。'
                     '改完重启 runner 生效')
        self._field(body, 'voice_key', '百炼 Key', '',
                    '阿里云百炼 DashScope Key，只给 CosyVoice 用；'
                    '留空不影响 Edge TTS。这个 Key 只存本机 voice/config.ini',
                    secret=True)
        self._field(body, 'voice_name', '音色', 'longanrou_v3',
                    'CosyVoice 音色名，例如 longanrou_v3 / longxiaochun_v2')
        self._field(body, 'voice_instruct', '语气', '',
                    '可留空。例：用温柔、安抚的语气说')
        self._test_row(body, '测试语音', self.test_voice)

        # ---- ⑤ 安全 ----
        # 试运行放这里，因为它是最该被看见的一项：
        # 第一次跑必须只看不发，确认没问题再关。
        self._section(body, '⑤ 安全')
        self.dry_var = tk.BooleanVar(value=True)
        tk.Checkbutton(body, text='试运行（只打印，不真的发到群里）',
                       variable=self.dry_var, anchor='w',
                       font=('Microsoft YaHei UI', 9),
                       command=lambda: self.set_dirty(True)).pack(
            fill='x', pady=(2, 0))
        tk.Label(body, text='第一次务必保持勾选。看几天没问题再关掉。',
                 fg='#888', anchor='w',
                 font=('Microsoft YaHei UI', 8)).pack(fill='x', padx=(96, 0))

        # 指令授权：谁能用私聊下命令。这是唯一能让号真去做动作的入口，
        # 所以必须显式填，不能默认谁都行。
        self._field(body, 'owner_qq', '指令授权 QQ', '',
                    '只有这些号的私聊会被当成指令执行（比如「给某某禁言」）。'
                    '多个用英文逗号分隔；留空 = 不收私聊指令')
        admin_row = tk.Frame(body)
        admin_row.pack(fill='x', pady=(2, 0))
        tk.Button(admin_row, text='👤 管理管理员账号…',
                  command=self.manage_admins, width=18).pack(
            side='left', padx=(96, 0))

        # 原文
        self.raw_frame = tk.LabelFrame(self.root, text='配置原文')
        self.raw = tk.Text(self.raw_frame, wrap='none', font=('Consolas', 10),
                           height=12, undo=True)
        ys = ttk.Scrollbar(self.raw_frame, orient='vertical', command=self.raw.yview)
        self.raw.configure(yscrollcommand=ys.set)
        ys.pack(side='right', fill='y')
        self.raw.pack(fill='both', expand=True)
        self.raw.bind('<<Modified>>', self.on_raw_modified)
        self.raw_btn = tk.Button(self.root, text='▸ 查看并修改原文',
                                 command=self.toggle_raw, bd=0, anchor='w',
                                 fg='#1565c0', activeforeground='#0d47a1',
                                 font=('Microsoft YaHei UI', 9), cursor='hand2')
        self.raw_btn.pack(fill='x', padx=16, pady=(4, 0))

        foot = tk.Frame(self.root)
        foot.pack(fill='x', **pad)
        tk.Button(foot, text='重新读盘', command=self.load, width=10).pack(side='left')
        # 账号管理是独立窗口：主窗口只负责「当前这份配置」，
        # 「有哪些号」不该挤进 660x790 的布局里。
        tk.Button(foot, text='🗂 账号管理…', command=self.open_accounts,
                  width=14, font=('Microsoft YaHei UI', 9)).pack(
            side='left', padx=(6, 0))
        self.btn_save = tk.Button(foot, text='全部测试并保存', command=self.save_all,
                                  width=16,
                                  font=('Microsoft YaHei UI', 10, 'bold'))
        self.btn_save.pack(side='right')

    def _section(self, parent, title: str):
        tk.Label(parent, text=title, anchor='w', fg='#1565c0',
                 font=('Microsoft YaHei UI', 10, 'bold')).pack(
            fill='x', pady=(10, 2))

    def _field(self, parent, key: str, label: str, default: str, hint: str,
               *, secret: bool = False):
        row = tk.Frame(parent)
        row.pack(fill='x', pady=(2, 0))
        tk.Label(row, text=label, width=12, anchor='w',
                 font=('Microsoft YaHei UI', 9)).pack(side='left')
        var = tk.StringVar(value=default)
        tk.Entry(row, textvariable=var, show='*' if secret else '', width=36).pack(
            side='left', fill='x', expand=True)
        hintrow = tk.Frame(parent)
        hintrow.pack(fill='x')
        tk.Label(hintrow, text=hint, fg='#888', anchor='w',
                 font=('Microsoft YaHei UI', 8)).pack(side='left', padx=(96, 0))
        self.vars[key] = var
        var.trace_add('write', lambda *a, k=key: self.on_field(k))

    def _choice(self, parent, key: str, label: str, options: list[str],
                hint: str, default: str = ''):
        """下拉框。跟 _field 一样把值放进 self.vars，保存时统一取。"""
        row = tk.Frame(parent)
        row.pack(fill='x', pady=(2, 0))
        tk.Label(row, text=label, width=12, anchor='w',
                 font=('Microsoft YaHei UI', 9)).pack(side='left')
        var = tk.StringVar(value=default or (options[0] if options else ''))
        tk.OptionMenu(row, var, *options).pack(side='left')
        hintrow = tk.Frame(parent)
        hintrow.pack(fill='x')
        tk.Label(hintrow, text=hint, fg='#888', anchor='w',
                 font=('Microsoft YaHei UI', 8)).pack(side='left', padx=(96, 0))
        self.vars[key] = var
        var.trace_add('write', lambda *a, k=key: self.on_field(k))

    def _test_row(self, parent, text: str, command, key: str = ''):
        row = tk.Frame(parent)
        row.pack(fill='x', pady=(4, 0))
        if text:
            tk.Button(row, text=text, command=command, width=12).pack(side='left')
        lbl = tk.Label(row, text='', anchor='w', font=('Microsoft YaHei UI', 9))
        lbl.pack(side='left', padx=8)
        name = key or command.__name__
        setattr(self, f'lbl_{name}', lbl)

    def _mark(self, which: str, ok: bool, msg: str):
        lbl = getattr(self, f'lbl_{which}', None)
        if lbl:
            lbl.config(text=('✓ ' if ok else '✗ ') + msg,
                       fg='#2e7d32' if ok else '#c62828')

    # ---------- 滚动 ----------
    def _on_body_configure(self, _event=None):
        self.body_canvas.configure(scrollregion=self.body_canvas.bbox('all'))

    def _on_canvas_configure(self, event):
        self.body_canvas.itemconfigure(self.body_window, width=event.width)

    def _bind_body_wheel(self, _event=None):
        self.body_canvas.bind_all('<MouseWheel>', self._on_body_wheel)

    def _unbind_body_wheel(self, _event=None):
        self.body_canvas.unbind_all('<MouseWheel>')

    def _on_body_wheel(self, event):
        step = -1 if event.delta > 0 else 1
        self.body_canvas.yview_scroll(step * 3, 'units')

    # ---------- 语音（全局 voice/config.ini） ----------
    def test_voice(self):
        try:
            from qq_autochat import voice
            ok, msg = voice.available()
            self._mark('test_voice', ok, msg)
        except Exception as exc:
            self._mark('test_voice', False, f'{type(exc).__name__}: {exc}')

    def _load_voice(self):
        cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
        try:
            cfg.read(VOICE_CONFIG, encoding='utf-8')
        except Exception:
            pass
        mode = cfg.get('general', 'mode', fallback='auto').strip().lower()
        label = ('仅 Edge TTS' if mode == 'edge'
                 else '关闭语音' if mode == 'off'
                 else '自动（有 Key 用 CosyVoice）')
        self.vars['voice_mode'].set(label)
        self.vars['voice_key'].set(cfg.get('aliyun', 'api_key', fallback=''))
        self.vars['voice_name'].set(
            cfg.get('aliyun', 'voice', fallback='longanrou_v3'))
        self.vars['voice_instruct'].set(
            cfg.get('aliyun', 'instruct', fallback=''))

    def _save_voice(self):
        label = self.vars['voice_mode'].get()
        mode = ('edge' if label.startswith('仅 Edge')
                else 'off' if label.startswith('关闭') else 'auto')
        cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
        try:
            cfg.read(VOICE_CONFIG, encoding='utf-8')
        except Exception:
            pass
        for sec in ('general', 'aliyun'):
            if not cfg.has_section(sec):
                cfg.add_section(sec)
        cfg.set('general', 'mode', mode)
        if not cfg.has_option('general', 'fallback_edge_tts'):
            cfg.set('general', 'fallback_edge_tts', 'true')
        if not cfg.has_option('general', 'max_chars'):
            cfg.set('general', 'max_chars', '500')
        cfg.set('aliyun', 'api_key', self.vars['voice_key'].get().strip())
        name = self.vars['voice_name'].get().strip()
        if name:
            cfg.set('aliyun', 'voice', name)
        cfg.set('aliyun', 'instruct',
                self.vars['voice_instruct'].get().strip())
        if not cfg.has_option('aliyun', 'model'):
            cfg.set('aliyun', 'model', 'cosyvoice-v3-flash')
        VOICE_CONFIG.parent.mkdir(parents=True, exist_ok=True)
        tmp = VOICE_CONFIG.with_name(VOICE_CONFIG.name + '.tmp')
        with tmp.open('w', encoding='utf-8') as fh:
            cfg.write(fh)
        tmp.replace(VOICE_CONFIG)

    # ---------- 数据 ----------
    def read_text(self) -> str:
        try:
            return CONFIG.read_text('utf-8')
        except FileNotFoundError:
            return DEFAULT_TEXT
        except OSError as exc:
            messagebox.showerror('读不到配置', str(exc))
            return DEFAULT_TEXT

    def load(self):
        text = self.read_text()
        self.raw.delete('1.0', 'end')
        self.raw.insert('1.0', text)
        self.raw.edit_modified(False)
        cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
        try:
            cfg.read_string(text)
        except configparser.Error:
            cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
            cfg.read_string(DEFAULT_TEXT)
        self.syncing = True
        try:
            self.vars['tulpa_url'].set(cfg.get('scope', 'tulpa_url',
                                               fallback='http://127.0.0.1:7861'))
            self.vars['onebot_url'].set(cfg.get('onebot', 'url',
                                                fallback='http://127.0.0.1:3000'))
            self.vars['onebot_token'].set(cfg.get('onebot', 'token', fallback=''))
            self.vars['onebot_ws_token'].set(
                cfg.get('onebot', 'ws_token', fallback=''))
            self.vars['api_key'].set(cfg.get('llm', 'api_key', fallback=''))
            self.vars['reasoning_effort'].set(
                cfg.get('llm', 'reasoning_effort', fallback='off'))
            self.vars['reasoning_effort_instruction'].set(
                cfg.get('llm', 'reasoning_effort_instruction',
                        fallback='off'))
            web_mode = cfg.get('web', 'mode', fallback='').strip().lower()
            web_on = cfg.get('web', 'enabled', fallback='false').strip().lower()
            if web_on not in ('true', '1', 'yes', 'on'):
                label = '关'
            elif web_mode == 'always':
                label = '总是允许'
            else:
                label = '本地查不到再联网'
            self.vars['web_mode'].set(label)
            self.vars['owner_qq'].set(cfg.get('behavior', 'owner_qq', fallback=''))
            raw = cfg.get('safety', 'dry_run', fallback='true').strip().lower()
            self.dry_var.set(raw in ('true', '1', 'yes', 'on'))
            self._load_voice()
        finally:
            self.syncing = False
        self.set_dirty(False)

    # 改了这些字段，之前的「✓ 已通过」就不作数了，清掉免得误导
    MARK_FIELDS = {
        'tulpa_url': 'test_tulpa',
        'onebot_url': 'test_onebot',
        'onebot_token': 'test_onebot',
        'onebot_ws_token': 'test_onebot',
        'api_key': 'test_llm',
        'voice_mode': 'test_voice',
        'voice_key': 'test_voice',
    }

    def on_field(self, key: str):
        if self.syncing:
            return
        if key in self.MARK_FIELDS:
            self._clear_mark(self.MARK_FIELDS[key])
        self.set_dirty(True)

    def on_raw_modified(self, event=None):
        if not self.raw.edit_modified():
            return
        self.raw.edit_modified(False)
        if self.syncing:
            return
        self.set_dirty(True)

    def toggle_raw(self):
        self.show_raw = not self.show_raw
        if self.show_raw:
            self.raw_frame.pack(fill='both', expand=True, padx=16, pady=(2, 0))
            self.raw_btn.config(text='▾ 收起原文')
            self.root.geometry('660x1020')
        else:
            self.raw_frame.pack_forget()
            self.raw_btn.config(text='▸ 查看并修改原文')
            self.root.geometry('660x560')

    def set_dirty(self, value: bool):
        self.dirty = value
        self.state.config(text='● 未保存' if value else '已同步',
                          fg='#c62828' if value else '#2e7d32')

    # ---------- 测试 ----------
    def _tulpa(self, method: str, path: str, body=None,
               write: bool = False) -> tuple[int, object]:
        base = self.vars['tulpa_url'].get().strip().rstrip('/')
        if not base:
            raise RuntimeError('先填 Tulpa 地址')
        headers = {'Content-Type': 'application/json'}
        if write:
            headers['x-chatweave-ui'] = '1'
        data = json.dumps(body).encode('utf-8') if body is not None else None
        req = urllib.request.Request(f'{base}{path}', data=data,
                                     method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode('utf-8', 'replace')
            try:
                return exc.code, json.loads(raw)
            except json.JSONDecodeError:
                return exc.code, raw
        except urllib.error.URLError as exc:
            raise RuntimeError(f'连不上 {base}：{exc.reason}') from None

    def test_tulpa(self):
        try:
            code, data = self._tulpa('GET', '/api/desktop/status')
        except RuntimeError as exc:
            self._mark('test_tulpa', False, str(exc))
            return
        if code != 200 or not isinstance(data, dict):
            self._mark('test_tulpa', False, f'HTTP {code}')
            return
        mcp_ok = bool(data.get('settings', {}).get('sender_url'))
        self._mark('test_tulpa', True,
                   f"Tulpa {data.get('version', '?')} 正常"
                   + ('' if mcp_ok else '（OneBot 还没配）'))
        # 顺手确认 MCP 开着
        self.ensure_mcp()

    def onebot_urls(self) -> tuple[str, str]:
        """从填的 HTTP 地址推出 WebSocket 地址。

        OneBot 用两个端口：
            HTTP  发消息  http://127.0.0.1:3000
            WS    收消息  ws://127.0.0.1:3001

        Tulpa 两个都要。只配 HTTP 的话能发不能收，持续群聊跑不起来——
        实测它返回 ok=True 但附一句「未配置事件连接，持续群聊暂不可用」。

        端口规律是 WS = HTTP + 1。不是所有实现都这样，所以推导出来
        的地址还是让 Tulpa 自己测，测不过会明确报错。
        """
        http = self.vars['onebot_url'].get().strip().rstrip('/')
        if not http:
            return '', ''
        if http.startswith('https://'):
            base = 'wss://' + http[len('https://'):]
        elif http.startswith('http://'):
            base = 'ws://' + http[len('http://'):]
        else:
            return '', ''
        head, sep, port = base.rpartition(':')
        if sep and port.isdigit():
            return http, f'{head}:{int(port) + 1}'
        return http, base + '/ws'

    def probe_onebot(self, url: str, token: str) -> tuple[bool, str]:
        """直接连 OneBot 的 HTTP 端口问一句，不经过 Tulpa。

        以前这里整套借 Tulpa 去测：Tulpa 一没开，报错就是
        「连不上 127.0.0.1:7862」，看起来像 OneBot 地址填错了。
        直连之后，OneBot 通不通和 Tulpa 开没开是两件事，分开报。
        """
        if not url:
            return False, '先填 OneBot 地址'
        try:
            req = urllib.request.Request(
                url.rstrip('/') + '/get_login_info', data=b'{}', method='POST',
                headers={'Content-Type': 'application/json',
                         'Authorization': f'Bearer {token}'})
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                return False, 'OneBot 连上了，但 token 不对（401）'
            return False, f'OneBot 返回 HTTP {exc.code}'
        except urllib.error.URLError as exc:
            return False, f'OneBot 连不上：{exc.reason}'
        except Exception as exc:
            return False, f'OneBot 测试失败：{type(exc).__name__}: {exc}'
        d = data.get('data') if isinstance(data, dict) else None
        if isinstance(data, dict) and data.get('status') == 'ok' \
                and isinstance(d, dict):
            return True, (f"OneBot 已连接：{d.get('nickname') or '?'}"
                          f"（{d.get('user_id')}）")
        if isinstance(data, dict) and data.get('retcode') == 0:
            return True, 'OneBot 已连接'
        return False, f'OneBot 返回异常：{str(data)[:120]}'

    def test_onebot(self):
        """先直连测 OneBot，再写进 Tulpa 并让它自测（Tulpa 不在也不影响前半步）。"""
        url = self.vars['onebot_url'].get().strip()
        token = self.vars['onebot_token'].get().strip()
        if not url:
            self._mark('test_onebot', False, '先填 OneBot 地址')
            return

        self._mark('test_onebot', False, '直连 OneBot 测试中…')
        self.root.update_idletasks()
        ok, direct = self.probe_onebot(url, token)
        if not ok:
            self._mark('test_onebot', False, direct + '（直连测试，不经过 Tulpa）')
            return

        http_url, ws_url = self.onebot_urls()
        self._mark('test_onebot', False, 'OneBot 直连正常，正在写进 Tulpa…')
        self.root.update_idletasks()
        try:
            body = {'sender_url': http_url, 'sender_token': token}
            if ws_url:
                body['events_url'] = ws_url
                ws_token = self.vars['onebot_ws_token'].get().strip()
                if ws_token:
                    body['events_token'] = ws_token
            code, data = self._tulpa('PUT', '/api/desktop/settings', body,
                                     write=True)
        except RuntimeError as exc:
            self._mark('test_onebot', True,
                       f'{direct} · Tulpa 不可达（{exc}），配置还没写进去')
            return
        if code != 200:
            detail = data.get('detail') if isinstance(data, dict) else str(data)
            self._mark('test_onebot', True,
                       f'{direct} · 写进 Tulpa 失败：{detail}')
            return

        self._mark('test_onebot', False, '已写入，Tulpa 正在测试…')
        self.root.update_idletasks()
        try:
            code, data = self._tulpa('POST', '/api/desktop/onebot/test', {},
                                     write=True)
        except RuntimeError as exc:
            self._mark('test_onebot', True, f'{direct} · Tulpa 测试失败：{exc}')
            return
        if code != 200 or not isinstance(data, dict):
            self._mark('test_onebot', False, f'{direct} · Tulpa 测试 HTTP {code}')
            return
        msg = str(data.get('message') or '')
        if data.get('ok') and '暂不可用' not in msg:
            self._mark('test_onebot', True, f'{direct}；Tulpa：{msg or "已配置"}')
        elif data.get('ok'):
            self._mark('test_onebot', False,
                       'OneBot 只通了发消息，收不到消息。检查 WebSocket 端口。')
        else:
            self._mark('test_onebot', False, f'{direct} · Tulpa：{msg or "测试没通过"}')

    def _clear_mark(self, which: str, msg: str = '改了，重新测试'):
        lbl = getattr(self, f'lbl_{which}', None)
        if lbl:
            lbl.config(text=msg, fg='#888888')

    # ---------- SnowLuma ----------
    def _snow(self, text: str, ok: bool = True):
        self.root.after(0, lambda: self.lbl_snow.config(
            text=text, fg='#2e7d32' if ok else '#c62828'))

    def repair_snow(self):
        """一键修复：把 SnowLuma 的 WebUI 密码重置回启动密码。

        什么时候用：接管报「密码不对，登录尝试过多」。SnowLuma 的
        初始密码没改过时，每次重启都会随机换一个，只打在它的控制台里，
        之后再也登不进去。这里直接改 webui.json → 重启 → 验登录。
        """
        import threading
        from qq_autochat import snowluma_launcher as sl

        if not messagebox.askyesno(
                '一键修复密码',
                '会把 SnowLuma 的 WebUI 密码重置为启动密码，并重启一次\n'
                'SnowLuma（QQ 不会掉线，OneBot 会断十几秒）。\n\n继续？'):
            return
        self.btn_repair.config(state='disabled')
        self._snow('正在修复 WebUI 密码…', True)

        def work():
            try:
                r = sl.repair_webui_password(
                    log=lambda m: self.root.after(0, lambda: self._snow(m, True)))
            except Exception as exc:
                r = {'ok': False, 'msg': f'{type(exc).__name__}: {exc}'}

            def done():
                self.btn_repair.config(state='normal')
                if r.get('ok'):
                    self._snow(f"✓ 密码已重置为 {sl.BOOTSTRAP_PASSWORD}，"
                               f"登录验证通过（端口 {r.get('port')}）", True)
                else:
                    self._snow(f"✗ 修复失败：{r.get('msg', '')}", False)

            self.root.after(0, done)

        threading.Thread(target=work, daemon=True).start()

    def start_snowluma(self):
        """一键接管 SnowLuma。用户只需要事先在 QQ 客户端里扫码登录好。

        以前的流程要用户做四件事：网页输密码 → 点加载 → 手动开网络节点
        → 手抄两个 token 填回来。现在这些都走接口自动完成。

        SnowLuma 的架构是「注入已经登录的 QQ 客户端」，它自己不做扫码，
        所以扫码这一步只能发生在 QQ 客户端里——这不是能自动的东西。
        """
        if self.snow_busy:
            return
        self.snow_busy = True
        self.btn_snow.config(state='disabled')
        self._snow('开始接管…')

        # 本配置属于哪个号。接管必须认准它，不能"哪个登录了就接哪个"——
        # 知镜没登录时那样做会把知镜绑到鉴镜身上。
        want = ''
        try:
            _c = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
            _c.read_string(self.read_text())
            want = _c.get('scope', 'account', fallback='').strip()
        except Exception:
            want = ''

        def work():
            try:
                from qq_autochat import snowluma_takeover as tk
            except Exception as exc:
                self._snow(f'找不到接管模块：{exc}', False)
                self.root.after(0, self._snow_done)
                return

            def emit(m):
                self._snow(m)

            if want:
                emit(f'本配置的账号是 {want}，只接这个号')

            try:
                info = tk.takeover(want_uin=want, log=emit)
            except tk.TakeoverError as exc:
                # 这类错误是给用户看的，原样显示
                self._snow(str(exc).splitlines()[0], False)
                for line in str(exc).splitlines()[1:]:
                    self._snow(line, False)
                self.root.after(0, self._snow_done)
                return
            except Exception as exc:
                self._snow(f'接管失败：{exc}', False)
                self.root.after(0, self._snow_done)
                return

            if want and str(info.get('uin')) != want:
                self._snow(f'接管到的是 {info.get("uin")}，不是本配置的 {want}，'
                           f'没有填进配置', False)
                self.root.after(0, self._snow_done)
                return

            http_url = f"http://127.0.0.1:{info['http_port']}"
            self.root.after(0, lambda: self._snow_fill(info, http_url))

        threading.Thread(target=work, daemon=True).start()

    def _snow_fill(self, info: dict, http_url: str):
        """把接管拿到的端口和 token 填进界面。"""
        self.vars['onebot_url'].set(http_url)
        self.vars['onebot_token'].set(info['http_token'])
        # WS 是独立节点、独立 token，必须分开填。
        # 内部版踩过：把 HTTP 的给 WS，报「WS 认证被拒绝」。
        self.vars['onebot_ws_token'].set(info['ws_token'])
        self.lbl_snow.config(
            text=f'✓ 已接管 {info["uin"]}，HTTP {info["http_port"]} / '
                 f'WS {info["ws_port"]}，Token 已自动填好',
            fg='#2e7d32')
        self.set_dirty(True)
        self._snow_done()

    def _snow_done(self):
        self.snow_busy = False
        self.btn_snow.config(state='normal')

    def test_llm(self):
        key = self.vars['api_key'].get().strip()
        if not key or key.startswith('在这里填'):
            self._mark('test_llm', False, '先填 API Key')
            return
        self._mark('test_llm', False, '正在测试…')
        self.root.update_idletasks()
        payload = json.dumps({
            'model': 'deepseek-chat',
            'messages': [{'role': 'user', 'content': 'hi'}],
            'max_tokens': 4,
        }).encode('utf-8')
        req = urllib.request.Request(
            'https://api.deepseek.com/v1/chat/completions', data=payload,
            method='POST', headers={'Authorization': f'Bearer {key}',
                                    'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                json.loads(resp.read().decode('utf-8'))
            self._mark('test_llm', True, '模型可用')
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                self._mark('test_llm', False, 'Key 不对')
            elif exc.code == 402:
                self._mark('test_llm', False, '账户余额不足')
            else:
                self._mark('test_llm', False, f'HTTP {exc.code}')
        except urllib.error.URLError as exc:
            self._mark('test_llm', False, f'连不上：{exc.reason}')

    # ---------- 保存 ----------
    def manage_admins(self):
        """管理员账号列表编辑器：一个号也可以，多个用逗号存回 owner_qq。"""
        raw = self.vars['owner_qq'].get().replace('，', ',')
        admins = [x.strip() for x in raw.split(',') if x.strip()]
        win = tk.Toplevel(self.root)
        win.title('管理员账号')
        win.transient(self.root)
        win.geometry('440x430')
        tk.Label(win, text='这些 QQ 号可以私聊下指令、给群要求署名、使用 /require。',
                 anchor='w', justify='left', wraplength=400,
                 font=('Microsoft YaHei UI', 9)).pack(fill='x', padx=16, pady=(14, 6))

        listbox = tk.Listbox(win, font=('Consolas', 11), height=8)
        listbox.pack(fill='both', expand=True, padx=16, pady=6)

        def refresh():
            listbox.delete(0, 'end')
            for q in admins:
                listbox.insert('end', q)
            if not admins:
                listbox.insert('end', '（还没有管理员）')

        row = tk.Frame(win)
        row.pack(fill='x', padx=16, pady=(2, 6))
        entry_var = tk.StringVar()
        tk.Entry(row, textvariable=entry_var,
                 font=('Consolas', 11)).pack(side='left', fill='x', expand=True)

        def add():
            v = entry_var.get().strip()
            if not v.isdigit() or not (5 <= len(v) <= 12):
                messagebox.showwarning('QQ 号不对', '请输入 5-12 位数字 QQ 号', parent=win)
                return
            if v in admins:
                messagebox.showinfo('重复', '这个号已经在列表里了', parent=win)
                return
            admins.append(v)
            entry_var.set('')
            refresh()

        def remove():
            sel = listbox.curselection()
            if not sel:
                return
            idx = sel[0]
            if 0 <= idx < len(admins):
                admins.pop(idx)
                refresh()

        def save():
            self.vars['owner_qq'].set(','.join(admins))
            self.set_dirty(True)
            win.destroy()

        tk.Button(row, text='＋ 添加', width=9, command=add).pack(side='left', padx=(6, 0))
        btns = tk.Frame(win)
        btns.pack(fill='x', padx=16, pady=(0, 12))
        tk.Button(btns, text='移除选中', width=10, command=remove).pack(side='left')
        tk.Button(btns, text='取消', width=8, command=win.destroy).pack(side='right')
        tk.Button(btns, text='保存', width=8, command=save).pack(side='right', padx=(0, 6))
        entry_var.set('')
        refresh()
        win.grab_set()

    def save_all(self):
        problems = []
        if not self.vars['tulpa_url'].get().strip():
            problems.append('Tulpa 地址没填')
        if not self.vars['onebot_url'].get().strip():
            problems.append('OneBot 地址没填')
        key = self.vars['api_key'].get().strip()
        if not key or key.startswith('在这里填'):
            problems.append('模型 API Key 没填')
        if problems:
            messagebox.showwarning('还差几项', '\n'.join(problems))
            return

        # 先把 OneBot 写进 Tulpa（HTTP 和 WS 都要）
        http_url, ws_url = self.onebot_urls()
        onebot_token = self.vars['onebot_token'].get().strip()
        ws_token = self.vars['onebot_ws_token'].get().strip()
        try:
            body = {'sender_url': http_url, 'sender_token': onebot_token}
            if ws_url:
                body['events_url'] = ws_url
                if ws_token:
                    body['events_token'] = ws_token
            code, data = self._tulpa('PUT', '/api/desktop/settings', body,
                                     write=True)
            if code != 200:
                detail = data.get('detail') if isinstance(data, dict) else str(data)
                if not messagebox.askyesno(
                        '写入 Tulpa 失败',
                        f'{detail}\n\n还要继续保存本地配置吗？'):
                    return
        except RuntimeError as exc:
            if not messagebox.askyesno(
                    '连不上 Tulpa',
                    f'{exc}\n\nTulpa 没开的话，OneBot 那两项没写进去。\n'
                    f'还要继续保存本地配置吗？'):
                return

        # 写本地 config.ini：**逐键改、保留注释**。
        # 以前是 configparser 读整份再重写，整行注释和空行全丢——实例配置里
        # 满是 `; 这项是干嘛的`，从控制台点「修改配置」保存一次就没了。
        try:
            text = (self.raw.get('1.0', 'end') if self.show_raw
                    else self.read_text())
        except OSError as exc:
            messagebox.showerror('保存失败', str(exc))
            return

        web_label = self.vars['web_mode'].get()
        updates = [
            ('scope', 'tulpa_url', self.vars['tulpa_url'].get().strip()),
            ('onebot', 'url', self.vars['onebot_url'].get().strip()),
            ('onebot', 'token', self.vars['onebot_token'].get().strip()),
            ('onebot', 'ws_token', self.vars['onebot_ws_token'].get().strip()),
            ('llm', 'api_key', self.vars['api_key'].get().strip()),
            ('llm', 'reasoning_effort',
             self.vars['reasoning_effort'].get().strip()),
            ('llm', 'reasoning_effort_instruction',
             self.vars['reasoning_effort_instruction'].get().strip()),
            ('web', 'enabled', 'false' if web_label == '关' else 'true'),
            ('web', 'mode',
             'always' if web_label == '总是允许' else 'fallback'),
            ('behavior', 'owner_qq', self.vars['owner_qq'].get().strip()),
            ('safety', 'dry_run', 'true' if self.dry_var.get() else 'false'),
        ]
        try:
            text = ini_util.set_many(text, updates)
            ini_util.write_text_atomic(CONFIG, text)
            self._save_voice()
        except OSError as exc:
            messagebox.showerror('保存失败', str(exc))
            return

        self.set_dirty(False)
        if self.show_raw:
            self.raw.delete('1.0', 'end')
            self.raw.insert('1.0', text)
            self.raw.edit_modified(False)
        messagebox.showinfo(
            '保存好了',
            f'写进 {CONFIG}\n\n'
            f'下一步：打开 panel.pyw（控制台），\n'
            f'点「从 Tulpa 刷新」拉群列表，勾选群，然后启动。')

    # ---------- 账号管理 ----------
    def open_accounts(self):
        """打开「账号管理」独立窗口。

        独立窗口，不做 transient / grab_set：用户经常要一边看主窗口的
        配置、一边改账号清单。重复点只把已有窗口提到前面，不开第二个。
        """
        win = getattr(self, 'acct_window', None)
        if win is not None:
            try:
                if win.win.winfo_exists():
                    win.win.deiconify()
                    win.win.lift()
                    win.win.focus_set()
                    return
            except tk.TclError:
                pass
        try:
            self.acct_window = AccountWindow(self.root)
        except Exception as exc:
            messagebox.showerror('账号管理', str(exc))

    def on_close(self):
        if self.dirty:
            answer = messagebox.askyesnocancel('还没保存', '配置有改动，保存了再退出？')
            if answer is None:
                return
            if answer:
                self.save_all()
                if self.dirty:
                    return
        self.root.destroy()


# ---------------------------------------------------------------------------
# 账号管理窗口
# ---------------------------------------------------------------------------

class AccountWindow:
    """「账号管理」独立窗口：增删改账号、开关启用、一键配置 OneBot。

    为什么单独一个窗口
    ------------------
    主窗口回答的是「这一份 config.ini 怎么填」，账号管理回答的是
    「一共养了哪些号」。两件事互不依赖，塞进 660x790 里只会更挤；
    分成独立窗口还能两边同时开着看。

    为什么所有账号读写都走 accounts.py
    ----------------------------------
    accounts.py 是账号清单（实例\\accounts.ini）的唯一真相源，只动清单
    和账号自己的目录。主窗口的 save_all() 是另一条路：它只改当前那份
    config.ini 的若干键（走 ini_util，逐行改、保留注释）。这里的账号
    操作不走它，免得为了加个账号把用户手写的注释冲掉。

    为什么列表里「运行」只写「未知」
    -------------------------------
    哪个 runner 在跑只有控制台进程自己知道（它内存里的 procs），这里
    import console_web / panel 会把整个界面拉起来，代价太大。所以不判断
    进程，只提示「如果正在运行请先到控制台停止」。
    """

    # 「复制自」下拉里的默认项：不复制，用 accounts.add 自带模板。
    NOCOPY = '不复制（用模板）'

    def __init__(self, parent: tk.Misc):
        self.parent = parent
        self.items: list = []
        self.settings = None
        self.busy = False
        # 名字 → 列表里显示的 OneBot 状态。只有点「检查」或配置成功后才会变，
        # 打开窗口不探测任何号。
        self.onebot_state: dict[str, str] = {}

        self.win = tk.Toplevel(parent)
        self.win.title('账号管理')
        self.win.geometry('760x600')
        self.win.minsize(700, 540)
        self.win.protocol('WM_DELETE_WINDOW', self.close)

        self._build()
        self.refresh(reset_settings=True)

    # ---------- 界面 ----------
    def _build(self):
        pad = dict(padx=12, pady=4)

        head = tk.Frame(self.win)
        head.pack(fill='x', **pad)
        tk.Label(head,
                 text='账号清单在 实例\\accounts.ini。运行状态请到控制台看；'
                      '对正在运行的号做改名 / 删除前，先到控制台停止它。',
                 anchor='w', justify='left', wraplength=720, fg='#555',
                 font=('Microsoft YaHei UI', 9)).pack(fill='x')

        # 列表：每个账号一行，用 Treeview 分列，比空格对齐稳。
        box = tk.Frame(self.win)
        box.pack(fill='both', expand=True, padx=12, pady=(4, 0))
        style = ttk.Style(self.win)
        try:
            style.configure('Acct.Treeview',
                            font=('Microsoft YaHei UI', 9), rowheight=23)
            style.configure('Acct.Treeview.Heading',
                            font=('Microsoft YaHei UI', 9, 'bold'))
        except tk.TclError:
            pass
        self.tree = ttk.Treeview(
            box, columns=('qq', 'key', 'enabled', 'run', 'onebot'),
            show='tree headings', height=6, style='Acct.Treeview',
            selectmode='browse')
        self.tree.heading('#0', text='名字', anchor='w')
        self.tree.column('#0', width=120, anchor='w', stretch=False)
        for col, label, width, anchor in (
                ('qq', '账号', 110, 'w'),
                ('key', 'key', 70, 'w'),
                ('enabled', '启用', 70, 'center'),
                ('run', '运行', 70, 'center'),
                ('onebot', 'OneBot', 140, 'w')):
            self.tree.heading(col, text=label, anchor=anchor)
            self.tree.column(col, width=width, anchor=anchor, stretch=False)
        self.tree.column('onebot', stretch=True)
        self.tree.tag_configure('off', foreground='#9e9e9e')
        ys = ttk.Scrollbar(box, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=ys.set)
        ys.pack(side='right', fill='y')
        self.tree.pack(side='left', fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', self.on_pick)

        # 编辑行：名字 / QQ号 / 复制自
        edit = tk.Frame(self.win)
        edit.pack(fill='x', padx=12, pady=(8, 0))
        font9 = ('Microsoft YaHei UI', 9)
        tk.Label(edit, text='名字', anchor='w',
                 font=font9).pack(side='left')
        self.name_var = tk.StringVar()
        tk.Entry(edit, textvariable=self.name_var, width=14,
                 font=font9).pack(side='left', padx=(2, 12))
        tk.Label(edit, text='QQ号', anchor='w',
                 font=font9).pack(side='left')
        self.qq_var = tk.StringVar()
        tk.Entry(edit, textvariable=self.qq_var, width=14,
                 font=font9).pack(side='left', padx=(2, 12))
        tk.Label(edit, text='复制自', anchor='w',
                 font=font9).pack(side='left')
        self.copy_var = tk.StringVar(value=self.NOCOPY)
        self.copy_menu = tk.OptionMenu(edit, self.copy_var, self.NOCOPY)
        self.copy_menu.config(font=font9, width=14)
        self.copy_menu.pack(side='left', padx=(2, 0))

        # 操作按钮
        brow = tk.Frame(self.win)
        brow.pack(fill='x', padx=12, pady=(6, 0))
        self.btn_add = tk.Button(brow, text='添加', command=self.add_account,
                                 width=8, font=font9)
        self.btn_rename = tk.Button(brow, text='重命名',
                                    command=self.rename_account,
                                    width=8, font=font9)
        self.btn_toggle = tk.Button(brow, text='启用/停用',
                                    command=self.toggle_enabled,
                                    width=10, font=font9)
        self.btn_del = tk.Button(brow, text='删除', command=self.delete_account,
                                 width=8, font=font9)
        for btn in (self.btn_add, self.btn_rename, self.btn_toggle,
                    self.btn_del):
            btn.pack(side='left', padx=(0, 6))

        ttk.Separator(self.win, orient='horizontal').pack(
            fill='x', padx=12, pady=8)

        # OneBot 行
        ob = tk.Frame(self.win)
        ob.pack(fill='x', padx=12)
        tk.Label(ob, text='OneBot：', anchor='w',
                 font=font9).pack(side='left')
        self.btn_check = tk.Button(ob, text='检查', command=self.check_onebot,
                                   width=8, font=font9)
        self.btn_check.pack(side='left', padx=(0, 6))
        self.btn_cfg = tk.Button(ob, text='一键配置',
                                 command=self.configure_onebot,
                                 width=10, font=font9)
        self.btn_cfg.pack(side='left')
        tk.Label(ob, text='端口', anchor='w',
                 font=font9).pack(side='left', padx=(16, 2))
        self.port_mode = tk.StringVar(value='自动')
        tk.OptionMenu(ob, self.port_mode, '自动', '指定').pack(side='left')
        self.port_var = tk.StringVar()
        self.port_entry = tk.Entry(ob, textvariable=self.port_var, width=7,
                                   font=font9, state='disabled')
        self.port_entry.pack(side='left', padx=(4, 0))
        self.port_mode.trace_add('write', lambda *a: self._sync_port_entry())

        # 结果说明 + 实时日志
        self.status_lbl = tk.Label(
            self.win, text='', anchor='w', justify='left', wraplength=720,
            font=font9, fg='#455a64')
        self.status_lbl.pack(fill='x', padx=12, pady=(6, 2))

        lframe = tk.Frame(self.win)
        lframe.pack(fill='x', padx=12)
        self.log_text = tk.Text(lframe, height=4, wrap='word', font=font9,
                                bg='#fafafa', relief='solid', bd=1,
                                state='disabled')
        lys = ttk.Scrollbar(lframe, orient='vertical',
                            command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=lys.set)
        lys.pack(side='right', fill='y')
        self.log_text.pack(side='left', fill='x', expand=True)

        ttk.Separator(self.win, orient='horizontal').pack(
            fill='x', padx=12, pady=8)

        # 自动拉起上限
        srow = tk.Frame(self.win)
        srow.pack(fill='x', padx=12)
        tk.Label(srow, text='自动拉起上限：', anchor='w',
                 font=font9).pack(side='left')
        tk.Label(srow, text='start_max', anchor='w',
                 font=('Microsoft YaHei UI', 8), fg='#666').pack(side='left')
        self.start_var = tk.StringVar(value='3')
        tk.Spinbox(srow, from_=0, to=20, width=4, textvariable=self.start_var,
                   font=font9).pack(side='left', padx=(2, 12))
        tk.Label(srow, text='snowluma_max', anchor='w',
                 font=('Microsoft YaHei UI', 8), fg='#666').pack(side='left')
        self.snow_var = tk.StringVar(value='3')
        tk.Spinbox(srow, from_=0, to=20, width=4,
                   textvariable=self.snow_var,
                   font=font9).pack(side='left', padx=(2, 12))
        self.btn_save_max = tk.Button(srow, text='保存',
                                      command=self.save_max, width=8,
                                      font=font9)
        self.btn_save_max.pack(side='left')

        # 未登记目录
        urow = tk.Frame(self.win)
        urow.pack(fill='x', padx=12, pady=(8, 0))
        self.untracked_lbl = tk.Label(
            urow, text='', anchor='w', justify='left', wraplength=560,
            font=font9, fg='#8d6e63')
        self.untracked_lbl.pack(side='left', fill='x', expand=True)
        self.btn_import = tk.Button(urow, text='导入到清单',
                                    command=self.import_untracked, width=12,
                                    font=font9, state='disabled')
        self.btn_import.pack(side='right')

        # 底部
        foot = tk.Frame(self.win)
        foot.pack(fill='x', **pad)
        tk.Button(foot, text='关闭', command=self.close, width=8).pack(
            side='right')
        tk.Button(foot, text='刷新', command=self.refresh, width=8).pack(
            side='right', padx=(0, 6))

    # ---------- 小工具 ----------
    @staticmethod
    def _read_qq(config: Path) -> str:
        """从账号配置里读 [scope] account。读不出来就当空。"""
        try:
            cp = configparser.ConfigParser(
                interpolation=None, inline_comment_prefixes=(';', '#'))
            cp.read(config, encoding='utf-8-sig')
            return cp.get('scope', 'account', fallback='').strip()
        except Exception:
            return ''

    def _alive(self) -> bool:
        try:
            return bool(self.win.winfo_exists())
        except tk.TclError:
            return False

    def _post(self, fn, *args):
        """把回调排回 Tk 主线程。窗口已经关了就直接丢掉。

        这里刻意不先调 winfo_exists：那是一次 Tk 调用，而本方法会被后台
        线程调用。只让 after() 干跨线程这一件事，失败就当窗口没了。
        """
        try:
            self.win.after(0, lambda: fn(*args))
        except (tk.TclError, RuntimeError):
            pass

    def log(self, text: str):
        """往说明框追加一行。会被后台线程通过 _post 调到主线程。"""
        if not self._alive():
            return
        try:
            self.log_text.config(state='normal')
            self.log_text.insert('end', str(text).rstrip('\n') + '\n')
            lines = int(self.log_text.index('end-1c').split('.')[0])
            if lines > 300:
                self.log_text.delete('1.0', f'{lines - 200}.0')
            self.log_text.see('end')
            self.log_text.config(state='disabled')
        except tk.TclError:
            pass

    def _status(self, text: str, ok: bool | None = None):
        fg = '#2e7d32' if ok is True else '#c62828' if ok is False else '#455a64'
        try:
            self.status_lbl.config(text=text, fg=fg)
        except tk.TclError:
            pass

    def _set_busy(self, busy: bool, status: str = ''):
        self.busy = busy
        state = 'disabled' if busy else 'normal'
        for btn in (self.btn_check, self.btn_cfg, self.btn_import,
                    self.btn_add, self.btn_rename, self.btn_toggle,
                    self.btn_del, self.btn_save_max):
            try:
                btn.config(state=state)
            except tk.TclError:
                pass
        try:
            self.win.config(cursor='watch' if busy else '')
        except tk.TclError:
            pass
        if status:
            self._status(status)
        if not busy:
            # 导入按钮的可用性由「有没有未登记目录」决定，别人别乱开。
            self._refresh_untracked()

    def _sync_port_entry(self):
        try:
            self.port_entry.config(
                state='normal' if self.port_mode.get() == '指定' else 'disabled')
        except tk.TclError:
            pass

    # ---------- 读 / 画 ----------
    def _selected_name(self) -> str:
        sel = self.tree.selection()
        return sel[0] if sel else ''

    def _find(self, name: str):
        target = str(name).strip().casefold()
        for item in self.items:
            if item.name.casefold() == target:
                return item
        return None

    def refresh(self, select: str = '', reset_settings: bool = False):
        """重新读清单并重画。select 指定重画后选谁。"""
        try:
            self.items, self.settings = accounts.load()
        except Exception as exc:
            messagebox.showerror('账号管理', str(exc), parent=self.win)
            return
        if reset_settings and self.settings is not None:
            self.start_var.set(str(self.settings.start_max))
            self.snow_var.set(str(self.settings.snowluma_max))
        self._render(select)
        self._rebuild_copy_menu()
        self._refresh_untracked()

    def _render(self, select: str = ''):
        keep = select or self._selected_name()
        self.tree.delete(*self.tree.get_children())
        for item in self.items:
            qq = self._read_qq(item.config) or '—'
            state = self.onebot_state.get(item.name, '未检查')
            self.tree.insert(
                '', 'end', iid=item.name, text=item.name,
                values=(qq, item.key,
                        '启用' if item.enabled else '未启用',
                        '未知', state),
                tags=() if item.enabled else ('off',))
        if keep and self.tree.exists(keep):
            self.tree.selection_set(keep)
            self.tree.see(keep)
            self.on_pick()
        elif self.items:
            first = self.items[0].name
            self.tree.selection_set(first)
            self.tree.see(first)
            self.on_pick()
        else:
            self.name_var.set('')
            self.qq_var.set('')
            self.copy_var.set(self.NOCOPY)

    def on_pick(self, _event=None):
        item = self._find(self._selected_name())
        if item is None:
            return
        self.name_var.set(item.name)
        self.qq_var.set(self._read_qq(item.config))
        self.copy_var.set(self.NOCOPY)

    def _rebuild_copy_menu(self):
        """「复制自」的选项跟着账号清单走。"""
        values = [self.NOCOPY] + [item.name for item in self.items]
        try:
            # OptionMenu 的菜单没有公开属性，只能按名字取回来。
            menu = self.copy_menu.nametowidget(
                self.copy_menu.cget('menu'))
            menu.delete(0, 'end')
            for value in values:
                menu.add_command(
                    label=value,
                    command=lambda v=value: self.copy_var.set(v))
            if self.copy_var.get() not in values:
                self.copy_var.set(self.NOCOPY)
        except tk.TclError:
            pass

    def _refresh_untracked(self):
        try:
            names = accounts.untracked()
        except Exception as exc:
            self.untracked_lbl.config(text=f'读不到未登记目录：{exc}')
            self.btn_import.config(state='disabled')
            return
        if names:
            shown = '、'.join(names[:12]) + ('…' if len(names) > 12 else '')
            self.untracked_lbl.config(
                text=f'发现未登记目录：{shown}', fg='#8d6e63')
            self.btn_import.config(state='disabled' if self.busy else 'normal')
        else:
            self.untracked_lbl.config(text='没有未登记的目录', fg='#888')
            self.btn_import.config(state='disabled')

    # ---------- 增删改 ----------
    def add_account(self):
        if self.busy:
            return
        name = self.name_var.get().strip()
        qq = self.qq_var.get().strip()
        copy_from = self.copy_var.get()
        if copy_from == self.NOCOPY:
            copy_from = None
        try:
            # 自己先校验一次，错误消息跟 accounts.add 一致，但能早点拦住。
            accounts.validate_name(name)
            account = accounts.add(name, qq, copy_from=copy_from)
        except Exception as exc:
            messagebox.showerror('账号管理', str(exc), parent=self.win)
            return
        self.log(f'已添加「{account.name}」，key={account.key}，默认未启用')
        self._status(f'已添加「{account.name}」。新号默认未启用，'
                     f'点「启用/停用」打开它。', ok=True)
        self.refresh(select=account.name)

    def rename_account(self):
        if self.busy:
            return
        old = self._selected_name()
        if not old:
            messagebox.showerror('账号管理', '先在列表里选一个账号。',
                                 parent=self.win)
            return
        new = self.name_var.get().strip()
        if new == old:
            self._status('名字没变，不用重命名。')
            return
        try:
            account = accounts.rename(old, new)
        except Exception as exc:
            messagebox.showerror('账号管理', str(exc), parent=self.win)
            return
        if old in self.onebot_state:
            self.onebot_state[account.name] = self.onebot_state.pop(old)
        self.log(f'已重命名：{old} → {account.name}（目录和 key 跟着更新）')
        self._status(f'已重命名为「{account.name}」。'
                     f'如果它正在运行，请先到控制台停止再重新启动。', ok=True)
        self.refresh(select=account.name)

    def toggle_enabled(self):
        if self.busy:
            return
        name = self._selected_name()
        item = self._find(name)
        if item is None:
            messagebox.showerror('账号管理', '先在列表里选一个账号。',
                                 parent=self.win)
            return
        try:
            items, current = accounts.load()
            target = None
            for index, one in enumerate(items):
                if one.name.casefold() == item.name.casefold():
                    target = index
                    break
            if target is None:
                raise accounts.AccountError(f'账号不存在：{item.name}')
            old = items[target]
            flipped = accounts.Account(old.name, old.config, old.key,
                                       not old.enabled)
            items[target] = flipped
            accounts.save(items, current)
        except Exception as exc:
            messagebox.showerror('账号管理', str(exc), parent=self.win)
            return
        word = '启用' if flipped.enabled else '停用'
        self.log(f'已{word}「{flipped.name}」')
        self._status(f'已{word}「{flipped.name}」。'
                     f'（如果它正在运行，改动要下次启动才生效）', ok=True)
        self.refresh(select=flipped.name)

    def delete_account(self):
        if self.busy:
            return
        name = self._selected_name()
        if not name:
            messagebox.showerror('账号管理', '先在列表里选一个账号。',
                                 parent=self.win)
            return
        if not messagebox.askyesno(
                '删除账号',
                f'把「{name}」从账号清单里删除？\n\n'
                f'默认只从清单移除，配置目录不动。\n'
                f'如果这个号正在运行，请先到控制台停止它。',
                parent=self.win):
            return
        purge = messagebox.askyesno(
            '连目录一起删？',
            f'要把 实例\\{name}\\ 整个目录移到 实例\\已删除\\ 吗？\n\n'
            f'选「否」= 只从清单删掉，目录留在原地（推荐）。',
            icon='warning', default=messagebox.NO, parent=self.win)
        try:
            accounts.remove(name, purge=purge)
        except Exception as exc:
            messagebox.showerror('账号管理', str(exc), parent=self.win)
            return
        self.onebot_state.pop(name, None)
        self.log(f'已删除「{name}」' + ('（目录已移到 实例\\已删除\\）'
                                       if purge else '（目录保留）'))
        self._status(f'已删除「{name}」。', ok=True)
        self.refresh()

    # ---------- OneBot ----------
    def check_onebot(self):
        """只读检查。放后台线程，避免 SnowLuma 探测把界面卡住。"""
        if self.busy:
            return
        item = self._find(self._selected_name())
        if item is None:
            messagebox.showerror('账号管理', '先在列表里选一个账号。',
                                 parent=self.win)
            return
        if not item.config.is_file():
            self._status(f'「{item.name}」的配置文件不存在：{item.config}',
                         ok=False)
            return
        self._set_busy(True, f'正在检查「{item.name}」的 OneBot…')
        self.log(f'检查「{item.name}」…')

        def work():
            try:
                from qq_autochat import onebot_setup
                res = onebot_setup.check(item.name, item.config)
            except Exception as exc:
                res = {'config_ok': False, 'onebot': False,
                       'hint': f'{type(exc).__name__}: {exc}'}
            self._post(self._check_done, item.name, res)

        threading.Thread(target=work, daemon=True).start()

    def _check_done(self, name: str, res: dict):
        if not self._alive():
            return
        self._set_busy(False)
        ok = bool(res.get('onebot'))
        if not res.get('config_ok'):
            state = '✗ 读不出配置'
        elif ok:
            state = '✓ 已就绪'
        else:
            state = '✗ 未配置'
        self.onebot_state[name] = state
        hint = str(res.get('hint') or '没有返回说明')
        self.log(f'检查结果：{hint}')
        self._status(f'「{name}」{hint}', ok=ok)
        self.refresh(select=name)

    def configure_onebot(self):
        if self.busy:
            return
        item = self._find(self._selected_name())
        if item is None:
            messagebox.showerror('账号管理', '先在列表里选一个账号。',
                                 parent=self.win)
            return
        if not item.config.is_file():
            self._status(f'「{item.name}」的配置文件不存在：{item.config}',
                         ok=False)
            return
        try:
            if self.port_mode.get() == '指定':
                raw = self.port_var.get().strip()
                if not raw.isdigit():
                    raise ValueError('端口要填数字，比如 3200')
                http_port = int(raw)
                ws_port = http_port + 1
                if not 1 <= http_port <= 65534:
                    raise ValueError('端口要在 1–65534 之间')
            else:
                http_port, ws_port = accounts.suggest_ports()
        except Exception as exc:
            messagebox.showerror('账号管理', str(exc), parent=self.win)
            return

        self._set_busy(True,
                       f'配置中…（可能要 10-30 秒）'
                       f'HTTP {http_port} / WS {ws_port}')
        self.log(f'开始配置「{item.name}」：HTTP {http_port} / WS {ws_port}')

        def emit(msg):
            self._post(self.log, str(msg))

        def work():
            try:
                from qq_autochat import onebot_setup
                res = onebot_setup.configure(
                    item.name, item.config,
                    http_port=http_port, ws_port=ws_port, log=emit)
            except Exception as exc:
                res = {'ok': False, 'steps': [],
                       'msg': f'{type(exc).__name__}: {exc}'}
            self._post(self._configure_done, item.name, res)

        threading.Thread(target=work, daemon=True).start()

    def _configure_done(self, name: str, res: dict):
        if not self._alive():
            return
        self._set_busy(False)
        for step in res.get('steps') or []:
            mark = '✓' if step.get('ok') else '✗'
            self.log(f"{mark} {step.get('step', '')}：{step.get('msg', '')}")
        ok = bool(res.get('ok'))
        msg = str(res.get('msg') or '没有返回结果')
        self.log(('成功：' if ok else '失败：') + msg)
        self._status(f'「{name}」' + ('配置成功：' if ok else '配置失败：') + msg,
                     ok=ok)
        if ok:
            self.onebot_state[name] = '✓ 已就绪'
            self.refresh(select=name)

    # ---------- 上限 ----------
    @staticmethod
    def _spin_int(raw: str, label: str) -> int:
        text = str(raw).strip()
        if not text.isdigit():
            raise ValueError(f'{label} 要填 0–20 的整数')
        value = int(text)
        if value > 20:
            raise ValueError(f'{label} 最大 20')
        return value

    def save_max(self):
        if self.busy:
            return
        try:
            start = self._spin_int(self.start_var.get(), 'start_max')
            snow = self._spin_int(self.snow_var.get(), 'snowluma_max')
            items, _ = accounts.load()
            accounts.save(items, accounts.Settings(
                start_max=start, snowluma_max=snow))
        except Exception as exc:
            messagebox.showerror('账号管理', str(exc), parent=self.win)
            return
        self.settings = accounts.Settings(start_max=start, snowluma_max=snow)
        self.log(f'已保存上限：start_max={start}，snowluma_max={snow}')
        self._status('已保存自动拉起上限。', ok=True)

    # ---------- 未登记目录 ----------
    def import_untracked(self):
        """把 实例\\ 下已有 config.ini、但清单没登记的目录补进清单。

        不能调 accounts.migrate()：那是「整份重算」，会把用户调过的 key、
        enabled 和顺序全部冲掉。这里只给没登记的那几个追加 Account。
        """
        if self.busy:
            return
        try:
            names = accounts.untracked()
            items, current = accounts.load()
        except Exception as exc:
            messagebox.showerror('账号管理', str(exc), parent=self.win)
            return
        if not names:
            self._status('没有未登记的目录。', ok=True)
            return

        used = {item.key.casefold() for item in items}
        added, skipped = [], []
        for raw in names:
            try:
                name = accounts.validate_name(raw)
                config = (accounts.INSTANCE_DIR / name / 'config.ini').resolve()
                # _auto_key 是 accounts 内部的生成规则；这里没有别的公开入口，
                # 用完自己把 key 记进 used，避免两个新目录撞同一个 key。
                key = accounts._auto_key(name, used)
                used.add(key.casefold())
                added.append(accounts.Account(name, config, key, True))
            except Exception:
                skipped.append(raw)

        if added:
            try:
                accounts.save(items + added, current)
            except Exception as exc:
                messagebox.showerror('账号管理', str(exc), parent=self.win)
                return
            self.log('已导入未登记目录：' +
                     '、'.join(item.name for item in added))
        if skipped:
            self.log('这些目录名不能当账号名，跳过了：' + '、'.join(skipped))
        self._status(f'已导入 {len(added)} 个目录'
                     + (f'，跳过 {len(skipped)} 个' if skipped else '')
                     + '。', ok=bool(added))
        self.refresh(select=added[-1].name if added else '')

    # ---------- 关闭 ----------
    def close(self):
        """只销毁自己，不动主窗口，也不碰主窗口的 CONFIG。"""
        try:
            self.win.destroy()
        except tk.TclError:
            pass


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass
    root = tk.Tk()
    try:
        root.tk.call('tk', 'scaling', 1.2)
    except Exception:
        pass
    SetupWindow(root)
    root.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
