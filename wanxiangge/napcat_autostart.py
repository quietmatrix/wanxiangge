# -*- coding: utf-8 -*-
"""NapCat 自动拉起 + 快速登录。

目标：启动 runner 时如果 NapCat/QQ 没在运行，自动启动 NapCat，
并优先走本地保存的快速登录，而不是每次都扫码。

注意：NapCat 的快速登录依赖这台机器上 QQ 已保存的登录态。
如果 QQ 要求验证设备/验证码，仍会回退到 QR；这里不会伪造登录。
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path


def _truthy(value, default: bool = True) -> bool:
    text = str(value if value is not None else '').strip().lower()
    if not text:
        return default
    return text in ('1', 'true', 'yes', 'on', '是', '开')


def _post_json(url: str, payload: dict, headers: dict | None = None):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode('utf-8'),
        headers=dict({'Content-Type': 'application/json'}, **(headers or {})))
    with urllib.request.urlopen(req, timeout=8) as resp:
        data = json.loads(resp.read().decode('utf-8', 'replace'))
    if not isinstance(data, dict) or data.get('code') != 0:
        raise RuntimeError(str((data or {}).get('message') or data))
    return data.get('data')


def _webui_credential(root: Path, webui: str) -> str:
    import hashlib
    info = json.loads((root / 'config' / 'webui.json')
                      .read_text('utf-8'))
    token = str(info.get('token') or '')
    if not token:
        raise RuntimeError('NapCat WebUI 没有 token')
    digest = hashlib.sha256((token + '.napcat').encode()).hexdigest()
    data = _post_json(webui.rstrip('/') + '/api/auth/login',
                      {'hash': digest})
    cred = str((data or {}).get('Credential') or '')
    if not cred:
        raise RuntimeError('NapCat WebUI 登录失败')
    return cred


def _quick_login_webui(root: Path, webui: str, account: str) -> bool:
    """通过 NapCat WebUI 的 SetQuickLogin 使用本地登录态，不扫码。"""
    if not webui or not account.isdigit():
        return False
    base = webui.rstrip('/')
    try:
        cred = _webui_credential(root, base)
        headers = {'Authorization': 'Bearer ' + cred}
        status = _post_json(base + '/api/QQLogin/CheckLoginStatus',
                            {}, headers) or {}
        if status.get('coreReady'):
            return True
        rows = _post_json(base + '/api/QQLogin/GetQuickLoginList',
                          {}, headers) or []
        uins = {str(x.get('uin') if isinstance(x, dict) else x)
                for x in rows} if isinstance(rows, list) else set()
        if account not in uins:
            return False
        _post_json(base + '/api/QQLogin/SetQuickLogin',
                   {'uin': account}, headers)
        deadline = time.time() + 20.0
        while time.time() < deadline:
            status = _post_json(base + '/api/QQLogin/CheckLoginStatus',
                                {}, headers) or {}
            if status.get('coreReady'):
                return True
            time.sleep(1.0)
    except Exception:
        return False
    return False


def _launcher(root: Path) -> Path | None:
    if not root or not root.is_dir():
        return None
    for name in ('launcher-win10.bat', 'launcher.bat',
                 'start-nonadmin.bat', 'NapCatWinBootMain.exe'):
        direct = root / name
        if direct.is_file():
            return direct
    for name in ('launcher-win10.bat', 'launcher.bat',
                 'start-nonadmin.bat', 'NapCatWinBootMain.exe'):
        hits = list(root.rglob(name))
        if hits:
            return hits[0]
    return None


def _http_login(cfg) -> dict | None:
    url = str(getattr(cfg, 'onebot_url', '') or '').rstrip('/')
    token = str(getattr(cfg, 'onebot_token', '') or '')
    if not url:
        return None
    try:
        req = urllib.request.Request(
            url + '/get_login_info',
            data=b'{}',
            headers={'Content-Type': 'application/json',
                     'Authorization': 'Bearer ' + token})
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode('utf-8', 'replace'))
        if isinstance(data, dict) and data.get('retcode') in (0, None):
            return data.get('data') if isinstance(data.get('data'), dict) else {}
    except Exception:
        return None
    return None


def launch_args(launcher: Path, account: str, quick_login: bool) -> list[str]:
    """返回启动 NapCat 的命令行。quick_login 时带 -q QQ号。"""
    if launcher.suffix.lower() == '.bat':
        args = ['cmd.exe', '/c', str(launcher)]
    else:
        args = [str(launcher)]
    if quick_login and str(account or '').isdigit():
        args += ['-q', str(account)]
    return args


def _password_md5(password_md5: str = '', password: str = '') -> str:
    """MD5 优先；否则把明文转 MD5；都没有返回空串。"""
    import hashlib
    md5 = str(password_md5 or '').strip()
    if md5:
        return md5
    plain = str(password or '')
    if plain:
        return hashlib.md5(plain.encode('utf-8')).hexdigest()
    return ''


def build_launch_env(account: str, password_md5: str = '',
                     password: str = '') -> dict:
    """NapCat Shell 读取的环境变量；不要把密码/MD5 写进日志。"""
    import hashlib
    env = dict(os.environ)
    if str(account or '').isdigit():
        env['ACCOUNT'] = str(account)
    md5 = str(password_md5 or '').strip()
    plain = str(password or '')
    if not md5 and plain:
        md5 = hashlib.md5(plain.encode('utf-8')).hexdigest()
    if md5:
        env['NAPCAT_QUICK_PASSWORD_MD5'] = md5
    return env


def _webui_alive(webui: str) -> bool:
    if not webui:
        return False
    try:
        with urllib.request.urlopen(webui.rstrip('/') + '/',
                                    timeout=2) as resp:
            return resp.status < 500
    except Exception:
        return False


def ensure_napcat(cfg, log=print) -> bool:
    """确保 NapCat 的 OneBot HTTP 已就绪；必要时拉起 NapCat。

    返回 True 表示端点已可用（不代表账号一定匹配，preflight 还会核对）。
    """
    if str(getattr(cfg, 'onebot_backend', '') or '').lower() != 'napcat':
        return False
    if not _truthy(cfg.get('onebot', 'napcat_auto_start', 'true')):
        return False
    account = str(cfg.get('scope', 'account', '') or '').strip()
    live = _http_login(cfg)
    if live is not None:
        got = str(live.get('user_id') or '')
        if not account or got == account:
            return True
        log(f'[NapCat] OneBot 已在线但登录的是 {got}，实例要 {account}')
        return False
    root = Path(str(cfg.get('onebot', 'napcat_dir', '') or
                     r'C:\TulpaMCP\NapCat'))
    webui = str(cfg.get('onebot', 'napcat_webui', '') or '').strip()
    # NapCat 已经起来了：先通过 WebUI 尝试快速登录，不要再启动第二份。
    if _webui_alive(webui):
        if _quick_login_webui(root, webui, account):
            log(f'[NapCat] 已用本地登录态快速登录 {account}')
            deadline = time.time() + 20.0
            while time.time() < deadline:
                info = _http_login(cfg)
                if info is not None and (
                        not account or str(info.get('user_id') or '') == account):
                    log(f'[NapCat] OneBot 已就绪：{account}')
                    return True
                time.sleep(1.0)
        log('[NapCat] WebUI 已在运行，但没有可用快速登录态；不重复启动')
        return False
    launcher = _launcher(root)
    if launcher is None:
        log(f'[NapCat] 没找到启动器：{root}')
        return False
    quick = _truthy(cfg.get('onebot', 'napcat_quick_login', 'true'))
    args = launch_args(launcher, account, quick)
    md5 = str(cfg.get('onebot', 'napcat_quick_password_md5', '') or '').strip()
    plain = str(cfg.get('onebot', 'napcat_quick_password', '') or '')
    env = build_launch_env(account, md5, plain)
    log(f'[NapCat] 自动拉起 QQ 进程：{" ".join(args)}')
    if md5 or plain:
        log('[NapCat] 已读取配置中的密码凭据（不显示）')
    if webui:
        log(f'[NapCat] 如需扫码，请打开 WebUI：{webui}')
    try:
        creation = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        subprocess.Popen(args, cwd=str(launcher.parent),
                         env=env,
                         creationflags=creation,
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except Exception as exc:
        log(f'[NapCat] 启动失败：{type(exc).__name__}: {exc}')
        return False
    deadline = time.time() + 45.0
    while time.time() < deadline:
        info = _http_login(cfg)
        if info is not None:
            got = str(info.get('user_id') or '')
            if not account or got == account:
                log(f'[NapCat] OneBot 已就绪：{got}')
                return True
            log(f'[NapCat] 登录的是 {got}，实例要 {account}，等待中…')
        time.sleep(1.0)
    log('[NapCat] 45 秒内没等到 OneBot/快速登录；'
        '若需要扫码，请在 NapCat WebUI 完成后再启动 runner')
    return False
