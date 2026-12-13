# -*- coding: utf-8 -*-
"""Tulpa 进程管理 —— 打包版里由本程序负责起停。

为什么要这个
------------
打包版的目录结构是：

    wanxiangge/
    ├── panel.pyw
    ├── setup_gui.pyw
    └── tulpa/               ← 一起打进来的
        ├── runtime/python.exe
        └── app_mcp.py

用户双击 panel.pyw 就该能用，不该再教他们「先开 Tulpa 再开控制台」。
所以这里做两件事：
    1. 检查 7861 有没有响应
    2. 没有就自己拉起来，等它就绪

注意：只拉自己目录下那份 tulpa/，不去碰别处的 Tulpa。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_PORT = 7861
DEFAULT_HOST = '127.0.0.1'


def tulpa_dir(explicit: Path | str | None = None) -> Path | None:
    """找到 Tulpa 目录。找不到返回 None（用户可能自己装了一份）。

    查找顺序：
        ① 显式传入的路径（实例配置里的 tulpa_dir，或调用方指定）
        ② 环境变量 TULPA_DIR
        ③ 程序目录下的 tulpa\\
        ④ 上一级目录的 tulpa\\

    为什么要支持指定目录
    ------------------
    一个代码目录要跑两个 QQ 号，每个号背后是一个独立的 Tulpa 实例
    （数据、端口、人格都不一样）。包里的 tulpa\\ 只能有一份，
    第二个号必须能用别处的 Tulpa。跟 SNOWLUMA_DIR 一个思路。
    """
    if explicit:
        p = Path(explicit).expanduser()
        if not p.is_absolute():
            p = Path(__file__).resolve().parent.parent / p
        p = p.resolve()
        if (p / 'app_mcp.py').exists() and (p / 'chatlocal').is_dir():
            return p
        return None

    env = os.environ.get('TULPA_DIR', '').strip()
    if env:
        p = Path(env).expanduser().resolve()
        if (p / 'app_mcp.py').exists() and (p / 'chatlocal').is_dir():
            return p
        return None

    here = Path(__file__).resolve().parent
    for base in (here, here.parent):
        cand = base / 'tulpa'
        if (cand / 'app_mcp.py').exists() and (cand / 'chatlocal').is_dir():
            return cand
    return None


def python_exe(tdir: Path) -> Path:
    """Tulpa 自带的 python。找不到就用当前解释器。"""
    for name in ('python.exe', 'python'):
        p = tdir / 'runtime' / name
        if p.exists():
            return p
    return Path(sys.executable)


def alive(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
          timeout: float = 2.0) -> bool:
    """Tulpa 的界面接口有没有响应。"""
    url = f'http://{host}:{port}/api/desktop/status'
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        return bool(data.get('version'))
    except Exception:
        return False


def wait_ready(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
               seconds: float = 40.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if alive(host, port):
            return True
        time.sleep(1.0)
    return False


def start(tdir: Path | str | None = None, port: int = DEFAULT_PORT,
          log=print) -> subprocess.Popen | None:
    """启动 Tulpa。已经在跑就直接返回 None。

    tdir 可以显式指定（比如第二个号用别处的 Tulpa），
    不给就按 tulpa_dir() 的顺序找。
    """
    if alive(port=port):
        log('Tulpa 已经在跑')
        return None
    found = tulpa_dir(tdir)
    if found is None:
        if tdir:
            log(f'指定的 Tulpa 目录不可用：{tdir}')
        else:
            log('没找到 tulpa 目录，跳过启动')
        return None
    tdir = found

    exe = python_exe(tdir)
    log_file = tdir / 'tulpa.log'
    args = [str(exe), '-m', 'uvicorn', 'app_mcp:create_app',
            '--factory', '--host', DEFAULT_HOST, '--port', str(port)]

    env = dict(os.environ)
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'

    log(f'启动 Tulpa：{tdir.name}（端口 {port}）')
    try:
        out = open(log_file, 'ab')
        proc = subprocess.Popen(
            args, cwd=str(tdir), stdout=out, stderr=subprocess.STDOUT,
            env=env, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except OSError as exc:
        log(f'启动失败：{exc}')
        return None

    log('等它就绪…')
    if wait_ready(port=port):
        log('Tulpa 就绪')
        return proc

    log(f'Tulpa 没起来，看日志：{log_file}')
    return proc


def ensure(port: int = DEFAULT_PORT, tdir: Path | str | None = None,
           log=print) -> bool:
    """确保 Tulpa 能用。返回 True 表示可以继续。"""
    if alive(port=port):
        return True
    start(tdir=tdir, port=port, log=log)
    return alive(port=port)


def pid_on_port(port: int = DEFAULT_PORT) -> list[int]:
    """找监听这个端口的进程 PID。

    Tulpa 是 `python -m uvicorn` 起的，没有可记的句柄（面板重启后就丢了），
    所以按端口反查。Windows 上用 netstat，不额外依赖 psutil。
    """
    pids: set[int] = set()
    try:
        out = subprocess.run(
            ['netstat', '-ano', '-p', 'TCP'],
            capture_output=True, text=True, timeout=20,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except Exception:
        return []
    for line in (out.stdout or '').splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[3].upper() != 'LISTENING':
            continue
        if parts[1].rsplit(':', 1)[-1] != str(port):
            continue
        try:
            pids.add(int(parts[4]))
        except ValueError:
            pass
    return sorted(pids)


def stop(port: int = DEFAULT_PORT, log=print) -> bool:
    """停掉监听这个端口的 Tulpa。返回是否停了。"""
    pids = pid_on_port(port=port)
    if not pids:
        return True
    log(f'停 Tulpa（端口 {port}，PID {"、".join(map(str, pids))}）…')
    for pid in pids:
        try:
            subprocess.run(['taskkill', '/PID', str(pid), '/F'],
                           capture_output=True, timeout=15,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except Exception as exc:
            log(f'  停 {pid} 失败：{exc}')
    deadline = time.time() + 20
    while time.time() < deadline:
        if not alive(port=port):
            return True
        time.sleep(0.5)
    return not alive(port=port)


def restart(port: int = DEFAULT_PORT, tdir: Path | str | None = None,
            log=print) -> bool:
    """重启 Tulpa。改过 .env 之后要用它——配置文件只在那时读一遍。"""
    stop(port=port, log=log)
    return ensure(port=port, tdir=tdir, log=log)
