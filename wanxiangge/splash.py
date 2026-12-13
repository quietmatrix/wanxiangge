# -*- coding: utf-8 -*-
"""开场动画 —— 播放预渲染的帧序列。

**为什么改成预渲染**
------------------
原来是 Tk Canvas 每帧现画。问题：

    ① Canvas 没有 alpha、渐变、模糊，星门只能画成线条图
    ② 每帧要画几百个图元，30fps 下 CPU 明显偏高
    ③ 不同 DPI 下 Tk 的文字渲染不一致

现在：`splash_render.py` 用 PIL 离线画好 36 帧 PNG，这里只负责贴图。
播放时每帧只做一次缩放 + drawImage，CPU 基本不动。

**没有帧怎么办**
---------------
如果 `splash_frames/` 不存在（比如没跑过预渲染），会自动退回
「纯色底 + 标题」的极简画面，不会崩，也不会卡。

**动画永远等初始化**
------------------
`done()` 一被调用就准备收，但至少显示 MIN_SHOW_MS 让用户看清。
"""

from __future__ import annotations

import json
import time
import tkinter as tk
from pathlib import Path

try:
    from PIL import Image, ImageTk
except ImportError:                                    # pragma: no cover
    Image = None
    ImageTk = None

MIN_SHOW_MS = 2200      # 最短显示时间：看得到标题就够，不必等满 3.6 秒
MAX_SHOW_MS = 3800      # 最长：超过就收，别让用户干等

BG = '#060b16'
TITLE = '#dfeaf2'
SUB = '#6f8fa6'

# 预先解码多少帧到内存。
# 1080P 每帧 RGB 约 6MB，全解 90 帧要 540MB——绝不能全解。
# 前 20 帧覆盖「背景浮现 + 地球推近」，是最需要流畅的部分。
# 后面的帧按需读（每帧解码约 30ms，在 40ms 的帧间隔内来得及）。
PRELOAD = 20


def frames_dir() -> Path:
    return Path(__file__).resolve().parent / 'splash_frames'


def load_frames():
    """读帧序列。返回 (路径列表, 每帧毫秒) 或 (None, 0)。"""
    if Image is None or ImageTk is None:
        return None, 0
    d = frames_dir()
    index = d / 'index.json'
    if not index.exists():
        return None, 0
    try:
        meta = json.loads(index.read_text('utf-8'))
        n = int(meta.get('frames') or 0)
        ms = int(meta.get('frame_ms') or 55)
        if n <= 0:
            return None, 0
        paths = [d / f'f{i:03d}.png' for i in range(n)]
        if not all(p.exists() for p in paths):
            return None, 0
        return paths, ms
    except Exception:
        return None, 0


class Splash:
    """盖在主界面上的开场画面。

    用法：
        sp = Splash(root)
        ...构造主界面...
        sp.done()

    done() 之后按最短显示时间决定何时真收，收回时调 on_gone。
    """

    def __init__(self, root: tk.Tk, on_gone=None):
        self.root = root
        self.on_gone = on_gone
        self.start = time.time()
        self._closed = False
        self._job = None
        self._wants_close = False

        self.canvas = tk.Canvas(root, bg=BG, highlightthickness=0, bd=0)
        self.canvas.place(x=0, y=0, relwidth=1, relheight=1)
        # Canvas 的 lift/tkraise 被重载成「提升画布内元素」，提控件走底层
        try:
            self.canvas.tk.call('raise', self.canvas._w)
        except tk.TclError:
            pass

        self.paths, self.frame_ms = load_frames()
        self._frames = []          # 缓存的 PhotoImage
        self._src = []             # 预解码的 PIL 图
        self._idx = 0
        self._shown_idx = -1       # 已按时间算好、已显示到第几帧
        self._img_id = None
        self._last_frame_at = 0.0
        self._scaled_for = None    # 当前缩放目标 (w, h)
        self._cached_size = None   # 缓存的窗口尺寸（热路径不重复问 Tk）

        if self.paths:
            self._preload()
        self._draw_first()

        self._tick()
        root.bind('<Configure>', self._on_resize, add='+')

    def _preload(self):
        """启动时同步解码前 PRELOAD 帧，其余交给后台。

        实测瓶颈：1080P 解码 25ms + 缩放 35ms = 60ms/帧，
        而帧间隔只有 40ms —— 按需处理只能跑 12fps。

        所以改成：**后台线程提前把每帧解码+缩放到窗口尺寸**，
        主线程只做「PIL → PhotoImage」这一步（约 2ms）。

        前台同步只做前 PRELOAD 帧，保证开场那一刻不卡。
        """
        for p in self.paths[:PRELOAD]:
            try:
                self._src.append(Image.open(p).convert('RGB'))
            except Exception:
                self._src.append(None)
        self._prepared = {}        # idx -> 已缩放到窗口尺寸的 PIL 图
        self._prep_size = None
        self._bg_thread = None
        self._start_bg_prepare()

    def _measure_window(self):
        """量当前画布尺寸（播放目标尺寸）。"""
        try:
            w = self.canvas.winfo_width()
            h = self.canvas.winfo_height()
        except tk.TclError:
            w = h = 0
        if w <= 10 or h <= 10:
            w = self.root.winfo_width() or 1040
            h = self.root.winfo_height() or 740
        return w, h

    def _start_bg_prepare(self):
        """启后台线程，把剩余帧缩放好。尺寸变了会重启。"""
        w, h = self._measure_window()
        if self._prep_size == (w, h):
            return
        self._prep_size = (w, h)
        self._prepared = {}
        try:
            import threading
            self._bg_thread = threading.Thread(
                target=self._bg_prepare, args=(w, h), daemon=True)
            self._bg_thread.start()
        except Exception:
            self._bg_thread = None

    def _bg_prepare(self, w, h):
        """后台：逐帧解码 → **缩放到窗口尺寸** → 存进 _prepared。

        为什么不在主线程做：50fps 下每帧只有 20ms 预算，
        而「解码 + 缩放」要 20-25ms，主线程做不完。

        **绝不能在这里建 PhotoImage**：Tk 对象只能主线程碰。
        所以这里只产出 PIL 图，转换留给主线程（那时只要 8ms）。
        """
        size = (w, h)
        for i, path in enumerate(self.paths):
            if self._prep_size != size:
                return                     # 尺寸变了，这轮作废
            if i in self._prepared:
                continue
            try:
                src = Image.open(path).convert('RGB')
                sw, sh = src.size
                if (sw, sh) == (w, h):
                    # 窗口和渲染尺寸一致：不用缩放，直接存
                    self._prepared[i] = src
                    continue
                scale = max(w / sw, h / sh)
                nw = max(1, int(sw * scale + 0.5))
                nh = max(1, int(sh * scale + 0.5))
                img = src.resize((nw, nh), Image.BILINEAR)
                left = (nw - w) // 2
                top = (nh - h) // 2
                img = img.crop((left, top, left + w, top + h))
                self._prepared[i] = img
            except Exception:
                continue

    def _frame_image(self, i: int, w: int, h: int):
        """取第 i 帧的 PhotoImage。

        50fps 下每帧预算 20ms，而 PIL→PhotoImage 转换要 8-13ms。
        所以：
          ① 后台线程负责「解码 + 缩放」（约 20ms，主线程做不起）
          ② 主线程只做转换（8ms，留出余量）
          ③ 这一帧还没备好时**复用上一张**，宁可重复一帧也不卡时间轴
        """
        key = (w, h)
        if self._scaled_for != key:
            self._frames = []
            self._scaled_for = key
            self._start_bg_prepare()

        while len(self._frames) <= i:
            self._frames.append(None)
        if self._frames[i] is not None:
            return self._frames[i]

        img = self._prepared.get(i)
        if img is not None:
            try:
                self._frames[i] = ImageTk.PhotoImage(img)
                # 顺手准备下一帧，50fps 下能省一次往返
                self._prefetch(i + 1, w, h)
                return self._frames[i]
            except Exception:
                pass

        # 没准备好：复用最近一张已转好的
        for j in range(i - 1, -1, -1):
            if j < len(self._frames) and self._frames[j] is not None:
                return self._frames[j]

        # 第 0 帧兜底：同步转一次
        src = None
        if i < len(self._src):
            src = self._src[i]
        if src is None and i < len(self.paths):
            try:
                src = Image.open(self.paths[i]).convert('RGB')
            except Exception:
                src = None
        if src is None:
            return None
        try:
            sw, sh = src.size
            scale = max(w / sw, h / sh)
            nw = max(1, int(sw * scale + 0.5))
            nh = max(1, int(sh * scale + 0.5))
            img = src.resize((nw, nh), Image.BILINEAR)
            left = (nw - w) // 2
            top = (nh - h) // 2
            img = img.crop((left, top, left + w, top + h))
            self._frames[i] = ImageTk.PhotoImage(img)
            return self._frames[i]
        except Exception:
            return None

    def _prefetch(self, i: int, w: int, h: int):
        """提前把第 i 帧转成 PhotoImage，摊平 50fps 下的转换开销。

        只在主线程调用（PhotoImage 是 Tk 对象）。
        转失败或还没准备好就跳过，不影响当前帧。
        """
        if i < 0 or i >= len(self.paths):
            return
        while len(self._frames) <= i:
            self._frames.append(None)
        if self._frames[i] is not None:
            return
        img = self._prepared.get(i)
        if img is None:
            return
        try:
            self._frames[i] = ImageTk.PhotoImage(img)
        except Exception:
            pass

    def _measure(self):
        """取当前画布尺寸。"""
        return self._measure_window()

    def _draw_first(self):
        """先画一帧，避免窗口出现时一片黑。"""
        if not self.paths:
            self._draw_fallback()
            return
        w, h = self._measure()
        photo = self._frame_image(0, w, h)
        if photo is None:
            self._draw_fallback()
            return
        self._img_id = self.canvas.create_image(0, 0, anchor='nw', image=photo)

    def _draw_fallback(self):
        """没有帧序列时的极简画面：纯色底 + 标题。"""
        self.canvas.delete('all')
        w, h = self._measure()
        self.canvas.create_rectangle(0, 0, w, h, fill=BG, outline='')
        size = max(22, min(44, int(w / 18)))
        self.canvas.create_text(w / 2, h / 2 - 10, text='QQ · AUTOCHAT',
                                fill=TITLE,
                                font=('Microsoft YaHei UI', size, 'bold'))
        self.canvas.create_text(w / 2, h / 2 + 30, text='知镜 · 鉴镜',
                                fill=SUB, font=('Microsoft YaHei UI', 11))

    # ---------- 播放 ----------
    def _on_resize(self, event):
        if self._closed or event.widget is not self.root:
            return
        # 尺寸变了：缓存作废，重新量
        self._cached_size = (max(100, event.width), max(100, event.height))
        if self.paths and self._img_id is not None:
            self._show_frame(min(self._idx, len(self.paths) - 1))

    def _tick(self):
        """播放循环。

        **时间量化问题**：原来用 `after(16)` 轮询，每 16ms 查一次有没有
        到 40ms。实际触发时刻会落在 40~56ms 之间，平均多出 8ms，
        于是 25fps 变成 20fps。

        改成按时**排程**：算出下一帧应该在「开始后第几毫秒」出现，
        直接调度到那个时刻。误差只剩 Tk 本身的精度（约 1-2ms）。
        """
        if self._closed:
            return
        now = time.time()
        elapsed_ms = (now - self.start) * 1000

        # 由经过时间反推该显示第几帧（而不是一帧一帧加）。
        # 这样即使某帧慢了，时间轴也不会越拖越后。
        want = int(elapsed_ms / self.frame_ms) if self.paths else 0
        if self.paths and want != self._shown_idx:
            self._shown_idx = want
            idx = min(want, len(self.paths) - 1)
            self._show_frame(idx)
            # 提前转好后面几帧：50fps 下每帧只有 20ms，
            # 到用的时候才转就来不及了（转换一次 8-13ms）
            if self._cached_size:
                for k in range(idx + 1, min(idx + 4, len(self.paths))):
                    self._prefetch(k, *self._cached_size)

        # 何时收
        if self._wants_close and elapsed_ms >= MIN_SHOW_MS:
            self._finish()
            return
        if elapsed_ms >= MAX_SHOW_MS:
            self._finish()
            return

        # 精确排到下一帧的时刻
        if self.paths:
            next_due_ms = (want + 1) * self.frame_ms
            delay_ms = next_due_ms - elapsed_ms
            delay_ms = max(0.5, min(24.0, delay_ms))
        else:
            delay_ms = 16.0
        self._job = self.root.after(int(delay_ms), self._tick)

    def _show_frame(self, i: int):
        """显示第 i 帧。

        **热路径**：每秒调用 25 次，每一点开销都会累积。
        所以这里缓存窗口尺寸，不每帧去问 Tk
        （winfo_width 是跨进程调用，一次约 1ms，25 次就是 25ms/秒）。
        """
        if self._cached_size is None:
            self._cached_size = self._measure()
        w, h = self._cached_size
        photo = self._frame_image(i, w, h)
        if photo is None:
            return
        try:
            if self._img_id is None:
                self._img_id = self.canvas.create_image(
                    0, 0, anchor='nw', image=photo)
            else:
                self.canvas.itemconfig(self._img_id, image=photo)
        except tk.TclError:
            pass

    # ---------- 收起 ----------
    def done(self):
        """初始化完成时调用。"""
        if self._closed:
            return
        self._wants_close = True
        if (time.time() - self.start) * 1000 >= MIN_SHOW_MS:
            self._finish()

    def _finish(self):
        if self._closed:
            return
        self._closed = True
        if self._job:
            try:
                self.root.after_cancel(self._job)
            except Exception:
                pass
        try:
            self.root.unbind('<Configure>')
        except Exception:
            pass
        # 先恢复主界面，再销毁画布——反过来中间会闪一帧空白
        if self.on_gone:
            try:
                self.on_gone()
            except Exception:
                pass
        try:
            self.canvas.destroy()
        except tk.TclError:
            pass
        self._frames = []
        self._src = []


def enabled(cfg_path=None) -> bool:
    """[ui] splash = false 时完全跳过。默认开。"""
    try:
        import configparser
        p = Path(cfg_path) if cfg_path else (
            Path(__file__).resolve().parent.parent / 'config.ini')
        if not p.exists():
            return True
        cp = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
        cp.read(p, encoding='utf-8')
        raw = (cp.get('ui', 'splash', fallback='true') or '').strip().lower()
        return raw not in ('false', '0', 'no', 'off')
    except Exception:
        return True
