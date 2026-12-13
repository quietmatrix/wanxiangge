# -*- coding: utf-8 -*-
"""qq-autochat 控制台。

日常用这个。第一次配置用 setup_gui.pyw。

界面分四块：
    上面   启动/停止、当前状态
    左中   选群（勾选）、选人格、接话频率
    右中   运行日志（实时）
    底部   修改配置、打开日志目录

为什么不把配置塞在这里
----------------------
第一次配置只有三样：OneBot 地址、token、模型 Key。
那三样填一次就不动了，单独一个窗口更清楚。
这里管的是「跑起来之后」的事：在哪个群说、用什么人格、多勤快。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

CONFIG = HERE / 'config.ini'
SETUP = HERE / 'setup_gui.pyw'
RUNNER = HERE / 'autochat.py'


def cfg_obj():
    """拿一个 Config，路径规则跟 runner 完全一致。

    为什么要用这个而不是自己拼 HERE / xxx
    --------------------------------------
    面板以前自己算知识库路径（HERE / name），runner 用 Config.knowledge_dir()
    （base_dir / name）。两套算法在单实例下碰巧一样，一旦配了
    实例目录或者把知识库写到别的盘，就各指各的，用户点了「打开知识库」
    看到的不是程序真读的那份。

    现在统一走 Config，面板和 runner 看到的是同一个目录。
    """
    from qq_autochat.config import Config, ConfigError
    try:
        return Config()
    except ConfigError:
        return None


def cfg_knowledge_dir(cfg_path: Path | None = None) -> Path:
    """知识库绝对路径。配置读不到就退回默认位置。"""
    from qq_autochat.config import Config, ConfigError
    if cfg_path:
        try:
            return Config(cfg_path).knowledge_dir()
        except Exception:
            pass
    c = cfg_obj()
    if c is not None:
        try:
            return c.knowledge_dir()
        except Exception:
            pass
    return HERE / '知识库'


# ---------------------------------------------------------------------------
# 多账号实例
# ---------------------------------------------------------------------------
#
# 一个代码目录跑多个 QQ 号：每个号是 实例\<名字>\config.ini 一份配置。
# 侧边栏用它来切换，每个号各自一个进程，互相不影响。
#
# **切换只换界面，不碰进程。** 这是关键：点到别的号时，原来那个号
# 还在群里正常接话，输出继续累积在它自己的缓冲区里，切回来能看到。

INSTANCE_DIR = HERE / '实例'


def list_instances() -> list[tuple[str, Path]]:
    """列出所有账号：(名字, config.ini 路径)。

    以前是「扫 实例\\ 下带 config.ini 的子目录」，现在改由
    `实例\\accounts.ini`（账号清单）决定，扫描逻辑收进
    `qq_autochat.accounts`，两边不会再各扫一套。

    清单不存在时 accounts 会自动按老规矩扫目录并给出迁移结果；
    一个账号都没有时仍退回根配置，名字叫「默认」，保证老用户界面不变。
    返回的是绝对路径，调用方不再受当前工作目录影响。
    """
    try:
        from qq_autochat import accounts
        return accounts.list_instances(HERE)
    except Exception:
        # 清单坏了也不能让控制台打不开：退回最原始的扫描。
        out: list[tuple[str, Path]] = []
        if INSTANCE_DIR.is_dir():
            for p in sorted(INSTANCE_DIR.iterdir()):
                cfg = p / 'config.ini'
                if p.is_dir() and cfg.exists():
                    out.append((p.name, cfg))
        if not out:
            out.append(('默认', CONFIG))
        return out


def instance_label(name: str, cfg: Path) -> str:
    """侧边栏那一行显示什么：名字 + 账号 + 运行状态。"""
    data = read_config(cfg)
    acct = data.get('scope', {}).get('account', '') or '未设账号'
    return f'{name}   {acct}'

MODE_LABEL = {
    'quiet': '安静 —— 只接 @ 和点名',
    'natural': '自然 —— 被叫必回，也会挑话题接',
    'active': '活跃 —— 主动接梗、延伸话题',
}
MODE_ORDER = ['quiet', 'natural', 'active']

SOURCE_LABEL = {
    'tulpa': '全部从 Tulpa 读',
    'local': '全部从本地读',
    'both': '两边都读，合并去重',
    'tulpa+summary': '近期读 Tulpa，更早读摘要',
}
SOURCE_ORDER = ['tulpa', 'both', 'tulpa+summary', 'local']

# 「从 Tulpa 注入 N 条」的上下限。
#
# Tulpa 的 read_conversation 单次最多给 50 条（schema 里写死 maximum=50），
# 超过 50 要靠翻页拼（见 context/tulpa.py 的 read()）。
# 上限 200 = 4 页，再往上 token 涨得比收益快，不给。
RECENT_MIN = 10
RECENT_MAX = 200
RECENT_STEP = 10

# 规则文件。下拉第一项是「默认」，其余是 personas\ 下实际存在的
# AGENTS*.md。配置里存的始终是文件名，不存这个显示标签。
DEFAULT_AGENTS_NAME = 'AGENTS.md'
AGENTS_DEFAULT_LABEL = 'AGENTS（默认）'


# ---------------------------------------------------------------------------
# 配置读写（直接改 ini，不动注释之外的东西）
# ---------------------------------------------------------------------------

def read_config(path: Path | None = None) -> dict:
    """读成简单 dict。配置项少，不用 configparser 那么重。

    path 不传就读根目录那份（老行为）。多账号切换时传实例自己的配置。
    """
    path = Path(path) if path else CONFIG
    data: dict[str, dict[str, str]] = {}
    if not path.exists():
        return data
    section = ''
    for line in path.read_text('utf-8').splitlines():
        s = line.strip()
        if not s or s.startswith((';', '#')):
            continue
        if s.startswith('[') and s.endswith(']'):
            section = s[1:-1].strip()
            data.setdefault(section, {})
        elif '=' in s and section:
            k, v = s.split('=', 1)
            data[section][k.strip()] = v.strip()
    return data


def write_config(data: dict, path: Path | None = None) -> None:
    """把 dict 写回去，保持 section 顺序，不加多余的空行。"""
    path = Path(path) if path else CONFIG
    lines = []
    for section, items in data.items():
        lines.append(f'[{section}]')
        for k, v in items.items():
            lines.append(f'{k} = {v}')
        lines.append('')
    path.write_text('\n'.join(lines), 'utf-8')


def update_config(section: str, key: str, value: str,
                  path: Path | None = None) -> None:
    """只改一行，其它原样保留（包括注释）。

    三种情况要分清：
      ① 段里有这个键      → 改值
      ② 段在，但没这个键   → **插到该段末尾**（不是新建段！）
      ③ 段都不在         → 才追加整个段

    以前 ② 也走 ③ 的路径，结果同一个段被写了两遍：

        [scope]
        ...

        [scope]        ← 重复，configparser 直接抛 DuplicateSectionError
        scope_groups = ...

    程序从此起不来（退出码 1）。这个坑踩过，别再写回去。
    """
    path = Path(path) if path else CONFIG
    if not path.exists():
        return
    text = path.read_text('utf-8')
    lines = text.splitlines()
    out: list[str] = []
    cur = ''
    done = False
    section_seen = False
    # 段末尾该插的位置（最后一个属于该段的非空行之后）
    insert_at = -1

    for line in lines:
        s = line.strip()
        if s.startswith('[') and s.endswith(']'):
            cur = s[1:-1].strip()
            if cur == section:
                section_seen = True
                insert_at = len(out) + 1      # 至少插在段头之后
            out.append(line)
            continue
        if cur == section:
            if s and not s.startswith((';', '#')):
                insert_at = len(out) + 1      # 每遇到有效行就往后挪
            if not done and '=' in s and not s.startswith((';', '#')):
                k = line.split('=', 1)[0].strip()
                if k == key:
                    out.append(f'{key} = {value}')
                    done = True
                    continue
        out.append(line)

    if not done:
        if section_seen:
            # ② 插进已有段，别新建
            at = insert_at if insert_at >= 0 else len(out)
            out.insert(at, f'{key} = {value}')
        else:
            # ③ 真的没有这个段
            if out and out[-1].strip():
                out.append('')
            out.append(f'[{section}]')
            out.append(f'{key} = {value}')
    path.write_text('\n'.join(out) + '\n', 'utf-8')


# ---------------------------------------------------------------------------
# 面板
# ---------------------------------------------------------------------------

class Panel:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title('QQ-autochat控制台 「alphaV0.1.6」（旧版）')
        root.geometry('1040x740')
        root.minsize(900, 580)

        # ---- 多账号状态 ----
        # 每个号一个子进程、一个日志缓冲区。切换只换「当前显示哪个」，
        # 所有进程都继续跑。
        self.instances: list[tuple[str, Path]] = list_instances()
        self.current: str = self.instances[0][0] if self.instances else '默认'
        self.procs: dict[str, subprocess.Popen] = {}
        self.readers: dict[str, threading.Thread] = {}
        # 日志缓冲：名字 -> [(文本, 颜色tag), ...]
        self.buf: dict[str, list[tuple[str, str]]] = {n: [] for n, _ in self.instances}
        self.exit_code: dict[str, int] = {}

        self.groups: list[dict] = []
        self.personas_local: list[str] = []

        cfg = read_config(self.current_cfg())
        self.mode_var = tk.StringVar(value=cfg.get('behavior', {}).get('mode', 'natural'))
        self.auto_restart = tk.BooleanVar(value=False)

        self._build()
        self.refresh_all()
        # 面板一开就把**所有账号**拉到可用状态：起 Tulpa → 接管 OneBot
        # → 对齐 .env → 核对号 → 拉群列表。以前只起当前号的 Tulpa，
        # 切过去才发现没连上。
        self.root.after(300, self._startup_sync)

    # ---------- 当前实例 ----------
    def current_cfg(self) -> Path:
        for name, path in self.instances:
            if name == self.current:
                return path
        return CONFIG

    def current_proc(self) -> subprocess.Popen | None:
        return self.procs.get(self.current)

    def _instance_name_of(self, cfg: Path) -> str:
        for name, path in self.instances:
            if path == cfg:
                return name
        return self.current

    # ---------- 启动同步 ----------
    def _sync_targets(self) -> tuple[list[tuple[str, Path]], list[str]]:
        """启动同步要处理哪些账号，以及在界面上该提一句的「跳过」名单。

        两条限制都来自 `实例\\accounts.ini` 的 [auto] 段：
          * 只自动处理 enabled=true 的账号（新加的空账号默认不启用）
          * 最多自动处理 start_max 个，超出的跳过

        为什么要有上限：一个号一套 Tulpa + OneBot，十个号同时拉起就是
        十份内存、十次接管，机器扛不住也容易被风控盯上。**手动**启动和
        手动「全账号同步」不受这个限制。
        """
        try:
            from qq_autochat import accounts
            items, st = accounts.load(HERE)
            by_name = {a.name: a for a in items}
            cap = max(0, int(st.start_max))
        except Exception:
            return list(self.instances), []

        targets: list[tuple[str, Path]] = []
        skipped: list[str] = []
        for name, path in self.instances:
            acc = by_name.get(name)
            if acc is None:
                # 没有清单时的「默认」（根配置）照旧处理
                if name == '默认':
                    targets.append((name, path))
                continue
            if not acc.enabled:
                skipped.append(name)
                continue
            if len(targets) >= cap:
                skipped.append(name)
                continue
            targets.append((name, path))
        return targets, skipped

    def _startup_sync(self, manual: bool = False):
        """把所有账号拉到可用状态。

        顺序固定，每步都要：
            ① 起 Tulpa
            ② 接管 OneBot（只接这个号的）
            ③ 写回实例配置，并对齐那个 Tulpa 的 .env
            ④ 核对 Tulpa 连的确实是这个号
            ⑤ 拉群列表

        跑在线程里：接管要加载 QQ 进程，两个号加起来十几秒，
        放主线程界面会假死。
        """
        if getattr(self, '_syncing', False):
            return
        self._syncing = True
        if hasattr(self, 'btn_start'):
            self.btn_start.config(state='disabled')

        def log(msg: str, level: str = 'info', who: str = ''):
            tag = 'err' if level == 'err' else 'dim'
            self.append_thread(msg, tag, who or self.current)

        def work():
            try:
                from qq_autochat import startup
            except Exception as exc:
                log(f'[控制台] 同步模块加载失败：{exc}', 'err')
                self.root.after(0, lambda: self._startup_done([]))
                return

            if manual:
                log('[控制台] 手动全账号同步…')
            else:
                log('[控制台] 启动同步：Tulpa → OneBot → 核对 → 群列表')

            if manual:
                targets, skipped = list(self.instances), []
            else:
                targets, skipped = self._sync_targets()
                if skipped:
                    log('[控制台] 没自动拉起：' + '、'.join(skipped)
                        + '（未启用或超过上限，可在账号管理里打开）')

            reports = []
            for name, path in targets:
                try:
                    r = startup.sync_account(
                        name, path,
                        log=lambda m, lv='info', n=name: log(m, lv, n))
                except Exception as exc:
                    r = dict(name=name, ok=False,
                             error=f'{type(exc).__name__}: {exc}')
                reports.append(r)

            self.root.after(0, lambda: self._startup_done(reports))

        threading.Thread(target=work, daemon=True).start()

    def _startup_done(self, reports: list[dict]):
        self._syncing = False
        self.startup_reports = {r['name']: r for r in reports}
        ok = [r for r in reports if r.get('ok')]
        bad = [r for r in reports if not r.get('ok')]

        for r in bad:
            self.append(f'[控制台] {r["name"]} 没同步成功：{r.get("error", "")}',
                        'err', r['name'])

        if reports:
            self.append(f'[控制台] 同步完成：{len(ok)} 个可用'
                        + (f'，{len(bad)} 个失败' if bad else ''), 'dim')

        # 界面恢复：启动按钮按当前号的状态重新算
        self._sync_run_buttons()
        if self.running():
            self.btn_start.config(state='disabled')
        else:
            self.btn_start.config(state='normal')

        # 当前号的群列表用同步结果直接铺，省一次刷新
        cur = self.startup_reports.get(self.current) or {}
        if cur.get('ok'):
            self.groups = list(cur.get('groups') or [])
            self.load_selection()
            self._update_groups_hint()
            self._update_req_hint()
        else:
            self.refresh_groups(auto=False)

    # ---------- 界面 ----------
    def _build(self):
        pad = dict(padx=10, pady=5)

        # 顶部：状态条
        top = tk.Frame(self.root, bg='#263238', height=44)
        top.pack(fill='x')
        top.pack_propagate(False)

        self.status = tk.Label(top, text='● 已停止', bg='#263238', fg='#ef9a9a',
                               font=('Microsoft YaHei UI', 11, 'bold'))
        self.status.pack(side='left', padx=14)
        self.status_detail = tk.Label(top, text='', bg='#263238', fg='#b0bec5',
                                      font=('Microsoft YaHei UI', 9))
        self.status_detail.pack(side='left')

        # 按钮行
        bar = tk.Frame(self.root)
        bar.pack(fill='x', **pad)
        self.btn_start = tk.Button(bar, text='▶  启动', command=self.start,
                                   bg='#2e7d32', fg='white', width=12,
                                   font=('Microsoft YaHei UI', 10, 'bold'),
                                   activebackground='#1b5e20',
                                   activeforeground='white', relief='flat',
                                   disabledforeground='#9e9e9e')
        self.btn_start.pack(side='left')
        self.btn_stop = tk.Button(bar, text='■  停止', command=self.stop,
                                  bg='#c62828', fg='white', width=12,
                                  font=('Microsoft YaHei UI', 10, 'bold'),
                                  activebackground='#8e0000',
                                  activeforeground='white', relief='flat',
                                  state='disabled')
        self.btn_stop.pack(side='left', padx=8)

        tk.Checkbutton(bar, text='意外退出后自动重启', variable=self.auto_restart,
                       font=('Microsoft YaHei UI', 9)).pack(side='left', padx=12)

        tk.Button(bar, text='修改配置', command=self.open_setup,
                  width=10).pack(side='right')
        # 启动时自动同步一次；这个按钮是给「QQ 刚登录」「刚修过配置」用的
        tk.Button(bar, text='一键同步', width=9,
                  command=lambda: self._startup_sync(manual=True)
                  ).pack(side='right', padx=(0, 6))
        # 指令入口：跟 QQ 私聊那条是同一个队列，只是不用掏手机
        tk.Button(bar, text='发指令', command=self.open_instruction,
                  width=8).pack(side='right', padx=(0, 6))
        # 知识库是用户自己写资料的地方，得能一键打开，不然找不到。
        tk.Button(bar, text='打开知识库', command=self.open_knowledge,
                  width=11).pack(side='right', padx=(0, 6))

        # 测试阶段说明条。
        # wait_seconds 决定「没消息时每轮挂多久」，也决定点停止后最多等多久才真的停。
        # 写在这里是因为用户看到它才知道为什么停止不是瞬时的。
        info = tk.Frame(self.root, bg='#fff8e1')
        info.pack(fill='x', padx=10)
        self.info_label = tk.Label(
            info, text='', bg='#fff8e1', fg='#8d6e63', anchor='w',
            font=('Microsoft YaHei UI', 9), justify='left')
        self.info_label.pack(fill='x', padx=8, pady=5)

        # 中部：账号侧边栏 + 左右分栏
        mid = tk.Frame(self.root)
        mid.pack(fill='both', expand=True, padx=10, pady=(0, 6))

        self._build_sidebar(mid)

        body = tk.PanedWindow(mid, orient='horizontal', sashwidth=6,
                              bd=0, bg='#ddd')
        body.pack(side='left', fill='both', expand=True)

        left = tk.Frame(body)
        body.add(left, width=380, minsize=320)
        self._build_left(left)

        right = tk.Frame(body)
        body.add(right, minsize=340)
        self._build_log(right)

        # 底部
        foot = tk.Frame(self.root)
        foot.pack(fill='x', **pad)
        tk.Button(foot, text='清空日志', command=self.clear_log,
                  width=10).pack(side='right')

    def _build_sidebar(self, parent):
        """左侧账号栏。点一下切到那个号，**不会停掉任何正在跑的进程**。

        每个号前面有个圆点：绿=运行中，灰=已停。这样一眼能看出
        哪个号在接话，不用切过去看。
        """
        side = tk.Frame(parent, width=150)
        side.pack(side='left', fill='y', padx=(0, 8))
        side.pack_propagate(False)

        tk.Label(side, text='账号', anchor='w',
                 font=('Microsoft YaHei UI', 9, 'bold'),
                 fg='#455a64').pack(fill='x', pady=(2, 4))

        self.acct_list = tk.Listbox(
            side, font=('Microsoft YaHei UI', 9), activestyle='none',
            exportselection=False, selectmode='browse',
            borderwidth=1, relief='solid', highlightthickness=0)
        self.acct_list.pack(fill='both', expand=True)
        self.acct_list.bind('<<ListboxSelect>>', self._on_pick_account)

        tk.Button(side, text='刷新列表', command=self.reload_instances,
                  font=('Microsoft YaHei UI', 8)).pack(fill='x', pady=(6, 0))

        self._render_accounts()

    # ---------- 账号切换 ----------
    def _render_accounts(self):
        """重画侧边栏。运行中的号前面标 ●，停的标 ○。"""
        if not hasattr(self, 'acct_list'):
            return
        sel = self.current
        self.acct_list.delete(0, 'end')
        for i, (name, cfg) in enumerate(self.instances):
            data = read_config(cfg)
            acct = data.get('scope', {}).get('account', '') or '未设账号'
            running = self._is_running(name)
            mark = '●' if running else '○'
            self.acct_list.insert('end', f' {mark} {name}')
            self.acct_list.insert('end', f'      {acct}')
            # 让两行作为一组高亮：偶数行是名字
        # 找到当前项并选中
        for i, (name, _) in enumerate(self.instances):
            if name == sel:
                self.acct_list.selection_clear(0, 'end')
                self.acct_list.selection_set(i * 2)
                self.acct_list.see(i * 2)
                break

    def _on_pick_account(self, _event=None):
        cur = self.acct_list.curselection()
        if not cur:
            return
        idx = cur[0] // 2          # 两行一组
        if idx >= len(self.instances):
            return
        name = self.instances[idx][0]
        if name != self.current:
            self.switch_to(name)

    def switch_to(self, name: str):
        """切到另一个号。

        **只换界面，不动进程。** 原来那个号的子进程照跑，输出继续进
        它自己的缓冲区；切回来时整段重放给你看，不会丢。

        切换后自动刷新群列表——不刷的话，看到的是上一个号留下的列表，
        很容易勾错群。
        """
        self.current = name
        self._render_log()
        self.refresh_all()
        self._sync_run_buttons()
        self.append(f'[控制台] 已切到「{name}」（其它账号仍在运行）', 'dim')
        # 群列表跟账号走，切过来必须重新拉，否则会看到上一个号的群
        self.refresh_groups(auto=True)

    def reload_instances(self):
        """重新扫 实例\\ 目录。新加的实例不用重启面板。"""
        names_before = [n for n, _ in self.instances]
        self.instances = list_instances()
        for n, _ in self.instances:
            self.buf.setdefault(n, [])
        if self.current not in [n for n, _ in self.instances]:
            self.current = self.instances[0][0] if self.instances else '默认'
        self._render_accounts()
        added = [n for n, _ in self.instances if n not in names_before]
        if added:
            self.append(f'[控制台] 发现新账号：{"、".join(added)}', 'dim')

    def _sync_run_buttons(self):
        """按当前账号的运行状态刷新按钮和顶部状态条。"""
        running = self._is_running(self.current)
        self.btn_start.config(state='disabled' if running else 'normal')
        self.btn_stop.config(state='normal' if running else 'disabled')
        if running:
            self.status.config(text='● 运行中', fg='#a5d6a7')
            self.status_detail.config(text=f'（{self.current}）')
        else:
            code = self.exit_code.get(self.current)
            self.status.config(text='● 已停止', fg='#ef9a9a')
            self.status_detail.config(
                text=f'（{self.current}）' if code is None else f'（{self.current}，退出码 {code}）')

    def _render_log(self):
        """把当前账号的日志缓冲区整段画出来。"""
        if not hasattr(self, 'log'):
            return
        self.log.configure(state='normal')
        self.log.delete('1.0', 'end')
        for text, tag in self.buf.get(self.current, []):
            self.log.insert('end', text + '\n', tag or ())
        self.log.see('end')
        self.log.configure(state='disabled')

    def _build_left(self, parent):
        # 选群
        grp = tk.LabelFrame(parent, text='要接话的群')
        grp.pack(fill='both', expand=True, pady=(0, 6))

        lst_wrap = tk.Frame(grp)
        lst_wrap.pack(fill='both', expand=True, padx=6, pady=6)
        self.group_list = tk.Listbox(lst_wrap, selectmode='multiple',
                                     font=('Microsoft YaHei UI', 9),
                                     activestyle='none', exportselection=False)
        sb = ttk.Scrollbar(lst_wrap, orient='vertical', command=self.group_list.yview)
        self.group_list.configure(yscrollcommand=sb.set)
        self.group_list.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')
        # 勾选就自动保存+授权。Ctrl/Shift 连选时会连着触发好几次，
        # 所以走防抖：停手 800ms 才真正执行。
        self.group_list.bind('<<ListboxSelect>>', self._on_group_select)
        self._groups_job = None
        self._grant_pending = False

        row = tk.Frame(grp)
        row.pack(fill='x', padx=6, pady=(0, 6))
        tk.Button(row, text='从 Tulpa 刷新', command=self.refresh_groups,
                  width=14).pack(side='left')
        tk.Button(row, text='全不选', width=8,
                  command=self._clear_groups).pack(side='left', padx=6)
        # 勾选已经自动授权了，这个按钮是给想再确认一次的人用的
        tk.Button(row, text='重新授权', width=10,
                  command=self.save_groups).pack(side='right')

        # 群要求：给这个群单独写一份「必须遵守的事」。
        # 单独一行，不跟授权按钮挤在一起——那两个按钮已经占满一行了。
        req_row = tk.Frame(grp)
        req_row.pack(fill='x', padx=6, pady=(0, 2))
        tk.Button(req_row, text='群要求…', width=9,
                  command=self.open_requirements).pack(side='left')
        self.req_hint = tk.Label(req_row, text='给这个群单独提要求',
                                 fg='#888', anchor='w',
                                 font=('Microsoft YaHei UI', 8))
        self.req_hint.pack(side='left', padx=6)

        # 好友私聊：一对一接话，跟群是两套会话
        dm_row = tk.Frame(grp)
        dm_row.pack(fill='x', padx=6, pady=(0, 4))
        tk.Button(dm_row, text='好友私聊…', width=9,
                  command=self.open_friends).pack(side='left')
        self.friends_hint = tk.Label(dm_row, text='私聊：未开启', fg='#888',
                                     anchor='w',
                                     font=('Microsoft YaHei UI', 8))
        self.friends_hint.pack(side='left', padx=6)

        # 快捷回复：群里发 /rule 直接回预置内容，不经过模型
        qr_row = tk.Frame(grp)
        qr_row.pack(fill='x', padx=6, pady=(0, 4))
        tk.Button(qr_row, text='快捷回复…', width=9,
                  command=self.open_quick_reply).pack(side='left')
        self.quick_hint = tk.Label(qr_row, text='', fg='#888',
                                   anchor='w',
                                   font=('Microsoft YaHei UI', 8))
        self.quick_hint.pack(side='left', padx=6)

        self.groups_hint = tk.Label(grp, text='勾选即自动授权',
                                    fg='#888', anchor='w',
                                    font=('Microsoft YaHei UI', 8))
        self.groups_hint.pack(fill='x', padx=8, pady=(0, 4))

        # 上下文来源 + 注入条数
        ctx = tk.LabelFrame(parent, text='上下文')
        ctx.pack(fill='x', pady=(0, 6))
        self.source_var = tk.StringVar()
        for key in SOURCE_ORDER:
            tk.Radiobutton(ctx, text=SOURCE_LABEL[key], value=key,
                           variable=self.source_var, command=self.save_source,
                           anchor='w', font=('Microsoft YaHei UI', 9)
                           ).pack(fill='x', padx=6, pady=1)

        nrow = tk.Frame(ctx)
        nrow.pack(fill='x', padx=6, pady=(6, 2))
        tk.Label(nrow, text='从 Tulpa 注入', font=('Microsoft YaHei UI', 9)
                 ).pack(side='left')
        self.recent_var = tk.StringVar()
        spin = tk.Spinbox(nrow, textvariable=self.recent_var,
                          from_=RECENT_MIN, to=RECENT_MAX,
                          increment=RECENT_STEP, width=6, command=self.save_recent)
        spin.pack(side='left', padx=4)
        spin.bind('<Return>', lambda e: self.save_recent())
        spin.bind('<FocusOut>', lambda e: self.save_recent())
        tk.Label(nrow, text='条', font=('Microsoft YaHei UI', 9)).pack(side='left')
        self.recent_hint = tk.Label(ctx, text='', fg='#888', anchor='w',
                                    justify='left', font=('Microsoft YaHei UI', 8))
        self.recent_hint.pack(fill='x', padx=6, pady=(0, 4))

        # 人格
        per = tk.LabelFrame(parent, text='人格')
        per.pack(fill='x', pady=(0, 6))
        prow = tk.Frame(per)
        prow.pack(fill='x', padx=6, pady=(6, 2))
        tk.Label(prow, text='文件', width=6, anchor='w',
                 font=('Microsoft YaHei UI', 9)).pack(side='left')
        self.persona_box = ttk.Combobox(prow, state='readonly', width=24)
        self.persona_box.pack(side='left', fill='x', expand=True)
        self.persona_box.bind('<<ComboboxSelected>>', lambda e: self.save_persona())

        # 规则文件。跟人格是两件事：人格说「我是谁」，规则说「什么情况怎么办」。
        # 默认按账号自动选 AGENTS-{账号}.md，这里也能手动指定。
        rrow = tk.Frame(per)
        rrow.pack(fill='x', padx=6, pady=(0, 2))
        tk.Label(rrow, text='规则', width=6, anchor='w',
                 font=('Microsoft YaHei UI', 9)).pack(side='left')
        self.agents_box = ttk.Combobox(rrow, state='readonly', width=24)
        self.agents_box.pack(side='left', fill='x', expand=True)
        self.agents_box.bind('<<ComboboxSelected>>', lambda e: self.save_agents())
        self.agents_hint = tk.Label(per, text='', fg='#888', anchor='w',
                                    justify='left',
                                    font=('Microsoft YaHei UI', 8))
        self.agents_hint.pack(fill='x', padx=6, pady=(0, 6))

        # 接话频率
        frq = tk.LabelFrame(parent, text='接话频率')
        frq.pack(fill='x')
        for key in MODE_ORDER:
            tk.Radiobutton(frq, text=MODE_LABEL[key], value=key,
                           variable=self.mode_var, command=self.save_mode,
                           anchor='w', font=('Microsoft YaHei UI', 9)
                           ).pack(fill='x', padx=6, pady=1)

    def _build_log(self, parent):
        box = tk.LabelFrame(parent, text='运行日志')
        box.pack(fill='both', expand=True)
        self.log = scrolledtext.ScrolledText(
            box, font=('Consolas', 9), bg='#1e1e1e', fg='#d4d4d4',
            insertbackground='white', wrap='word', state='disabled')
        self.log.pack(fill='both', expand=True, padx=4, pady=4)
        self.log.tag_config('sent', foreground='#4ec9b0')
        self.log.tag_config('dry', foreground='#dcdcaa')
        self.log.tag_config('err', foreground='#f48771')
        self.log.tag_config('dim', foreground='#808080')
        self.log.tag_config('tool', foreground='#569cd6')

    # ---------- 日志 ----------
    def append(self, text: str, tag: str = '', who: str | None = None) -> None:
        """记一行日志。

        who 是谁的日志，默认当前账号。非当前账号的行只进缓冲区、
        不画出来——这样切换过去时能看到完整历史，而当前界面不会被
        另一个号的输出刷屏。
        """
        who = who or self.current
        self.buf.setdefault(who, []).append((text, tag))
        if who != self.current:
            return
        self.log.configure(state='normal')
        self.log.insert('end', text + '\n', tag or ())
        self.log.see('end')
        self.log.configure(state='disabled')

    def clear_log(self):
        """只清当前账号的。别的号的日志留着。"""
        self.buf[self.current] = []
        self.log.configure(state='normal')
        self.log.delete('1.0', 'end')
        self.log.configure(state='disabled')

    # ---------- 读配置 ----------
    def refresh_all(self):
        self.refresh_personas()
        self.refresh_agents()
        self.load_selection()
        cfg = read_config(self.current_cfg())
        self.mode_var.set(cfg.get('behavior', {}).get('mode', 'natural'))
        src = cfg.get('context', {}).get('source', 'both')
        self.source_var.set(src if src in SOURCE_LABEL else 'both')
        self.recent_var.set(cfg.get('context', {}).get('recent', '50'))
        self._update_recent_hint(self.source_var.get())
        self._update_req_hint()
        self._update_friends_hint()
        self._update_quick_hint()
        self.refresh_info()

    def refresh_info(self):
        """更新测试阶段说明条。wait_seconds 从配置现读，改了这里也跟着变。"""
        cfg = read_config(self.current_cfg())
        wait = cfg.get('behavior', {}).get('wait_seconds', '120')
        dry = cfg.get('safety', {}).get('dry_run', 'true').lower() in ('true', '1')
        parts = [f'当前账号：{self.current}']
        parts.append(f'wait_seconds = {wait} 秒')
        # 这行以前写的是「点停止要等这一轮结束」——不对。
        # 停止是直接 terminate，进程立刻没。真正会长的是**杀掉之后**
        # Tulpa 那边还挂着这次等待，到超时才释放；这段时间内重启会撞
        # 「已有 Agent 在等待」。所以这个值决定的是重启能不能马上接上。
        parts.append('（空闲时每轮最多挂这么久；进程被杀后 Tulpa 那边要等满才放，'
                     '改小一点重启更快接上）')
        if dry:
            parts.append('· 当前试运行，不会真发群消息')
        self.info_label.config(text=' | '.join(parts))

    def _persona_dirs(self) -> list[Path]:
        """人格/规则可能在哪些目录：当前实例优先，程序根目录兜底。

        跟 Config._search_bases() 同一个顺序，这样下拉里列出来的
        和程序实际能找到的一致。
        """
        out = [self.current_cfg().parent / 'personas']
        if out[0] != HERE / 'personas':
            out.append(HERE / 'personas')
        return [d for d in out if d.is_dir()]

    def refresh_personas(self):
        names: list[str] = []
        for d in self._persona_dirs():
            for p in sorted(d.glob('*.md')):
                if p.name not in names:
                    names.append(p.name)
        self.personas_local = names
        self.persona_box['values'] = names
        cur = read_config(self.current_cfg()).get('behavior', {}).get('persona', '')
        if cur in names:
            self.persona_box.set(cur)
        elif names:
            self.persona_box.set(names[0])

    def refresh_agents(self):
        """列出 personas 下的规则文件，并显示当前实际生效的是哪份。

        下拉里第一项固定是「默认」，对应配置里的 AGENTS.md。
        其余是把 personas\\AGENTS*.md 都列出来，包括按账号命名的那些。
        """
        names: list[str] = []
        for d in self._persona_dirs():
            for p in sorted(d.glob('AGENTS*.md')):
                if p.name not in names:
                    names.append(p.name)
        self.agents_files = names
        self.agents_box['values'] = [AGENTS_DEFAULT_LABEL] + names

        cfg = read_config(self.current_cfg())
        cur = cfg.get('behavior', {}).get('agents', '').strip()
        if cur and cur in names:
            self.agents_box.set(cur)
        else:
            self.agents_box.set(AGENTS_DEFAULT_LABEL)

        # 提示当前实际会读到哪份，省得用户自己去猜解析顺序
        acc = cfg.get('scope', {}).get('account', '').strip()
        own = f'AGENTS-{acc}.md' if acc else ''
        if cur and cur not in ('', DEFAULT_AGENTS_NAME) and cur in names:
            hint = f'已指定 {cur}'
        elif own and own in names:
            hint = f'账号 {acc} · 自动用 {own}'
        elif DEFAULT_AGENTS_NAME in names:
            hint = (f'账号 {acc} · 用默认规则' if acc else '用默认规则')
        else:
            hint = '没有规则文件，只用内置规则'
        self.agents_hint.config(text=hint)

    def save_agents(self):
        picked = self.agents_box.get().strip()
        name = DEFAULT_AGENTS_NAME if picked == AGENTS_DEFAULT_LABEL else picked
        if not name:
            return
        update_config('behavior', 'agents', name, self.current_cfg())
        self.append(f'[控制台] 规则文件改为 {name}', 'dim')
        self.refresh_agents()
        if self.running():
            self.append('[控制台] 规则文件需要重启程序才生效', 'err')

    def load_selection(self):
        """把配置里的群号应用到列表（列表还没加载就从配置里显示）。"""
        saved = read_config(self.current_cfg()).get('behavior', {}).get('groups', '')
        want = {g.strip() for g in saved.split(',') if g.strip()}
        self.group_list.delete(0, 'end')
        if not self.groups:
            for g in sorted(want):
                self.group_list.insert('end', f'{g}')
                self.group_list.selection_set('end')
            return
        for i, g in enumerate(self.groups):
            short = g['conversation_id'].split(':')[-1]
            label = f'{g["name"]}   {short}'
            self.group_list.insert('end', label)
            if short in want:
                self.group_list.selection_set(i)

    # ---------- 群列表 ----------
    # ---------- Tulpa 连接 ----------
    def _tulpa_api(self, url: str, method: str, path: str,
                   body=None, write: bool = False):
        """调 Tulpa 的界面接口。

        写操作要带 x-chatweave-ui，否则 403——这是 Tulpa 防跨站的做法，
        不是防脚本。返回 (状态码, 数据)。
        """
        headers = {'Content-Type': 'application/json'}
        if write:
            headers['x-chatweave-ui'] = '1'
        data = json.dumps(body).encode('utf-8') if body is not None else None
        req = urllib.request.Request(f'{url}{path}', data=data,
                                     method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return resp.status, json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode('utf-8', 'replace')
            try:
                return exc.code, json.loads(raw)
            except json.JSONDecodeError:
                return exc.code, raw

    def ensure_scope(self) -> tuple[str, str, str]:
        """确保配置里有 MCP 地址和 token。返回 (账号, mcp_url, token)。

        没有 token 就现场建一个：
          ① 建临时连接（全量群）→ 拿 token → 用它列群
          ② 立刻撤销临时连接
          ③ 用勾选的群建正式连接
        这一步在 _connect_and_pick 里做，这里只负责判断缺什么。
        """
        cfg = read_config(self.current_cfg())
        scope = cfg.get('scope', {})
        tulpa = scope.get('tulpa_url', 'http://127.0.0.1:7861')
        return scope.get('account', ''), scope.get('mcp_url', ''), scope.get('mcp_token', '')

    def _need_setup(self) -> bool:
        """是不是还没建过连接。"""
        _, mcp, tok = self.ensure_scope()
        return not (mcp and tok)

    # 建连接时要带的权限。加在这里，_regrant 会把它写进 scope_caps，
    # 下次启动发现没写就会自动重建一次——不然老连接永远没有新权限。
    CONNECTION_CAPS = {'chat': True, 'send': True, 'chat_images': True}

    def _caps_key(self) -> str:
        """权限组合的指纹，存在 [scope] scope_caps。

        用来判断「连接的能力变了没」：以前只比群/好友范围，
        加了 chat_images 之后老连接永远不会重建，得有个东西让它重建一次。
        """
        return ','.join(sorted(k for k, v in self.CONNECTION_CAPS.items() if v))

    def _build_connection(self, tulpa_url: str, picked: list[dict] | None):
        """建 MCP 连接。picked 为空时建全量的（仅用于列群，用完要撤）。"""
        body = {
            'name': 'qq-autochat' if picked else 'qq-autochat-probe',
            'platforms': ['qq'],
            **self.CONNECTION_CAPS,
        }
        if picked:
            body['conversations'] = [['qq', g['conversation_id']] for g in picked]
        else:
            body['all_conversations'] = True
        code, data = self._tulpa_api(tulpa_url, 'POST', '/api/mcp/connections',
                                     body, write=True)
        if code != 200 or not isinstance(data, dict) or not data.get('token'):
            detail = data.get('detail') if isinstance(data, dict) else str(data)
            raise RuntimeError(f'建连接失败（HTTP {code}）：{detail}')
        return data

    def _revoke(self, tulpa_url: str, gid: str) -> None:
        try:
            self._tulpa_api(tulpa_url, 'POST',
                            f'/api/mcp/connections/{gid}/revoke', {}, write=True)
        except Exception:
            pass

    def _clear_groups(self):
        """全不选。只清界面上的勾，不动已有授权。"""
        self.group_list.selection_clear(0, 'end')

    # ---------- 群列表 ----------
    def _on_group_select(self, _event=None):
        """勾选后自动保存 + 授权（防抖 800ms）。

        用户的心智很简单：「我勾了就得能接话」。勾完不用再点
        「保存选择」——那个按钮保留着，给习惯确认的人用。
        """
        if self._groups_job is not None:
            try:
                self.root.after_cancel(self._groups_job)
            except Exception:
                pass
        self._groups_job = self.root.after(800, self._apply_group_selection)

    def _apply_group_selection(self):
        self._groups_job = None
        if getattr(self, '_grant_pending', False):
            # 上一次授权还没回来，稍后再试，别并发建连接
            self._groups_job = self.root.after(1000, self._apply_group_selection)
            return
        if not self.groups:
            return
        picked = list(self.group_list.curselection())
        if not picked:
            # 全不选不是「授权空群」，只是还没选，不动授权
            return
        self.save_groups(quiet=True)

    def refresh_groups(self, auto: bool = False):
        """列群。**始终**用临时全量连接去拉，用完立刻撤销。

        auto=True 是切账号时自动触发的。区别只在于日志少说两句，
        以及**结果要认领得住**：连着切两个号时，前一次的结果可能后到，
        不能让它盖掉后一次。所以每次刷新带一个序号，只有最新的算数。

        为什么不能复用现有的授权
        ------------------------
        授权是**限定范围**的：建连接时只写了某几个群，那之后
        list_chat_groups 就只返回这几个。于是用户点「刷新」只能看到
        自己上次选过的群，想加新群永远加不进来——死循环。

        以前这里是「有 token 就直接用」，结果鉴镜只显示 1 个群（因为它
        只授权了 1 个），而不是它实际在的 5 个。改成无条件走临时连接。

        临时连接是全量的（all_conversations），只用来读目录，
        读完马上撤销，不留痕迹。
        """
        cfg = read_config(self.current_cfg())
        scope = cfg.get('scope', {})
        tulpa_url = scope.get('tulpa_url', 'http://127.0.0.1:7861').rstrip('/')
        account = scope.get('account', '') or '?'
        who = self.current

        # 序号：晚发起的一定赢，早发起的结果直接丢掉
        self._groups_seq = getattr(self, '_groups_seq', 0) + 1
        seq = self._groups_seq

        if auto:
            self.append(f'[控制台] 切到「{who}」，自动刷新群列表…', 'dim', who)
        else:
            self.append(f'[控制台] 正在获取群列表（{who} / {account}）…', 'dim', who)
        self._groups_busy = True

        def work():
            try:
                from qq_autochat.mcp_client import MCPClient
                if not auto:
                    self.append_thread('[控制台] 建一个临时全量连接去拉群列表…',
                                       who=who)
                temp = self._build_connection(tulpa_url, None)
                try:
                    code, st = self._tulpa_api(tulpa_url, 'GET', '/api/mcp')
                    url = st.get('url') if isinstance(st, dict) else ''
                    if not url:
                        raise RuntimeError('Tulpa 没返回 MCP 地址')
                    client = MCPClient(url, temp['token'])
                    client.initialize()
                    data = client.call('list_chat_groups')
                finally:
                    self._revoke(tulpa_url, temp['id'])

                rows = (data.get('items') or data.get('groups') or []) \
                    if isinstance(data, dict) else []
                out = []
                for g in rows:
                    cid = str(g.get('conversation_id') or '')
                    if cid:
                        out.append({'conversation_id': cid,
                                    'name': str(g.get('name') or g.get('group_name') or '')})
                self.root.after(0, lambda: self._groups_ready(out, seq, who))
            except Exception as exc:
                msg = f'{type(exc).__name__}: {exc}'
                self.root.after(0, lambda: self._groups_failed(msg, seq, who))

        threading.Thread(target=work, daemon=True).start()

    def append_thread(self, text: str, tag: str = 'dim', who: str | None = None):
        self.root.after(0, lambda: self.append(text, tag, who))

    def _groups_ready(self, rows: list[dict], seq: int = 0, who: str = ''):
        # 晚发起的结果才能落地，早到的直接丢——连着切号时必需
        if seq and seq != getattr(self, '_groups_seq', 0):
            return
        self._groups_busy = False
        # 结果属于发起时的那个号，切走了就不要往当前界面塞
        if who and who != self.current:
            return
        self.groups = rows
        self.load_selection()
        self.append(f'[控制台] 拿到 {len(rows)} 个群', 'dim')
        self._update_groups_hint()

    def _update_groups_hint(self):
        """底部小字：说清楚授权覆盖到哪几个群，别让人猜。"""
        if not hasattr(self, 'groups_hint'):
            return
        scope = read_config(self.current_cfg()).get('scope', {})
        granted = {x.strip() for x in (scope.get('scope_groups') or '').split(',') if x.strip()}
        if granted:
            self.groups_hint.config(
                text=f'勾选即自动授权 · 当前授权 {len(granted)} 个群：'
                     f'{"、".join(sorted(granted))}', fg='#888')
        else:
            self.groups_hint.config(
                text='勾选即自动授权 · 还没有授权任何群', fg='#c62828')

    def _groups_failed(self, msg: str, seq: int = 0, who: str = ''):
        if seq and seq != getattr(self, '_groups_seq', 0):
            return
        self._groups_busy = False
        if who and who != self.current:
            return
        self.append(f'[控制台] 获取群列表失败：{msg}', 'err')
        messagebox.showerror(
            '拿不到群列表',
            f'{msg}\n\n检查项：\n'
            f'  1. Tulpa 开着没有\n'
            f'  2. Tulpa 里 MCP 服务是否已启用\n'
            f'  3. OneBot 是否在线')

    def save_groups(self, quiet: bool = False):
        """保存勾选的群，并让 Tulpa 的授权覆盖「群 + 已勾的好友」。

        授权是**一份会话清单**，群和私聊必须在同一个连接里——分成两个
        连接就要两份 token，配置里只能存一份，等于把私聊弄丢。
        """
        picked = [self.groups[i] for i in self.group_list.curselection()
                  if i < len(self.groups)]
        cfg_path = self.current_cfg()
        if picked:
            # 防串号闸：列表里的 conversation_id 带着账号前缀。如果它跟本实例
            # 配置的账号不一致，说明 Tulpa 连到了**另一个号**的 OneBot——
            # 这时候保存会把别人的号写进这个实例的配置（真踩过：知镜被写成
            # 鉴镜的号，群也变成了鉴镜的群）。宁可不保存。
            want = ((read_config(cfg_path).get('scope', {}) or {}).get('account')
                    or '').strip()
            accts = {str(g.get('conversation_id', '')).split(':')[0] for g in picked}
            wrong = sorted(a for a in accts if a and want and a != want)
            if wrong:
                self.append(
                    f'[控制台] 没有保存：列表里的号 {", ".join(wrong)} '
                    f'和本实例的账号 {want} 对不上。'
                    f'Tulpa 可能连到了另一个号的 OneBot。', 'err')
                return
            groups = ','.join(g['conversation_id'].split(':')[-1] for g in picked)
            update_config('behavior', 'groups', groups, cfg_path)
            update_config('scope', 'account',
                          picked[0]['conversation_id'].split(':')[0], cfg_path)
            if not quiet:
                self.append(f'[控制台] 已保存 {len(picked)} 个群：{groups}', 'dim')
        else:
            # 列表还没加载就点保存时，别把配置里已有的群抹掉
            cfg_now = read_config(cfg_path)
            if not (cfg_now.get('behavior', {}) or {}).get('groups'):
                if not quiet:
                    messagebox.showwarning('没选群', '一个群都没选，程序跑起来不会说话。')
                return
        self._regrant(quiet, self.current)

    def _regrant(self, quiet: bool = False, who: str = ''):
        """按配置里的 groups + friends 重建授权。范围没变就沿用。"""
        who = who or self.current
        cfg_path = dict(self.instances).get(who, self.current_cfg())
        cfg = read_config(cfg_path)
        scope = cfg.get('scope', {})
        beh = cfg.get('behavior', {})
        tulpa_url = scope.get('tulpa_url', 'http://127.0.0.1:7861').rstrip('/')
        account = scope.get('account', '') or ''

        def clean(s: str) -> str:
            return ','.join(x.strip() for x in (s or '').split(',') if x.strip())

        groups = clean(beh.get('groups', ''))
        friends = clean(beh.get('friends', ''))

        items: list[dict] = []
        if account:
            items += [{'conversation_id': f'{account}:group:{g}'}
                      for g in groups.split(',') if g]
            items += [{'conversation_id': f'{account}:direct:{f}'}
                      for f in friends.split(',') if f]
        if not items:
            return

        def _norm(s: str) -> set:
            return {x.strip() for x in (s or '').split(',') if x.strip()}

        if (_norm(scope.get('scope_groups')) == _norm(groups)
                and _norm(scope.get('scope_friends')) == _norm(friends)
                and scope.get('scope_caps') == self._caps_key()
                and scope.get('mcp_token')):
            if not quiet:
                self.append('[控制台] 授权范围没变，沿用现有连接', 'dim', who)
            return

        if not account:
            self.append('[控制台] 不知道账号号，没法建授权', 'err', who)
            return

        self.append(f'[控制台] 授权范围变了，正在重建（{len(items)} 个会话）…',
                    'dim', who)
        self._grant_pending = True

        def work():
            try:
                conn = self._build_connection(tulpa_url, items)
                code, st = self._tulpa_api(tulpa_url, 'GET', '/api/mcp')
                url = st.get('url') if isinstance(st, dict) else ''
                self.root.after(0, lambda: self._grant_done(
                    conn, url, groups, friends, quiet, who))
            except Exception as exc:
                msg = f'{type(exc).__name__}: {exc}'
                self.root.after(0, lambda: self._grant_failed(msg, who))

        threading.Thread(target=work, daemon=True).start()

    def _grant_done(self, conn: dict, mcp_url: str, groups: str, friends: str = '',
                    quiet: bool = False, who: str = ''):
        cfg_path = dict(self.instances).get(who, self.current_cfg())
        update_config('scope', 'mcp_url', mcp_url, cfg_path)
        update_config('scope', 'mcp_token', conn['token'], cfg_path)
        update_config('scope', 'scope_groups', groups, cfg_path)
        update_config('scope', 'scope_friends', friends, cfg_path)
        update_config('scope', 'scope_caps', self._caps_key(), cfg_path)
        self._grant_pending = False
        n = len([g for g in groups.split(',') if g.strip()])
        m = len([f for f in friends.split(',') if f.strip()])
        tail = f' + {m} 个好友私聊' if m else ''
        self.append(f'[控制台] 授权完成（{n} 个群{tail}），token 已写入配置',
                    'dim', who)
        if who == self.current:
            self.refresh_info()
        if self._is_running(who):
            self.append('[控制台] 授权变了，要重启程序才生效', 'err', who)

    def _grant_failed(self, msg: str, who: str = ''):
        self._grant_pending = False
        self.append(f'[控制台] 建授权失败：{msg}', 'err', who)
        messagebox.showerror('建授权失败', msg)

    def save_persona(self):
        name = self.persona_box.get().strip()
        if name:
            update_config('behavior', 'persona', name, self.current_cfg())
            self.append(f'[控制台] 人格改为 {name}', 'dim')

    def save_mode(self):
        update_config('behavior', 'mode', self.mode_var.get(), self.current_cfg())
        self.append(f'[控制台] 接话频率改为 {MODE_LABEL[self.mode_var.get()]}', 'dim')

    # ---------- 上下文 ----------
    def save_source(self):
        key = self.source_var.get()
        update_config('context', 'source', key, self.current_cfg())
        self.append(f'[控制台] 上下文来源改为「{SOURCE_LABEL.get(key, key)}」', 'dim')
        self._update_recent_hint(key)
        if self.running():
            self.append('[控制台] 上下文来源需要重启程序才生效', 'err')

    def save_recent(self):
        raw = self.recent_var.get().strip()
        if not raw.isdigit():
            return
        n = max(RECENT_MIN, min(RECENT_MAX, int(raw)))
        self.recent_var.set(str(n))
        update_config('context', 'recent', str(n), self.current_cfg())
        self.append(f'[控制台] 从 Tulpa 注入 {n} 条原文'
                    + ('（要翻页取）' if n > 50 else ''), 'dim')
        self._update_recent_hint(self.source_var.get())
        if self.running():
            self.append('[控制台] 注入条数需要重启程序才生效', 'err')

    def _update_recent_hint(self, source: str):
        if source in ('tulpa', 'tulpa+summary'):
            n = self.recent_var.get()
            try:
                pages = (int(n) + 49) // 50
            except ValueError:
                pages = 1
            extra = f'（分 {pages} 次取）' if pages > 1 else ''
            self.recent_hint.config(
                text=f'从 Tulpa 读最近 {n} 条原文{extra}。'
                     f'条数越多越准，也越费 token。')
        else:
            self.recent_hint.config(
                text='当前来源不直接读 Tulpa 原文，这一项不生效。')

    def open_setup(self):
        """打开配置窗口，直接编辑**当前账号**那份 config.ini。

        以前是「把实例配置复制到根 config.ini → 打开 → 关窗写回」，
        问题是窗口被强杀/崩溃就写不回去，根配置会停在临时状态，
        而实例的修改也丢了。现在 setup_gui 支持 --config，
        直接传路径，根配置一个字都不碰。
        """
        if not SETUP.exists():
            messagebox.showerror('找不到配置程序', f'{SETUP} 不存在')
            return

        cfg_path = self.current_cfg()
        cmd = [sys.executable, str(SETUP)]
        if cfg_path != CONFIG:
            cmd += ['--config', str(cfg_path)]
        self.append(f'[控制台] 配置窗口显示「{self.current}」', 'dim', self.current)

        try:
            proc = subprocess.Popen(cmd, cwd=str(HERE))
        except OSError as exc:
            messagebox.showerror('打不开', str(exc))
            return

        def watch():
            proc.wait()
            self.root.after(0, self.refresh_all)
        threading.Thread(target=watch, daemon=True).start()

    def open_knowledge(self):
        """打开知识库目录，让用户往里写资料。

        这是「资料」不是「记忆」：AI 用 search_local_docs 按关键词查，
        不去翻聊天记录。目录不存在就建一个，别让用户先想怎么建。

        路径统一走 cfg_knowledge_dir()，跟 runner 读的是同一个目录。
        按**当前账号**的配置算，所以切到知镜打开的是知镜那份知识库。
        """
        kdir = cfg_knowledge_dir(self.current_cfg())
        try:
            kdir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror('建不了知识库目录', f'{kdir}\n\n{exc}')
            return
        try:
            n = len(list(kdir.glob('*.md')))
            os.startfile(str(kdir))        # Windows 用它打开资源管理器
            self.append(f'[控制台] 打开知识库 {kdir}（{n} 个 .md）', 'dim')
            if n == 0:
                self.append('[控制台] 里面还是空的，可以照「说明.md」写',
                            'dim')
        except OSError as exc:
            # 打不开就把路径给用户，别让人猜在哪
            messagebox.showinfo('知识库位置', f'{kdir}\n\n（自动打开失败：{exc}）')

    # ---------- 群要求 ----------
    def _requirement_groups(self) -> list[tuple[str, str]]:
        """能写要求的群。返回 [(显示名, 群号)]。

        来源三处合起来，少一处就会出现「明明有这个群，列表里却没有」：
          - Tulpa 刷新出来的群（带名字，最好看）
          - 配置里已勾选的群（Tulpa 没连上时也能编辑）
          - 群要求目录里已经有文件的群（删了群也还能找回自己写过什么）
        """
        seen: dict[str, str] = {}
        for g in (getattr(self, 'groups', None) or []):
            cid = str(g.get('conversation_id') or '')
            if not cid:
                continue
            gid = cid.split(':')[-1]
            if gid:
                seen.setdefault(gid, str(g.get('name') or ''))

        try:
            cfg = read_config(self.current_cfg())
            raw = cfg.get('behavior', {}).get('groups', '')
            for item in raw.split(','):
                gid = item.strip().split(':')[-1]
                if gid:
                    seen.setdefault(gid, '')
        except Exception:
            pass

        try:
            for p in (self.current_cfg().parent / '群要求').glob('*.md'):
                seen.setdefault(p.stem, '')
        except OSError:
            pass

        return [(f'{name}   {gid}' if name else gid, gid)
                for gid, name in seen.items()]

    def _update_req_hint(self):
        """主界面小字：当前服务的这个群有没有写要求。"""
        if not hasattr(self, 'req_hint'):
            return
        try:
            from qq_autochat.requirements import Requirements
            reqs = Requirements(self.current_cfg().parent)
            gid = ''
            try:
                raw = read_config(self.current_cfg()).get('behavior', {}).get('groups', '')
                gid = next((x.strip().split(':')[-1]
                            for x in raw.split(',') if x.strip()), '')
            except Exception:
                pass
            info = reqs.info(gid) if gid else {'has': False}
            if info['has']:
                self.req_hint.config(
                    text=f'群 {gid} 已有要求（{info["chars"]} 字）', fg='#2e7d32')
            else:
                self.req_hint.config(text='给这个群单独提要求', fg='#888')
        except Exception:
            pass

    def open_requirements(self):
        """群要求编辑窗口。

        为什么做成弹窗而不是塞进左栏：
        左栏已经四块了，再挤一个多行文本框，群列表就没地方了。
        而且要求这东西一次可能写十几行，需要够大的编辑区。
        """
        from qq_autochat.requirements import Requirements

        rows = self._requirement_groups()
        if not rows:
            messagebox.showinfo(
                '还没有群',
                '先点「从 Tulpa 刷新」把群列出来，再写要求。', parent=self.root)
            return

        cfg_path = self.current_cfg()
        base = cfg_path.parent
        cfg = read_config(cfg_path)
        owner0 = (cfg.get('behavior', {}) or {}).get('owner_qq', '') or ''

        win = tk.Toplevel(self.root)
        win.title(f'群要求 — {self.current}')
        win.transient(self.root)
        win.geometry('640x560')
        win.minsize(520, 440)

        top = tk.Frame(win)
        top.pack(fill='x', padx=10, pady=(10, 4))
        tk.Label(top, text='群', font=('Microsoft YaHei UI', 9)).pack(side='left')
        labels = [label for label, _gid in rows]
        by_label = dict(rows)
        box = ttk.Combobox(top, state='readonly', values=labels, width=30)
        box.pack(side='left', padx=6, fill='x', expand=True)

        # 默认选当前在服务的那个群，省得用户再挑一次
        default_gid = ''
        try:
            raw = (cfg.get('behavior', {}) or {}).get('groups', '')
            default_gid = next((x.strip().split(':')[-1]
                                for x in raw.split(',') if x.strip()), '')
        except Exception:
            pass
        for i, (label, gid) in enumerate(rows):
            if gid == default_gid:
                box.current(i)
                break
        else:
            box.current(0)

        orow = tk.Frame(win)
        orow.pack(fill='x', padx=10, pady=(0, 6))
        tk.Label(orow, text='我的 QQ', font=('Microsoft YaHei UI', 9)).pack(side='left')
        owner_var = tk.StringVar(value=owner0)
        tk.Entry(orow, textvariable=owner_var, width=16).pack(side='left', padx=6)
        tk.Label(orow, text='只有署这个号的要求才会被采用',
                 fg='#888', font=('Microsoft YaHei UI', 8)).pack(side='left')

        hint = tk.Label(win, text='', anchor='w', fg='#666',
                        font=('Microsoft YaHei UI', 8), justify='left')
        hint.pack(fill='x', padx=12)

        text = scrolledtext.ScrolledText(win, wrap='word', height=16,
                                         font=('Microsoft YaHei UI', 10))
        text.pack(fill='both', expand=True, padx=10, pady=8)

        def cur_gid() -> str:
            return by_label.get(box.get(), '')

        def load_current(_event=None):
            gid = cur_gid()
            if not gid:
                return
            info = Requirements(base).info(gid)
            text.delete('1.0', 'end')
            text.insert('1.0', info['text'])
            # 配置里还没写署名人时，用文件里记的那个兜底——
            # 用户手写过要求，不该因为配置空着就把署名丢了
            if not owner_var.get().strip() and info['owner']:
                owner_var.set(info['owner'])
            if info['has']:
                hint.config(text=f'已有要求：{info["chars"]} 字 · '
                                 f'最后修改 {info["updated"]} · 文件 '
                                 f'群要求\\{gid}.md', fg='#2e7d32')
            else:
                hint.config(text=f'这个群还没有要求 · 保存后写到 '
                                 f'群要求\\{gid}.md', fg='#888')
            # 程序一轮只在一个群里说话（配置里 groups 的第一个）。
            # 给别的群写要求不会被用到，得说清楚，不然用户以为没生效。
            if default_gid and gid != default_gid:
                hint.config(text=hint.cget('text')
                            + f'\n注意：程序当前服务的是群 {default_gid}，'
                              f'这个群的要求暂时不会被用到', fg='#c62828')

        def do_save():
            gid = cur_gid()
            if not gid:
                messagebox.showwarning('先选群', '上面选一个群。', parent=win)
                return
            owner = owner_var.get().strip()
            reqs = Requirements(base, owner=owner)
            reqs.save(gid, text.get('1.0', 'end'), owner=owner)
            if owner != owner0:
                try:
                    update_config('behavior', 'owner_qq', owner, path=cfg_path)
                except Exception as exc:
                    self.append(f'[控制台] 署名人没写进配置：{exc}', 'err', self.current)
            body = text.get('1.0', 'end').strip()
            self.append(f'[控制台] 群 {gid} 的要求已保存（{len(body)} 字）', 'dim',
                        self.current)
            if self.running():
                self.append('[控制台] 不用重启，下一条消息就按新要求走', 'dim',
                            self.current)
            load_current()
            self._update_req_hint()

        def do_clear():
            gid = cur_gid()
            if not gid:
                return
            if not messagebox.askyesno('清空要求', f'删掉群 {gid} 的要求？',
                                       parent=win):
                return
            Requirements(base).clear(gid)
            text.delete('1.0', 'end')
            self.append(f'[控制台] 群 {gid} 的要求已删除', 'dim', self.current)
            load_current()
            self._update_req_hint()

        box.bind('<<ComboboxSelected>>', load_current)

        btns = tk.Frame(win)
        btns.pack(fill='x', padx=10, pady=(0, 10))
        tk.Button(btns, text='保存', width=10, command=do_save,
                  bg='#2e7d32', fg='white', relief='flat').pack(side='left')
        tk.Button(btns, text='清空', width=8, command=do_clear).pack(side='left', padx=8)
        tk.Button(btns, text='关闭', width=8, command=win.destroy).pack(side='right')

        load_current()
        text.focus_set()

    # ---------- 好友私聊 ----------
    def _update_friends_hint(self):
        if not hasattr(self, 'friends_hint'):
            return
        try:
            cfg = read_config(self.current_cfg())
            beh = cfg.get('behavior', {}) or {}
            scope = cfg.get('scope', {}) or {}
            friends = [f.strip() for f in (beh.get('friends') or '').split(',')
                       if f.strip()]
            auth = [f.strip() for f in (scope.get('scope_friends') or '').split(',')
                    if f.strip()]
            if not friends:
                self.friends_hint.config(text='私聊：未开启', fg='#888')
            elif set(friends) - set(auth):
                self.friends_hint.config(text=f'私聊：{len(friends)} 个，未授权',
                                         fg='#c62828')
            else:
                self.friends_hint.config(text=f'私聊：{len(friends)} 个已授权',
                                         fg='#2e7d32')
        except Exception:
            pass

    def open_friends(self):
        """选要接私聊的好友。

        好友列表从 Tulpa 拿（/api/mcp/live-friends），它背后是 OneBot 的
        get_friend_list。不自己连 OneBot：实例配置里的 token 可能是旧的，
        Tulpa 那份是它自己维护的，更不容易错。
        """
        cfg_path = self.current_cfg()
        cfg = read_config(cfg_path)
        scope = cfg.get('scope', {}) or {}
        tulpa_url = scope.get('tulpa_url', 'http://127.0.0.1:7861').rstrip('/')
        saved = [f.strip() for f in
                 ((cfg.get('behavior', {}) or {}).get('friends') or '').split(',')
                 if f.strip()]

        win = tk.Toplevel(self.root)
        win.title(f'好友私聊 — {self.current}')
        win.transient(self.root)
        win.geometry('560x520')
        win.minsize(460, 380)

        tk.Label(win, text='勾选就接这个好友的私聊。私聊是一对一，每条都会回。',
                 anchor='w', justify='left',
                 font=('Microsoft YaHei UI', 9)).pack(fill='x', padx=12, pady=(10, 6))

        wrap = tk.Frame(win)
        wrap.pack(fill='both', expand=True, padx=10)
        lst = tk.Listbox(wrap, selectmode='multiple', activestyle='none',
                         exportselection=False,
                         font=('Microsoft YaHei UI', 9))
        sb = ttk.Scrollbar(wrap, orient='vertical', command=lst.yview)
        lst.configure(yscrollcommand=sb.set)
        lst.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')

        hint = tk.Label(win, text='正在读好友列表…', fg='#888', anchor='w',
                        font=('Microsoft YaHei UI', 8), justify='left')
        hint.pack(fill='x', padx=12, pady=4)

        rows: list[tuple[str, str]] = []

        def render(items):
            lst.delete(0, 'end')
            rows.clear()
            want = (scope.get('account') or '').strip()
            accts = {str(it.get('conversation_id', '')).split(':')[0]
                     for it in items}
            wrong = sorted(a for a in accts if a and want and a != want)
            if wrong:
                hint.config(text=f'好友列表来自账号 {", ".join(wrong)}，'
                                 f'和本实例的 {want} 对不上。先检查 Tulpa 连的 OneBot。',
                            fg='#c62828')
                return
            for it in items:
                cid = str(it.get('conversation_id') or '')
                uid = cid.split(':')[-1]
                if not uid:
                    continue
                # 自己在好友列表里也有一份（还有「我的电脑」这类设备）。
                # 给自己开私聊会话没有意义，Tulpa 也会拒，所以不列出来。
                if want and uid == want:
                    continue
                name = str(it.get('name') or uid)
                rows.append((uid, name))
                lst.insert('end', f'{name}   {uid}')
                if uid in saved:
                    lst.selection_set('end')
            hint.config(text=f'{len(rows)} 个好友 · 勾选后点保存',
                        fg='#2e7d32' if rows else '#c62828')

        def load():
            def work():
                try:
                    code, data = self._tulpa_api(tulpa_url, 'GET',
                                                 '/api/mcp/live-friends')
                    if code != 200 or not isinstance(data, dict):
                        raise RuntimeError(f'HTTP {code}：{data}')
                    items = data.get('items') or []
                    self.root.after(0, lambda: render(items))
                except Exception as exc:
                    msg = f'{type(exc).__name__}: {exc}'
                    self.root.after(0, lambda: hint.config(
                        text=f'读取失败：{msg}（Tulpa 和 QQ 都要在线）',
                        fg='#c62828'))
            threading.Thread(target=work, daemon=True).start()

        def do_save():
            uids = [rows[i][0] for i in lst.curselection() if i < len(rows)]
            update_config('behavior', 'friends', ','.join(uids), cfg_path)
            self.append(f'[控制台] 私聊好友已保存：{",".join(uids) or "（无）"}',
                        'dim', self.current)
            win.destroy()
            self._update_friends_hint()
            self._regrant(quiet=True)
            if self.running():
                self.append('[控制台] 私聊范围变了，要重启程序才生效', 'err',
                            self.current)

        btns = tk.Frame(win)
        btns.pack(fill='x', padx=10, pady=(0, 10))
        tk.Button(btns, text='保存', width=10, command=do_save,
                  bg='#2e7d32', fg='white', relief='flat').pack(side='left')
        tk.Button(btns, text='重新读取', width=10,
                  command=load).pack(side='left', padx=8)
        tk.Button(btns, text='关闭', width=8,
                  command=win.destroy).pack(side='right')

        load()

    # ---------- 快捷回复 ----------
    def _update_quick_hint(self):
        if not hasattr(self, 'quick_hint'):
            return
        try:
            from qq_autochat.quick_reply import MODE_LABEL, QuickReply
            q = QuickReply(self.current_cfg().parent)
            q.ensure_defaults()
            cmds = [c for c in q.commands() if c['enabled']]
            parts = [f"/{c['keyword']}"
                     + (f"（语音·{MODE_LABEL.get(c['mode'], c['mode'])}）"
                        if c['type'] == 'voice' else '')
                     for c in cmds]
            self.quick_hint.config(
                text=('群里发 ' + ' · '.join(parts) + ' 直接回预置内容')
                if parts else '没有可用的快捷回复',
                fg='#2e7d32' if parts else '#888')
        except Exception:
            pass

    def open_quick_reply(self):
        """改快捷回复的触发关键词；语音命令还能选单次/切换。"""
        from qq_autochat.quick_reply import MODE_LABEL, QuickReply

        base = self.current_cfg().parent
        q = QuickReply(base)
        q.ensure_defaults()
        cmds = q.commands()

        win = tk.Toplevel(self.root)
        win.title(f'快捷回复 — {self.current}')
        win.transient(self.root)
        # 高度跟着命令条数走：一条时不留大片空白
        win.geometry(f'640x{max(300, 250 + 56 * len(cmds))}')
        win.minsize(560, 280)

        tk.Label(win, text='群里发 /关键词，直接把下面这段内容发出去，不经过模型。',
                 anchor='w', font=('Microsoft YaHei UI', 9)
                 ).pack(fill='x', padx=12, pady=(10, 2))
        tk.Label(win, text=f'内容固定：要改内容请编辑 {base}\\快捷回复\\*.txt'
                           f'（这里只改关键词和语音模式）',
                 anchor='w', fg='#888', font=('Microsoft YaHei UI', 8),
                 justify='left').pack(fill='x', padx=12, pady=(0, 8))

        body = tk.Frame(win)
        body.pack(fill='x', padx=12)
        entries: dict[str, tk.Entry] = {}
        modes: dict[str, tk.StringVar] = {}
        for cmd in cmds:
            row = tk.Frame(body)
            row.pack(fill='x', pady=5)
            tk.Label(row, text=cmd['label'], width=8, anchor='w',
                     font=('Microsoft YaHei UI', 9)).pack(side='left')
            tk.Label(row, text='/', font=('Consolas', 10)).pack(side='left')
            entry = tk.Entry(row, width=14, font=('Consolas', 10))
            entry.insert(0, cmd['keyword'])
            entry.pack(side='left')
            if cmd['type'] == 'voice':
                # 语音命令：单次 / 切换。切换只是开关，不念内容，
                # 所以「查看内容」要在切到「切换」时藏起来。
                var = tk.StringVar(value=MODE_LABEL.get(cmd['mode'], '单次'))
                view = tk.Button(row, text='查看内容', width=9,
                                 command=lambda c=cmd, w=win:
                                 self._preview_quick(c, w))
                hint = tk.Label(row, fg='#888',
                                font=('Microsoft YaHei UI', 8))

                def on_mode(_v=None, cid=cmd['id'], var=var, view=view,
                            hint=hint):
                    if var.get() == '切换':
                        view.pack_forget()
                        hint.config(text='只开/关，不念内容')
                        hint.pack(side='left', padx=8)
                    else:
                        hint.pack_forget()
                        view.pack(side='right')

                menu = tk.OptionMenu(row, var, '单次', '切换', command=on_mode)
                menu.pack(side='left', padx=6)
                modes[cmd['id']] = var
                view.pack(side='right')
                on_mode()
            else:
                tk.Label(row, text=f"{len(cmd['content'])} 字", fg='#888',
                         font=('Microsoft YaHei UI', 8)).pack(side='left', padx=8)
                tk.Button(row, text='查看内容', width=9,
                          command=lambda c=cmd, w=win:
                          self._preview_quick(c, w)).pack(side='right')
            entries[cmd['id']] = entry

        def do_save():
            for cid, entry in entries.items():
                try:
                    q.set_keyword(cid, entry.get())
                except ValueError as exc:
                    messagebox.showerror('改不了', str(exc), parent=win)
                    return
                except Exception as exc:
                    messagebox.showerror('保存失败', str(exc), parent=win)
                    return
            for cid, var in modes.items():
                try:
                    q.set_mode(cid, 'toggle' if var.get() == '切换' else 'once')
                except Exception as exc:
                    messagebox.showerror('保存失败', str(exc), parent=win)
                    return
            now = '、'.join(
                f"/{c['keyword']}" + (f"（语音·{MODE_LABEL.get(c['mode'], c['mode'])}）"
                                      if c['type'] == 'voice' else '')
                for c in q.commands())
            self.append(f'[控制台] 快捷回复：{now}', 'dim', self.current)
            if self.running():
                self.append('[控制台] 关键词改完立刻生效，不用重启', 'dim',
                            self.current)
            self._update_quick_hint()
            win.destroy()

        btns = tk.Frame(win)
        btns.pack(fill='x', padx=10, pady=(16, 10), side='bottom')
        tk.Button(btns, text='保存', width=10, command=do_save,
                  bg='#2e7d32', fg='white', relief='flat').pack(side='left')
        tk.Button(btns, text='关闭', width=8,
                  command=win.destroy).pack(side='right')

    def _preview_quick(self, cmd: dict, parent):
        pw = tk.Toplevel(parent)
        pw.title(f"{cmd['label']} 内容")
        pw.transient(parent)
        pw.geometry('560x420')
        box = scrolledtext.ScrolledText(pw, wrap='word',
                                        font=('Microsoft YaHei UI', 9))
        box.pack(fill='both', expand=True, padx=10, pady=10)
        box.insert('1.0', cmd['content'])
        box.configure(state='disabled')
        tk.Button(pw, text='关闭', width=8,
                  command=pw.destroy).pack(pady=(0, 8))

    # ---------- 发指令 ----------
    def open_instruction(self):
        """给 AI 下一条指令。

        跟 QQ 私聊是同一个队列（data\\指令\\inbox），只是不用掏手机。
        指令由正在跑的进程认领；没在跑就提示先启动。
        """
        from qq_autochat.instruction import InstructionQueue

        cfg_path = self.current_cfg()
        cfg = read_config(cfg_path)
        owner = ((cfg.get('behavior', {}) or {}).get('owner_qq') or '').strip()

        win = tk.Toplevel(self.root)
        win.title(f'发指令 — {self.current}')
        win.transient(self.root)
        win.geometry('620x460')
        win.minsize(520, 380)

        tk.Label(win, text='让她去做一件事。她执行完把结果回在这里。',
                 anchor='w', font=('Microsoft YaHei UI', 9)
                 ).pack(fill='x', padx=12, pady=(10, 2))
        tk.Label(win, text='例：给某某禁言 10 分钟 / 统计本周考勤 / 看看群里最近在聊什么',
                 anchor='w', fg='#888', font=('Microsoft YaHei UI', 8)
                 ).pack(fill='x', padx=12, pady=(0, 6))

        text = tk.Text(win, height=4, wrap='word',
                       font=('Microsoft YaHei UI', 10))
        text.pack(fill='x', padx=10)
        text.focus_set()

        row = tk.Frame(win)
        row.pack(fill='x', padx=10, pady=6)
        status_label = tk.Label(row, text='', anchor='w', fg='#666',
                                font=('Microsoft YaHei UI', 8))
        status_label.pack(side='left')

        result_box = scrolledtext.ScrolledText(
            win, height=8, wrap='word', state='disabled',
            font=('Microsoft YaHei UI', 9), bg='#f7f7f7')
        result_box.pack(fill='both', expand=True, padx=10, pady=(0, 8))

        def show(msg: str):
            result_box.configure(state='normal')
            result_box.delete('1.0', 'end')
            result_box.insert('1.0', msg)
            result_box.configure(state='disabled')

        def set_status(msg: str, ok: bool | None = None):
            color = '#666' if ok is None else ('#2e7d32' if ok else '#c62828')
            status_label.config(text=msg, fg=color)

        def send():
            body = text.get('1.0', 'end').strip()
            if not body:
                set_status('先写点什么', False)
                return
            if not self.running():
                set_status('程序没在跑，先点启动', False)
                return
            q = InstructionQueue(cfg_path.parent / 'data')
            try:
                jid = q.submit(body, source='console', owner=owner)
            except Exception as exc:
                set_status(f'提交失败：{exc}', False)
                return
            show('等待执行…')
            set_status('已提交，等她做完…')
            send_btn.config(state='disabled')

            def watch():
                r = q.result(jid, timeout=180)
                def done():
                    send_btn.config(state='normal')
                    if r is None:
                        set_status('等了 3 分钟没回，看看日志', False)
                        return
                    if not r.get('ok'):
                        set_status(f'失败：{r.get("error", "")}', False)
                        show(r.get('error', ''))
                        return
                    set_status('完成', True)
                    show(r.get('reply') or '（她没回内容）')
                self.root.after(0, done)

            threading.Thread(target=watch, daemon=True).start()

        btns = tk.Frame(win)
        btns.pack(fill='x', padx=10, pady=(0, 10))
        send_btn = tk.Button(btns, text='发送', width=10, command=send,
                             bg='#2e7d32', fg='white', relief='flat')
        send_btn.pack(side='left')
        tk.Button(btns, text='关闭', width=8,
                  command=win.destroy).pack(side='right')

        if not owner:
            set_status('没填「我的 QQ」：QQ 私聊发指令不会生效，控制台这条可以',
                       False)

        # Ctrl+Enter 直接发
        text.bind('<Control-Return>', lambda e: (send(), 'break')[1])

    # ---------- 启动 / 停止 ----------
    def _is_running(self, name: str) -> bool:
        p = self.procs.get(name)
        return p is not None and p.poll() is None

    def running(self) -> bool:
        """当前账号在不在跑。"""
        return self._is_running(self.current)

    def start(self):
        if self.running():
            return
        name = self.current
        cfg_path = self.current_cfg()
        if not cfg_path.exists():
            messagebox.showwarning('还没配置', '先点「修改配置」填好再启动。')
            return
        picked = [self.groups[i]['conversation_id'].split(':')[-1]
                  for i in self.group_list.curselection() if i < len(self.groups)]
        saved = read_config(cfg_path).get('behavior', {}).get('groups', '')
        if not picked and not saved:
            messagebox.showwarning('没选群', '先勾要接话的群，点「保存选择」。')
            return

        # 启动前必须有 MCP token。没有就先建——但建连接是异步的，
        # 建完会自动继续启动，所以这里分两步。
        _, mcp_url, token = self.ensure_scope()
        if not (mcp_url and token):
            if not picked:
                picked = [{'conversation_id': f"x:group:{g.strip()}", 'name': g.strip()}
                          for g in saved.split(',') if g.strip()]
            if not picked:
                messagebox.showwarning('还没连上 Tulpa',
                                       '先点「从 Tulpa 刷新」拉群列表并保存，'
                                       '会自动建授权连接。')
                return
            self.append('[控制台] 还没有授权连接，先建一个再启动…', 'dim')
            self._start_after_grant(picked, name)
            return

        if picked:
            self.save_groups()
        self._launch(name)

    def _start_after_grant(self, picked: list[dict], name: str = ''):
        """先建授权，建好再启动。name 是给哪个号建。"""
        name = name or self.current
        cfg_path = self.current_cfg()
        cfg = read_config(cfg_path)
        tulpa_url = cfg.get('scope', {}).get(
            'tulpa_url', 'http://127.0.0.1:7861').rstrip('/')
        self.btn_start.config(state='disabled')

        def work():
            try:
                # 好友私聊也一起授权，否则建出来的连接只覆盖群
                cfg2 = read_config(cfg_path)
                friends = (cfg2.get('behavior', {}) or {}).get('friends', '')
                account = picked[0]['conversation_id'].split(':')[0]
                items = list(picked) + [
                    {'conversation_id': f'{account}:direct:{f.strip()}'}
                    for f in friends.split(',') if f.strip()]
                conn = self._build_connection(tulpa_url, items)
                code, st = self._tulpa_api(tulpa_url, 'GET', '/api/mcp')
                url = st.get('url') if isinstance(st, dict) else ''
                groups = ','.join(g['conversation_id'].split(':')[-1] for g in picked)
                friends_s = ','.join(f.strip() for f in friends.split(',') if f.strip())
                self.root.after(0, lambda: self._grant_then_launch(
                    conn, url, groups, account, name, friends_s))
            except Exception as exc:
                msg = f'{type(exc).__name__}: {exc}'
                self.root.after(0, lambda: self._grant_failed(msg))
                self.root.after(0, lambda: self.btn_start.config(state='normal'))

        threading.Thread(target=work, daemon=True).start()

    def _grant_then_launch(self, conn: dict, mcp_url: str, groups: str,
                           account: str, name: str = '', friends: str = ''):
        name = name or self.current
        cfg_path = dict(self.instances).get(name, CONFIG)
        update_config('behavior', 'groups', groups, cfg_path)
        update_config('scope', 'account', account, cfg_path)
        update_config('scope', 'mcp_url', mcp_url, cfg_path)
        update_config('scope', 'mcp_token', conn['token'], cfg_path)
        update_config('scope', 'scope_groups', groups, cfg_path)
        update_config('scope', 'scope_friends', friends, cfg_path)
        update_config('scope', 'scope_caps', self._caps_key(), cfg_path)
        self.append('[控制台] 授权完成，开始启动', 'dim', name)
        self._render_accounts()
        self._launch(name)

    def _launch(self, name: str = ''):
        """给某个号起一个独立的 runner 进程。

        每个号一个进程，互不干扰。所以同时开两个号没问题，
        切到哪个号只是换界面，进程都在跑。
        """
        name = name or self.current
        cfg_path = dict(self.instances).get(name, CONFIG)
        env = dict(__import__('os').environ)
        env['PYTHONIOENCODING'] = 'utf-8'
        env['PYTHONUTF8'] = '1'
        # 非默认配置要显式传 --config，否则 runner 会去读根目录那份
        cmd = [sys.executable, '-u', str(RUNNER)]
        if cfg_path != CONFIG:
            cmd += ['--config', str(cfg_path)]
        try:
            proc = subprocess.Popen(
                cmd, cwd=str(HERE), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, env=env,
                text=True, encoding='utf-8', errors='replace',
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except OSError as exc:
            messagebox.showerror('启动失败', str(exc))
            return

        self.procs[name] = proc
        self.exit_code.pop(name, None)
        self.append(f'[控制台] 启动「{name}」', 'dim', name)

        reader = threading.Thread(target=self._pump, args=(name, proc), daemon=True)
        self.readers[name] = reader
        reader.start()

        self._render_accounts()
        self._sync_run_buttons()

    def _pump(self, name: str, proc: subprocess.Popen):
        """读某个号的输出，按内容上色。

        注意：输出**总是**进那个号的缓冲区，不管现在显示的是谁。
        这就是「切走了也不会丢日志」的原因。
        """
        if not proc.stdout:
            return
        for line in proc.stdout:
            text = line.rstrip()
            tag = ''
            if '已发' in text:
                tag = 'sent'
            elif '试运行' in text or '[只读]' in text:
                tag = 'dry'
            elif '出错' in text or '失败' in text or '错误' in text:
                tag = 'err'
            elif '工具：' in text:
                tag = 'tool'
            self.root.after(0, lambda t=text, g=tag, n=name: self.append(t, g, n))
        code = proc.wait()
        self.root.after(0, lambda: self._exited(name, code))

    def _exited(self, name: str, code: int):
        self.procs.pop(name, None)
        self.exit_code[name] = code
        self.append(f'[控制台] 进程退出，代码 {code}',
                    'dim' if code == 0 else 'err', name)
        self._render_accounts()
        self._sync_run_buttons()
        if code != 0 and self.auto_restart.get():
            self.append('[控制台] 3 秒后自动重启', 'dim', name)
            self.root.after(3000, lambda: self._restart(name))

    def _restart(self, name: str):
        """自动重启某个号。不切换当前显示。"""
        if not self._is_running(name):
            prev = self.current
            self._launch(name)
            self.current = prev
            self._render_accounts()
            self._sync_run_buttons()

    def stop(self):
        """停止：先释放会话，再杀进程。

        顺序不能反。先杀进程的话，Tulpa 那边的会话还是 active=1、等待
        还挂着（要等满 wait_seconds 才释放），下次启动就会撞
        「已有 Agent 在等待」，还得重置一轮。

        先调 stop 的话，等待立刻被唤醒、会话标成 inactive，进程再死，
        重启就是干净的。
        """
        if not self.running():
            return
        name = self.current
        self.append('[控制台] 正在释放会话…', 'dim', name)
        self.btn_stop.config(state='disabled')

        def work():
            released = self._release_sessions(name)
            if released:
                self.append_thread(f'[控制台] 已释放 {released} 个会话', 'dim', name)
            proc = self.procs.get(name)
            try:
                if proc:
                    proc.terminate()
            except Exception:
                pass
            self.root.after(0, lambda: self._after_stop(name))

        threading.Thread(target=work, daemon=True).start()

    def _after_stop(self, name: str):
        self.append(f'[控制台] 进程已停止（会话已释放）', 'dim', name)
        # 3 秒还没退就强杀（正常情况 terminate 是立刻的）
        self.root.after(3000, lambda: self._force_kill(name))

    def _release_sessions(self, name: str) -> int:
        """把这个号在 Tulpa 里的活跃会话停掉。返回停掉的个数。

        走桌面接口，不直接改库：它会顺带把等待者唤醒、把 READY 的计划
        标成 CANCELLED、清掉 inbox。
        """
        n = 0
        try:
            cfg = read_config(dict(self.instances).get(name, CONFIG))
            base = (cfg.get('scope', {}).get('tulpa_url')
                    or 'http://127.0.0.1:7861').rstrip('/')
            # 注意：_tulpa_api 返回的是 (状态码, 数据)，不是数据本身。
            # 当成 dict 用会得到 0 个会话，静默什么都不做。
            code, data = self._tulpa_api(base, 'GET', '/api/mcp/chats')
            rows = data.get('sessions') if isinstance(data, dict) else data
            for row in (rows or []):
                if not isinstance(row, dict) or not row.get('active'):
                    continue
                self._tulpa_api(base, 'POST',
                                f"/api/mcp/chats/{row['id']}/stop", {},
                                write=True)
                n += 1
        except Exception as exc:
            self.append_thread(
                f'[控制台] 释放会话失败（继续停进程）：{exc}', 'dim', name)
        return n

    def _stop_sessions(self, name: str):
        """兼容旧调用：只释放会话，不动进程。"""
        threading.Thread(target=self._release_sessions,
                         args=(name,), daemon=True).start()

    def _force_kill(self, name: str = ''):
        name = name or self.current
        proc = self.procs.get(name)
        if proc and proc.poll() is None:
            try:
                proc.kill()
                self.append('[控制台] 强制结束', 'err', name)
            except Exception:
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

    # ---- 开场动画 ----
    #
    # 关键点：**主界面要在动画底下建好，但不能先于动画显示**。
    # 做法是主界面的容器先不 pack，等动画收完再现身。
    #
    # 为什么不用「先藏 root 再建」：那样窗口会有一段时间是空的，
    # 用户看到的是白底或者没有窗口。
    #
    # [ui] splash = false 可以完全关掉。
    splash = None
    try:
        from qq_autochat import splash as splash_mod
        if splash_mod.enabled():
            root.withdraw()
            root.update_idletasks()
            root.deiconify()
            splash = splash_mod.Splash(root)
            root.update()
    except Exception:
        splash = None

    panel = Panel(root)

    # 主界面的顶层子控件先摘下来，等动画收完再挂回去。
    # 这样动画期间底下不会冒出半个界面（Panel 只花 ~240ms 就建好了，
    # 不摘的话动画会被盖住，看起来像没生效）。
    if splash is not None:
        saved = []
        for child in list(root.winfo_children()):
            if child is splash.canvas:
                continue
            try:
                info = child.pack_info()
            except Exception:
                info = None
            try:
                child.pack_forget()
            except Exception:
                try:
                    child.place_forget()
                except Exception:
                    pass
            saved.append((child, info))

        def restore():
            for child, info in saved:
                try:
                    if info:
                        # pack_info 带 'in' 之类的键，直接回传即可
                        child.pack(**{k: v for k, v in info.items()
                                      if k not in ('in',)})
                    else:
                        child.place(relwidth=1, relheight=1)
                except Exception:
                    pass
            try:
                root.update_idletasks()
            except Exception:
                pass

        splash.on_gone = restore
        splash.done()            # 界面已经建好了，通知动画「可以收了」

    root.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
