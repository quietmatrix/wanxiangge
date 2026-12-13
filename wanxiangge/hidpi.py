# -*- coding: utf-8 -*-
"""高 DPI 支持。

问题
----
Windows 在 125%/150%/200% 缩放时，如果程序**没有声明**自己是
「DPI 感知」的，系统会这么做：

    ① 按 96 DPI（100%）把窗口画好
    ② 把画好的位图整体拉伸到实际缩放比例

150% 下就是缩小画再放大 1.5 倍，所以看起来糊。Python/Tk 默认
不声明，所以所有 Tk 程序在这个环境下都是糊的。

实测这台机器：系统 DPI 144（150%），而 Tk 报告的屏幕宽度是 2560，
实际逻辑宽度只有 1707——说明程序以为自己跑在 100% 的宽屏上，
正是上面那种「拉伸」状态。

修法
----
建 Tk 窗口**之前**调用 SetProcessDpiAwareness，声明自己会处理缩放。
之后 Windows 不再拉伸，窗口按物理像素绘制，就清晰了。

注意顺序
--------
必须在 `tk.Tk()` 之前调用。Tk 一旦建了窗口，进程的 DPI 感知
就已经确定，改不了了。

备选
----
SetProcessDpiAwareness(1) 是旧 API（Vista 起），
SetProcessDpiAwarenessContext 是 Win10 1703+ 的新 API。
有些环境下新 API 会失败（比如已经被别的组件设置过），
所以按「新 → 旧」顺序试，都失败就算了——退回系统拉伸，
至少程序还能跑。
"""
from __future__ import annotations

import sys


def enable(verbose: bool = False) -> str:
    """声明高 DPI 感知。返回实际生效的方式（用于日志）。"""
    if not sys.platform.startswith('win'):
        return 'not-windows'
    try:
        import ctypes
    except Exception:
        return 'no-ctypes'

    # ① 新 API：Per-Monitor V2（Win10 1703+）
    #    句柄 -4 = PER_MONITOR_AWARE_V2
    try:
        ok = ctypes.windll.user32.SetProcessDpiAwarenessContext(
            ctypes.c_void_p(-4))
        if ok:
            if verbose:
                print('[dpi] Per-Monitor V2')
            return 'per-monitor-v2'
    except Exception:
        pass

    # ② 旧 API：系统级 DPI 感知（Win8.1+，shcore.dll）
    try:
        # 2 = PROCESS_PER_MONITOR_DPI_AWARE, 1 = SYSTEM_DPI_AWARE
        res = ctypes.windll.shcore.SetProcessDpiAwareness(2)
        if res == 0:
            if verbose:
                print('[dpi] per-monitor')
            return 'per-monitor'
    except Exception:
        pass

    # ③ 最老的方式：user32.SetProcessDPIAware（Vista+）
    try:
        if ctypes.windll.user32.SetProcessDPIAware():
            if verbose:
                print('[dpi] system-aware')
            return 'system-aware'
    except Exception:
        pass

    if verbose:
        print('[dpi] 未能启用，界面会被系统拉伸（会糊）')
    return 'none'


def scale_factor() -> float:
    """当前系统缩放倍数（1.0 = 100%，1.5 = 150%）。"""
    if not sys.platform.startswith('win'):
        return 1.0
    try:
        import ctypes
        u = ctypes.windll.user32
        hdc = u.GetDC(0)
        dpi = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)   # LOGPIXELSX
        u.ReleaseDC(0, hdc)
        return max(1.0, dpi / 96.0)
    except Exception:
        return 1.0


def prepare_tk(root) -> float:
    """给 Tk 设置合适的文字缩放。

    DPI 感知开启后，Tk 默认的 scaling 是基于 96 DPI 的，
    在高 DPI 屏上字会偏小。这里按实际缩放倍数调一下，
    让字号跟系统其他程序一致。

    返回应用的缩放倍数。
    """
    f = scale_factor()
    try:
        # tk scaling 的单位是「每磅多少像素」。96 DPI 下是 1.3333。
        root.tk.call('tk', 'scaling', f * 1.3333)
    except Exception:
        pass
    return f
