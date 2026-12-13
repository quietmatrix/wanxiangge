# -*- coding: utf-8 -*-
"""在桌面创建控制台快捷方式。

为什么单独一个脚本
------------------
用户装到哪台机器、哪个目录都可能不一样，快捷方式的路径必须「现场算」。
所以不预生成 .lnk（那是绝对路径），而是运行这个脚本时按当前目录创建。

用法：
    双击 创建桌面快捷方式.bat
    或 python make_shortcut.py [--old]
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ICON = HERE / '控制台.ico'
PYW = None
for cand in (Path(sys.executable).with_name('pythonw.exe'),
             Path(r'C:\Users\OS\AppData\Local\Programs\Python\Python312\pythonw.exe')):
    if cand.exists():
        PYW = cand
        break
if PYW is None:
    PYW = Path(sys.executable)


def desktop() -> Path:
    import ctypes
    from ctypes import wintypes
    buf = ctypes.create_unicode_buffer(260)
    # CSIDL_DESKTOPDIRECTORY = 0x10
    ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf)
    return Path(buf.value)


def create_shortcut(name: str, target: Path, args: str, workdir: Path,
                    icon: Path | None, desc: str) -> Path:
    try:
        from win32com.client import Dispatch  # type: ignore
    except ImportError:
        Dispatch = None
    if Dispatch is not None:
        sh = Dispatch('WScript.Shell')
        lnk = sh.CreateShortcut(str(name))
        lnk.TargetPath = str(target)
        lnk.Arguments = args
        lnk.WorkingDirectory = str(workdir)
        lnk.Description = desc
        if icon and icon.exists():
            lnk.IconLocation = str(icon)
        lnk.Save()
        return Path(name)

    # 没装 pywin32 就用系统自带的 WScript.Shell（PowerShell）建
    import subprocess
    ps = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%s');"
        "$s.TargetPath='%s';$s.Arguments='%s';$s.WorkingDirectory='%s';"
        "$s.Description='%s';%s$s.Save()"
    ) % (name, target, args, workdir, desc,
         f"$s.IconLocation='{icon}';" if icon and icon.exists() else '')
    subprocess.run(['powershell', '-NoProfile', '-Command', ps],
                   check=True, capture_output=True)
    return Path(name)


def main() -> int:
    desk = desktop()
    print('桌面目录：', desk)
    made = []
    # 新版万象阁控制台（主入口）
    made.append(create_shortcut(
        str(desk / '万象阁控制台.lnk'), PYW,
        f'"{HERE / "console_web.py"}"', HERE, ICON,
        '万象阁控制台 「alphaV0.2.0」'))
    if '--old' in sys.argv:
        made.append(create_shortcut(
            str(desk / '万象阁控制台（旧版）.lnk'), PYW,
            f'"{HERE / "panel.pyw"}"', HERE, ICON,
            '万象阁控制台 「alphaV0.2.0」（Tk 旧版）'))
    for p in made:
        print('已创建：', p.name)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
