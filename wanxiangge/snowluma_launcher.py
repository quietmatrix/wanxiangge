# -*- coding: utf-8 -*-
"""SnowLuma 进程管理和配置读取。

为什么控制台要管这个
--------------------
包里带了 SnowLuma（在 snowluma/ 目录），用户不该再去双击一个独立的 bat。
理想流程是：

    控制台 → 启动 SnowLuma → 打开浏览器到登录页 → 用户扫码
           → 控制台轮询 config 目录，读到 onebot_*.json → 自动填配置

只有「扫码」这一步必须人来做（WebUI 没有暴露二维码登录的 API），
其余都能自动。

能自动的
--------
    ✓ 启动 / 停止进程
    ✓ 设 WebUI 端口和密码（环境变量）
    ✓ 打开浏览器
    ✓ 读登录后的 onebot_{QQ号}.json，拿到端口和 token

不能自动的
----------
    ✗ 扫码登录 QQ
    ✗ 建 onebot_*.json（登录后才生成）
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 5099
# 第一次启动时用的密码。至少 8 位，SnowLuma 才认。
# 用户登录后界面会要求改成更强的，那时候就不看这个了。
BOOTSTRAP_PASSWORD = 'AutoChat#2026'


def snowluma_dir() -> Path | None:
    """找到 SnowLuma 目录。

    查找顺序：
        ① 环境变量 SNOWLUMA_DIR 指定的位置
        ② 程序目录下的 snowluma\\
        ③ 上一级目录的 snowluma\\

    为什么要支持环境变量
    ------------------
    包里的 snowluma\\ 是给最终用户用的。但开发/调试时可能有这些情况：
      - 想用工作区外那一份（比如放 SSD 上、或已被别的程序占着）
      - 程序目录被某些安全软件/沙箱打了低完整性标签，
        node 起不来时会看不到 QQ 进程（实测：Low 完整性枚举不到
        Medium 的 QQ）。这种时候把 SnowLuma 放到普通目录再用
        SNOWLUMA_DIR 指过去就能绕开。
    """
    override = os.environ.get('SNOWLUMA_DIR', '').strip()
    if override:
        p = Path(override).expanduser().resolve()
        if (p / 'index.mjs').exists() and (p / 'node.exe').exists():
            return p
        return None

    here = Path(__file__).resolve().parent
    for base in (here, here.parent):
        cand = base / 'snowluma'
        if (cand / 'index.mjs').exists() and (cand / 'node.exe').exists():
            return cand
    return None


def config_dir(tdir: Path | None = None) -> Path | None:
    tdir = tdir or snowluma_dir()
    return (tdir / 'config') if tdir else None


def webui_alive(port: int = DEFAULT_PORT, timeout: float = 2.0) -> bool:
    """WebUI 有没有响应。"""
    try:
        url = f'http://{DEFAULT_HOST}:{port}/api/ui/public'
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            resp.read(64)
        return True
    except Exception:
        return False


def running_port(tdir: Path | None = None) -> int:
    """从 runtime.json 里读实际用的 WebUI 端口。

    SnowLuma 遇到端口被占用会自己换一个，并把实际用的写到 runtime.json。
    所以别假定它一定是 5099。
    """
    cdir = config_dir(tdir)
    if not cdir:
        return DEFAULT_PORT
    try:
        data = json.loads((cdir / 'runtime.json').read_text('utf-8'))
        port = int(data.get('webuiPort') or DEFAULT_PORT)
        return port
    except (OSError, ValueError, json.JSONDecodeError):
        return DEFAULT_PORT


def write_runtime(tdir: Path, port: int = DEFAULT_PORT) -> None:
    """预先写 runtime.json，把 WebUI 端口定下来。

    不写的话它默认也是 5099，但写一份更明确，也顺便把日志上限压小
    （默认 1024 MB 太大了）。
    """
    cdir = tdir / 'config'
    try:
        cdir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    path = cdir / 'runtime.json'
    if path.exists():
        return          # 已经有了就别覆盖，尊重用户改过的值
    data = {
        'webuiPort': port,
        'hookAutoLoad': False,
        'webuiHost': DEFAULT_HOST,
        'webuiTls': {'enabled': False},
        'trustProxy': '',
        'logMaxTotalMb': 256,
        'logRetainDays': 7,
        'logPerUin': False,
    }
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), 'utf-8')
    except OSError:
        pass


def reset_webui_password(tdir: Path | None = None,
                        password: str = BOOTSTRAP_PASSWORD) -> Path | None:
    """把 WebUI 密码写成已知的一个。

    背景：SnowLuma 首次启动会给一个随机密码，并标记必须改密码；
    一直不改的话，**每次重启都会再随机生成一个**，只打在启动控制台里，
    错过就再也找不回来（webui.json 只存 scrypt 哈希，单向）。

    这里直接按它的格式写文件，等价于「用启动密码播种」，
    重启后密码固定，接管才能一直用。
    """
    tdir = tdir or snowluma_dir()
    if tdir is None:
        return None
    path = tdir / 'config' / 'webui.json'
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode('utf-8'), salt=salt,
                            n=16384, r=8, p=1, dklen=64,
                            maxmem=64 * 1024 * 1024).hex()
    now = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime())
    data = {
        'passwordHash': digest,
        'passwordSalt': salt.hex(),
        'mustChangePassword': False,
        'generatedAt': now,
        'updatedAt': now,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.parent / f'{path.name}.bak-{time.strftime("%Y%m%d-%H%M%S")}'
        backup.write_bytes(path.read_bytes())
    path.write_text(json.dumps(data, indent=2), 'utf-8')
    return path


def ensure_webui_credentials(tdir: Path | None = None) -> bool:
    """旧密码没改过（mustChangePassword=true）就重置成已知密码。

    返回是否做了重置。
    """
    tdir = tdir or snowluma_dir()
    if tdir is None:
        return False
    path = tdir / 'config' / 'webui.json'
    try:
        data = json.loads(path.read_text('utf-8'))
    except (OSError, json.JSONDecodeError):
        return False
    if not data.get('mustChangePassword'):
        return False
    reset_webui_password(tdir)
    return True


def _pids_on_port(port: int) -> list[int]:
    """在监听这个端口的进程 PID（netstat 解析，不依赖 psutil）。"""
    try:
        out = subprocess.run(['netstat', '-ano'], capture_output=True,
                             text=True, errors='replace', timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    pids: list[int] = []
    for line in (out.stdout or '').splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        if not parts[1].endswith(f':{port}'):
            continue
        if parts[3].upper() != 'LISTENING':
            continue
        try:
            pid = int(parts[4])
        except ValueError:
            continue
        if pid not in pids:
            pids.append(pid)
    return pids


def stop_port(port: int = DEFAULT_PORT, log=print,
              timeout: float = 10.0) -> bool:
    """按端口停掉 SnowLuma。返回是否真的停了。"""
    pids = _pids_on_port(port)
    if not pids:
        return True
    for pid in pids:
        log(f'停 SnowLuma（PID {pid}）…')
        try:
            subprocess.run(['taskkill', '/F', '/PID', str(pid)],
                           capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _pids_on_port(port):
            return True
        time.sleep(0.4)
    return not _pids_on_port(port)


def can_login(port: int = DEFAULT_PORT,
              password: str = BOOTSTRAP_PASSWORD,
              timeout: float = 8.0) -> bool:
    """用指定密码登录一次，验证密码确实生效。"""
    try:
        req = urllib.request.Request(
            f'http://{DEFAULT_HOST}:{port}/api/login',
            data=json.dumps({'password': password}).encode('utf-8'),
            headers={'Content-Type': 'application/json'}, method='POST')
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode('utf-8'))
        return bool(isinstance(data, dict) and data.get('token'))
    except Exception:
        return False


def repair_webui_password(tdir: Path | None = None,
                          port: int = DEFAULT_PORT, log=print) -> dict:
    """一键修复：重置成已知密码 → 重启 → 验证登录。

    密码只在启动时读，所以正在跑的时候改文件没用，必须先停。
    返回 {'ok', 'msg', 'port', 'path'}。
    """
    tdir = tdir or snowluma_dir()
    if tdir is None:
        return {'ok': False, 'msg': '找不到 SnowLuma 目录'}

    real = running_port(tdir) or port
    was_alive = webui_alive(real) or webui_alive(port)
    if was_alive:
        log(f'SnowLuma 正在运行（{real}），先停掉——密码只在启动时读')
        if not stop_port(real, log=log):
            return {'ok': False,
                    'msg': f'SnowLuma 停不下来（端口 {real}），先手动退出再试'}
    try:
        path = reset_webui_password(tdir)
    except OSError as exc:
        return {'ok': False, 'msg': f'写 webui.json 失败：{exc}'}
    log(f'已重置 WebUI 密码为 {BOOTSTRAP_PASSWORD}')

    proc = start(tdir, port=port, log=log)
    if proc is None and not (webui_alive(port) or webui_alive(running_port(tdir))):
        return {'ok': False, 'msg': 'SnowLuma 起不来，看 snowluma.log', 'path': str(path)}
    real = running_port(tdir) or port
    ok = can_login(real)
    return {
        'ok': ok,
        'msg': ('密码已重置，登录验证通过' if ok
                else f'密码已重置，但登录验证没通过（端口 {real}）'),
        'port': real,
        'path': str(path),
    }


def start(tdir: Path | None = None, port: int = DEFAULT_PORT,
          log=print) -> subprocess.Popen | None:
    """启动 SnowLuma。已经在跑就返回 None。

    判断「已经在跑」不能只看端口通不通——本机上可能跑着另一份
    SnowLuma（比如开发时用的），端口一样但配置目录完全不同。
    所以这里两个条件都要满足：WebUI 响 + 包内目录里已经有 config。
    """
    tdir = tdir or snowluma_dir()
    if tdir is None:
        log('没找到 snowluma 目录')
        return None

    cdir = tdir / 'config'
    own_has_config = cdir.is_dir() and any(cdir.iterdir()) if cdir.is_dir() else False
    port_alive = webui_alive(port) or webui_alive(running_port(tdir))

    if port_alive and own_has_config:
        log(f'SnowLuma 已经在跑（{port}）')
        return None
    if port_alive and not own_has_config:
        # 端口有东西，但不是这一份。让它自己换个端口。
        log(f'端口 {port} 被别的程序占用，换个端口启动')

    write_runtime(tdir, port)
    if ensure_webui_credentials(tdir):
        log('WebUI 密码没改过，已重置为启动密码（避免每次重启重新随机）')

    env = dict(os.environ)
    env['SNOWLUMA_ACCEPT_EULA'] = '1'
    env['SNOWLUMA_ACCEPT_PRIVACY'] = '1'
    env['SNOWLUMA_WEBUI_HOST'] = DEFAULT_HOST
    env['SNOWLUMA_WEBUI_PORT'] = str(port)
    env['SNOWLUMA_WEBUI_BOOTSTRAP_PASSWORD'] = BOOTSTRAP_PASSWORD

    node = tdir / 'node.exe'
    if not node.exists():
        node = Path('node')       # 没有自带的就用系统的

    log(f'启动 SnowLuma（WebUI 端口 {port}）')
    try:
        out = open(tdir / 'snowluma.log', 'ab')
        proc = subprocess.Popen(
            [str(node), 'index.mjs'], cwd=str(tdir),
            stdout=out, stderr=subprocess.STDOUT, env=env,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except OSError as exc:
        log(f'启动失败：{exc}')
        return None

    # 等 WebUI 起来。SnowLuma 遇到端口占用会自己换，所以要
    # 以 runtime.json 里写的实际端口为准。
    deadline = time.time() + 40
    while time.time() < deadline:
        real = running_port(tdir)
        if webui_alive(real) or webui_alive(port):
            log(f'SnowLuma 就绪（{real}）')
            return proc
        time.sleep(1.0)
    log('SnowLuma 40 秒没起来，看 snowluma\\snowluma.log')
    return proc


def stop(proc: subprocess.Popen | None, log=print) -> None:
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
        log('SnowLuma 已停止')
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 读配置
# ---------------------------------------------------------------------------

def read_onebot(tdir: Path | None = None) -> dict | None:
    """读登录后生成的 onebot_{QQ号}.json，抽出端口和 token。

    登录之前没有这个文件，返回 None。
    有多个号时取最新的那个。
    """
    cdir = config_dir(tdir)
    if not cdir or not cdir.is_dir():
        return None
    files = sorted(cdir.glob('onebot_*.json'),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    files = [f for f in files if not f.name.endswith('.bak')
             and '.bak-' not in f.name]
    if not files:
        return None

    path = files[0]
    try:
        data = json.loads(path.read_text('utf-8'))
    except (OSError, json.JSONDecodeError):
        return None

    qq = path.stem.replace('onebot_', '')
    nets = data.get('networks') or {}
    http_srv = (nets.get('httpServers') or [{}])[0] or {}
    ws_srv = (nets.get('wsServers') or [{}])[0] or {}

    return dict(
        account=qq,
        file=str(path),
        http_port=int(http_srv.get('port') or 3000),
        http_token=str(http_srv.get('accessToken') or ''),
        ws_port=int(ws_srv.get('port') or 3001),
        ws_token=str(ws_srv.get('accessToken') or ''),
    )


def wait_login(tdir: Path | None = None, seconds: float = 180,
               log=print, cancel=None) -> dict | None:
    """等用户扫码登录，等到 onebot_*.json 出现。

    cancel 是个返回 bool 的回调，返回 True 就提前退出（比如用户点了取消）。
    """
    tdir = tdir or snowluma_dir()
    deadline = time.time() + seconds
    while time.time() < deadline:
        if cancel and cancel():
            return None
        info = read_onebot(tdir)
        if info:
            return info
        time.sleep(2.0)
    return None


def open_webui(port: int = DEFAULT_PORT) -> bool:
    """用默认浏览器打开 WebUI。"""
    url = f'http://{DEFAULT_HOST}:{port}'
    try:
        if sys.platform == 'win32':
            os.startfile(url)          # type: ignore[attr-defined]
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', url])
        else:
            subprocess.Popen(['xdg-open', url])
        return True
    except Exception:
        return False
