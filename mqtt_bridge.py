# -*- coding: utf-8 -*-
"""PC 端巴法云 MQTT 桥。

职责
----
1. 连巴法云（TLS 9503），订阅指令主题
2. 校验手机发来的指令：HMAC-SHA256 + 时间窗 + 幂等
3. 调控制层执行（启动/停止/同步/模式/试运行/发指令/日志尾部）
4. 定时发布状态快照（retain），执行完发回执

主题约定（巴法云：发到 `主题/set` 才会推送给订阅者）
-----------------------------------------------------
    手机 → 电脑   发布 cmd_topic + '/set'     电脑订阅 cmd_topic
    电脑 → 手机   发布 stat_topic + '/set'    手机订阅 stat_topic（retain）
    电脑 → 手机   发布 ack_topic + '/set'     手机订阅 ack_topic

为什么单独一个进程
------------------
万象阁控制台窗口关了它还要活；runner 挂了它更要活——远程救火的前提是
bridge 不跟它们绑在一起。

用法
----
    python mqtt_bridge.py                 # 常驻
    python mqtt_bridge.py --once          # 连上、发一条状态、退出（验收用）
    python mqtt_bridge.py --config xxx.ini
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

VERSION = 1
WHITELIST = {'start', 'stop', 'status', 'sync', 'set_mode', 'set_dry', 'log_tail'}
MODES = {'quiet', 'natural', 'active'}
MODE_CODE = {'quiet': 'q', 'natural': 'n', 'active': 'a'}
# 巴法云单条消息上限实测 191 字节（192 起云端静默丢弃，publish 仍返回成功）
MAX_MESSAGE_BYTES = 191

# 日志脱敏：token、32 位以上 hex、43 位 base64url、Authorization 头
_TOKEN_RE = re.compile(
    r'(?i)(\b(?:token|secret|api[_-]?key|password|key)\b\s*[=:]\s*)(\S+)')
_HEX_RE = re.compile(r'\b[0-9a-fA-F]{32,}\b')
_B64_RE = re.compile(r'\b[A-Za-z0-9_-]{40,}\b')
_BEARER_RE = re.compile(r'(?i)(authorization\s*:\s*bearer\s+)\S+')


def log_line(text: str) -> str:
    stamp = time.strftime('%Y-%m-%d %H:%M:%S')
    return f'{stamp} {text}'


def canonical_args(args: dict) -> str:
    """args 规范化：键排序 + 紧凑 + 不转义非 ASCII。

    两端必须一致，否则签名对不上。浮点一律拒绝——JS 写 1、Python 可能
    写 1.0，这是最常见的「签名永远不对」来源。
    """
    clean = {}
    for key in sorted(args.keys()):
        value = args[key]
        if isinstance(value, float):
            raise ValueError(f'args.{key} 不支持浮点数')
        if isinstance(value, bool):
            clean[key] = value
        elif isinstance(value, int):
            clean[key] = value
        elif isinstance(value, str):
            clean[key] = value
        else:
            raise ValueError(f'args.{key} 只允许 string/int/bool')
    return json.dumps(clean, ensure_ascii=False, separators=(',', ':'),
                      sort_keys=True)


def canonical_string(v: int, cmd_id: str, ts: int, cmd: str,
                     args_json: str) -> str:
    return f'{v}|{cmd_id}|{ts}|{cmd}|{args_json}'


def sign(secret: str, text: str) -> str:
    return hmac.new(secret.encode('utf-8'), text.encode('utf-8'),
                    hashlib.sha256).hexdigest()


def classify_payload(payload: str) -> str:
    """区分「命令」「状态」「回执」「其他」。

    单主题部署时 cmd/stat/ack 共用一个主题，bridge 会收到自己发的状态和
    回执（也有可能是 retain 补发）。这些不该走验签，更不该记成「拒绝指令」。
    """
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, TypeError):
        return 'other'
    if not isinstance(data, dict):
        return 'other'
    if 'at' in data or 'seq' in data or isinstance(data.get('instances'), list):
        return 'stat'
    if data.get('id') and 'cmd' not in data:
        return 'ack'
    if data.get('cmd'):
        return 'command'
    return 'other'


def verify_command(payload: str, secret: str, now: float | None = None,
                   max_skew: int = 60,
                   whitelist: set[str] | None = None) -> tuple[bool, dict, str]:
    """校验一条指令。返回 (ok, 指令 dict, 拒绝原因)。"""
    allowed = whitelist or WHITELIST
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, TypeError):
        return False, {}, '不是合法 JSON'
    if not isinstance(data, dict):
        return False, {}, '不是 JSON 对象'
    if data.get('v') != 1:
        return False, {}, f'协议版本不支持（v={data.get("v")!r}）'
    cmd_id = data.get('id')
    if not isinstance(cmd_id, str) or not cmd_id.strip():
        return False, {}, '缺少 id'
    ts = data.get('ts')
    if not isinstance(ts, int) or isinstance(ts, bool):
        return False, {}, '缺少 ts'
    current = int(now if now is not None else time.time())
    if abs(current - ts) > max_skew:
        return False, {}, f'时间窗超出（差 {current - ts}s）'
    cmd = data.get('cmd')
    if not isinstance(cmd, str) or cmd not in allowed:
        return False, {}, f'未知指令：{cmd!r}'
    args = data.get('args', {})
    if not isinstance(args, dict):
        return False, {}, 'args 必须是对象'
    try:
        args_json = canonical_args(args)
    except ValueError as exc:
        return False, {}, str(exc)
    sig = data.get('sig')
    if not isinstance(sig, str) or len(sig) not in (32, 64):
        return False, {}, 'sig 格式不对'
    expected = sign(secret, canonical_string(1, cmd_id.strip(), ts, cmd,
                                             args_json))
    given = sig.lower()
    # 手机端为了塞进 191 字节会截断成 128 位（32 hex）；
    # 全量 64 hex 也接受，兼容旧客户端。
    if len(given) == 32:
        expected = expected[:32]
    if not hmac.compare_digest(expected, given):
        return False, {}, '签名不对'
    return True, {'id': cmd_id.strip(), 'ts': ts, 'cmd': cmd,
                  'args': args, 'args_json': args_json}, ''


def redact(text: str, max_chars: int = 4000) -> str:
    """日志脱敏 + 截断。不猜内容，只按模式压掉明显敏感串。"""
    out = _BEARER_RE.sub(r'\1***', text)
    out = _TOKEN_RE.sub(r'\1***', out)
    out = _HEX_RE.sub('***', out)
    out = _B64_RE.sub('***', out)
    lines = out.splitlines()
    if len(lines) > 60:
        lines = lines[-60:]
    out = '\n'.join(lines)
    if len(out) > max_chars:
        out = out[:max_chars] + '\n...（已截断）'
    return out


def instance_key(name: str) -> str:
    return {'知镜': 'zj', '鉴镜': 'jj'}.get(name, name[:2] or 'x')


def build_stat(state: dict, running: dict, started_at: dict,
               seq: int, now: float | None = None) -> dict:
    """压缩状态 v2：巴法云单条最多 191 字节，长键/对象装不下。

    字段顺序（数组，省字节）：
        [k, run(0/1), up, mode(1 字符), dry(0/1), sent, cap, grp, err(≤12)]
    名字不进消息，App 用 k 映射（zj=知镜，jj=鉴镜）。
    """
    current = int(now if now is not None else time.time())
    cfg = state.get('config', {})
    selected = state.get('selected', [])
    mode = MODE_CODE.get(str(cfg.get('mode') or ''), '?')
    dry = 1 if str(cfg.get('dry_run') or 'false').lower() == 'true' else 0
    cap = _to_int(cfg.get('daily_cap'), 300)
    rows = []
    for item in state.get('instances', []):
        name = item.get('name', '')
        is_run = bool(running.get(name))
        begin = started_at.get(name, 0)
        rows.append([
            str(item.get('key') or instance_key(name)),
            1 if is_run else 0,
            int(max(0, current - begin)) if is_run and begin else 0,
            mode, dry,
            0,                                  # sent：runner 写 stats.json 后接入
            cap,
            len(selected),
            str(item.get('last_error') or '')[:12],
        ])
    return {'v': 2, 'at': current, 's': seq, 'b': 1, 'i': rows}


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False,
                      separators=(',', ':')).encode('utf-8')


def fit_ack_payload(cmd_id: str, ok: bool, message: str,
                    limit: int = MAX_MESSAGE_BYTES) -> str:
    """回执也要塞进 191 字节；msg 太长就逐字符截断到刚好放得下。

    注意：不能按「字节数」去给字符串切片——多字节字符会切不到位，
    以前就写死过一次循环。这里逐字符退，最多几百次，够快。
    """
    text = str(message)
    base = {'v': 1, 'id': cmd_id, 'ok': bool(ok),
            'msg': text, 'ts': int(time.time())}
    raw = _json_bytes(base)
    while len(raw) > limit and text:
        text = text[:-1]
        base['msg'] = text
        raw = _json_bytes(base)
    return raw.decode('utf-8')


def build_stat_payload(state: dict, running: dict, started_at: dict,
                       seq: int) -> str:
    """状态同样要压到 191 字节；超了就先丢 err，再减少实例。"""
    payload = build_stat(state, running, started_at, seq)
    raw = _json_bytes(payload)
    if len(raw) <= MAX_MESSAGE_BYTES:
        return raw.decode('utf-8')
    for row in payload['i']:
        row[8] = ''
    raw = _json_bytes(payload)
    if len(raw) <= MAX_MESSAGE_BYTES:
        return raw.decode('utf-8')
    while len(payload['i']) > 1 and len(_json_bytes(payload)) > MAX_MESSAGE_BYTES:
        payload['i'].pop()
    raw = _json_bytes(payload)
    if len(raw) > MAX_MESSAGE_BYTES:
        raise ValueError(f'状态压缩后仍超 {MAX_MESSAGE_BYTES} 字节：{len(raw)}')
    return raw.decode('utf-8')


def _to_int(value, fallback: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def load_config(path: Path) -> dict:
    import configparser
    cp = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
    if not cp.read(str(path), encoding='utf-8'):
        raise SystemExit(f'读不到配置：{path}')
    def get(section: str, key: str, default: str = '') -> str:
        return cp.get(section, key, fallback=default).strip()

    hmac_key = get('security', 'hmac_key')
    key_file = get('security', 'hmac_key_file', 'mqtt_hmac.key')
    if not hmac_key:
        key_path = (path.parent / key_file)
        try:
            hmac_key = key_path.read_text('utf-8').rstrip('\r\n')
        except OSError as exc:
            raise SystemExit(f'读不到 HMAC 密钥文件 {key_path}：{exc}')
    return {
        'host': get('bemfa', 'host', 'bemfa.com'),
        'port': _to_int(get('bemfa', 'port', '9503'), 9503),
        'tls': get('bemfa', 'tls', 'true').lower() == 'true',
        'uid': get('bemfa', 'uid'),
        'app_id': get('bemfa', 'app_id'),
        'secret_key': get('bemfa', 'secret_key'),
        'client_id': get('bemfa', 'client_id'),
        'cmd_topic': get('bemfa', 'cmd_topic', 'QQACmd'),
        'stat_topic': get('bemfa', 'stat_topic', 'QQAStat'),
        'ack_topic': get('bemfa', 'ack_topic', 'QQAAck'),
        'hmac_key': hmac_key,
        'max_skew': _to_int(get('security', 'max_skew_seconds', '60'), 60),
        'stat_interval': _to_int(get('bridge', 'stat_interval', '60'), 60),
        'mirror_ack_to_cmd': get('bridge', 'mirror_ack_to_cmd', 'true').lower() == 'true',
        'log_file': str(path.parent / get('bridge', 'log_file',
                                          'data/mqtt-bridge.log')),
        'audit_file': str(path.parent / get('bridge', 'audit_file',
                                            'data/mqtt-bridge-audit.log')),
    }



# ---------------------------------------------------------------------------
# 下面这份是唯一生效的实现：以前这个文件里复制过三份 BridgeLog/MqttBridge，
# Python 只用最后一份，结果「修好的版本」写在前面那份里、永远不生效。
# 2026-11-22 清理：只保留最新一份 + 互斥体单实例锁。
# ---------------------------------------------------------------------------
class BridgeLog:
    def __init__(self, path: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()

    def __call__(self, message: str) -> None:
        line = log_line(message)
        print(line, flush=True)
        with self.lock:
            try:
                if self.path.exists() and self.path.stat().st_size > 5 * 1024 * 1024:
                    backup = self.path.with_suffix(self.path.suffix + '.1')
                    try:
                        backup.unlink()
                    except OSError:
                        pass
                    self.path.rename(backup)
                with self.path.open('a', encoding='utf-8') as fh:
                    fh.write(line + '\n')
            except OSError:
                pass


class MqttBridge:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.log = BridgeLog(cfg['log_file'])
        self.backend = None          # 延迟导入，单测不碰 tkinter
        self.client = None
        self.seq = 0
        self.started_at: dict[str, float] = {}
        self.seen_ids: dict[str, float] = {}
        self.stopped = threading.Event()
        self.stat_thread: threading.Thread | None = None
        self.watchdog_thread: threading.Thread | None = None
        self._last_pub_at = 0.0

    # ---------------- 控制层 ----------------
    def load_backend(self):
        from console_web import Bridge
        self.backend = Bridge(auto_bring_up=False)
        self.backend.boot()
        self.log(f'控制层就绪：{[i["name"] for i in self.backend.state()["instances"]]}')

    def build_stat_payload(self) -> str:
        state = self.backend.state()
        # 手机端按 key 认账号。清单里存的 key 优先，取不到才退回
        # instance_key() 的老规则（知镜→zj、鉴镜→jj、其它取名字前两字）。
        try:
            from wanxiangge import accounts
            keys = {a.name: a.key for a in accounts.load(HERE)[0]}
            for item in state.get('instances', []):
                item['key'] = keys.get(item.get('name') or '', '')
        except Exception:
            pass
        running = {}
        for item in state.get('instances', []):
            name = item.get('name', '')
            proc = self.backend.procs.get(name)
            alive = bool(proc and proc.poll() is None)
            running[name] = alive
            if alive and name not in self.started_at:
                self.started_at[name] = time.time()
            if not alive:
                self.started_at.pop(name, None)
            item['pid'] = proc.pid if alive and proc else 0
        self.seq += 1
        return build_stat_payload(state, running, self.started_at, self.seq)

    # ---------------- 指令 ----------------
    def handle_command(self, payload: str) -> None:
        kind = classify_payload(payload)
        if kind in ('stat', 'ack'):
            return                      # 单主题模式下自己的状态/回执，静默忽略
        ok, cmd, reason = verify_command(payload, self.cfg['hmac_key'],
                                         max_skew=self.cfg['max_skew'])
        if not ok:
            self.log(f'拒绝指令：{reason}')
            self.audit('reject', '', reason)
            # 能解出 id 就回一条失败回执，方便手机端提示
            try:
                maybe = json.loads(payload)
                cid = maybe.get('id') if isinstance(maybe, dict) else ''
            except (json.JSONDecodeError, TypeError):
                cid = ''
            if isinstance(cid, str) and cid:
                self.publish_ack(cid, False, f'被拒绝：{reason}')
            return
        cmd_id = cmd['id']
        if self.is_duplicate(cmd_id):
            self.log(f'忽略重复指令 {cmd_id}')
            return
        self.seen_ids[cmd_id] = time.time()
        self.audit('accept', cmd['cmd'], json.dumps(cmd['args'],
                                                    ensure_ascii=False))
        try:
            result, ok = self.run_command(cmd['cmd'], cmd['args'])
        except Exception as exc:                      # 单条指令不能拖死 bridge
            result, ok = f'{type(exc).__name__}: {exc}', False
            self.log(f'指令 {cmd["cmd"]} 执行失败：{result}')
        self.publish_ack(cmd_id, ok, result)
        self.publish_stat()

    def run_command(self, cmd: str, args: dict) -> tuple[str, bool]:
        name = str(args.get('name') or '')
        if cmd == 'status':
            return '状态已刷新', True
        if cmd in ('start', 'stop', 'sync', 'instruction', 'log_tail',
                   'set_mode', 'set_dry') and not name:
            return '缺少实例名 name', False
        if name and name not in [i['name'] for i in
                                 self.backend.state()['instances']]:
            return f'没有这个实例：{name}', False

        if cmd == 'start':
            result = self.backend.start(name)
            if result.get('ok'):
                self.started_at[name] = time.time()
            return result.get('msg') or ('已启动' if result.get('ok') else '启动失败'), bool(result.get('ok'))
        if cmd == 'stop':
            result = self.backend.stop(name)
            self.started_at.pop(name, None)
            return result.get('msg') or ('已请求停止' if result.get('ok') else '未在运行'), bool(result.get('ok'))
        if cmd == 'sync':
            result = self.backend.sync(name)
            return ('同步已开始' if result.get('ok') else result.get('msg') or '同步失败'), bool(result.get('ok'))
        if cmd == 'instruction':
            text = str(args.get('text') or '').strip()
            if not text:
                return '指令内容为空', False
            result = self.backend.instruction(name, text)
            return ('指令已投递' if result.get('ok') else result.get('msg') or '投递失败'), bool(result.get('ok'))
        if cmd == 'set_mode':
            mode = str(args.get('mode') or '')
            if mode not in MODES:
                return f'模式必须是 {"/".join(sorted(MODES))}', False
            self.backend.save_behavior(name, mode,
                                       self._cfg_bool(name, 'safety', 'dry_run'),
                                       self._cfg(name, 'behavior', 'wait_seconds', '15'),
                                       bool(self._cfg_bool(name, 'behavior', 'friends')),
                                       self.backend.auto_restart)
            return f'模式已改为 {mode}（重启 runner 生效）', True
        if cmd == 'set_dry':
            value = args.get('on')
            if not isinstance(value, bool):
                return 'set_dry 需要 args.on = true/false', False
            self.backend.save_behavior(name,
                                       self._cfg(name, 'behavior', 'mode', 'natural'),
                                       value,
                                       self._cfg(name, 'behavior', 'wait_seconds', '15'),
                                       bool(self._cfg_bool(name, 'behavior', 'friends')),
                                       self.backend.auto_restart)
            return f'试运行已{"打开" if value else "关闭"}（重启 runner 生效）', True
        if cmd == 'log_tail':
            lines = _to_int(args.get('lines'), 30)
            return self.read_log_tail(name, lines), True
        return f'未知指令：{cmd}', False

    def _cfg(self, name: str, section: str, key: str, default: str = '') -> str:
        from console_web import read_config, _cfg_path
        cfg = read_config(_cfg_path(name))
        return cfg.get(section, {}).get(key, default)

    def _cfg_bool(self, name: str, section: str, key: str) -> bool:
        return str(self._cfg(name, section, key, 'false')).lower() == 'true'

    def read_log_tail(self, name: str, lines: int) -> str:
        from wanxiangge.config import Config
        from console_web import _cfg_path
        cfg = Config(_cfg_path(name))
        account = cfg.get('scope', 'account') or ''
        path = Path(cfg.data_dir()) / '日志' / f'runner-{account}.log'
        try:
            text = path.read_text('utf-8', errors='replace')
        except OSError as exc:
            return f'读不到日志（{path.name}）：{exc}'
        tail = '\n'.join(text.splitlines()[-max(1, min(lines, 60)):])
        return redact(tail)

    def is_duplicate(self, cmd_id: str) -> bool:
        now = time.time()
        for old in [k for k, t in self.seen_ids.items() if now - t > 600]:
            self.seen_ids.pop(old, None)
        return cmd_id in self.seen_ids

    # ---------------- MQTT ----------------
    def client_options(self) -> dict:
        cfg = self.cfg
        options = {
            'client_id': cfg['client_id'] or cfg['uid'],
            'protocol': None,
        }
        if not options['client_id']:
            raise SystemExit('配置里 uid / client_id 至少要填一个')
        return options

    def start(self) -> None:
        import paho.mqtt.client as mqtt
        self.load_backend()
        # 启动自检：Tulpa / SnowLuma(OneBot) 不在就拉起来。后台跑，不挡 MQTT。
        # 只处理「启用且在 start_max 内」的账号——跟控制台同一套口径，
        # 否则 bridge 会把所有号全拉起来，上限形同虚设。
        try:
            from wanxiangge.preflight import ensure_async
            self.log('[启动自检] 检查 Tulpa / OneBot…')
            pick = getattr(self.backend, '_auto_targets', None)
            targets = pick() if callable(pick) else self.backend.instances
            ensure_async(targets, log=self.log)
        except Exception as exc:
            self.log(f'[启动自检] 跳过：{type(exc).__name__}: {exc}')
        opts = self.client_options()
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                             client_id=opts['client_id'],
                             protocol=mqtt.MQTTv311)
        if self.cfg['tls']:
            client.tls_set()
        if self.cfg['app_id'] and self.cfg['secret_key']:
            client.username_pw_set(self.cfg['app_id'], self.cfg['secret_key'])
        client.on_connect = self.on_connect
        client.on_message = self.on_message
        client.on_disconnect = self.on_disconnect
        self.client = client
        self.log(f'连接 {self.cfg["host"]}:{self.cfg["port"]} '
                 f'（{"TLS" if self.cfg["tls"] else "明文"}，'
                 f'client_id={opts["client_id"]}）')
        client.connect(self.cfg['host'], self.cfg['port'], keepalive=60)
        client.loop_start()
        self.stat_thread = threading.Thread(target=self.stat_loop, daemon=True)
        self.stat_thread.start()
        self.watchdog_thread = threading.Thread(target=self.watchdog_loop,
                                                daemon=True)
        self.watchdog_thread.start()

    def on_connect(self, client, userdata, flags, reason_code, properties=None):
        ok = int(getattr(reason_code, 'value', reason_code) or 0) == 0
        if not ok:
            self.log(f'连接失败：{reason_code}')
            return
        self.log('已连接，订阅指令主题')
        client.subscribe(self.cfg['cmd_topic'], qos=1)
        self.publish_stat()

    def on_message(self, client, userdata, message):
        try:
            payload = message.payload.decode('utf-8', 'replace')
        except Exception:
            return
        if message.topic != self.cfg['cmd_topic']:
            return
        threading.Thread(target=self.handle_command, args=(payload,),
                         daemon=True).start()

    def on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        if self.stopped.is_set():
            return
        self.log(f'连接断开：{reason_code}，自动重连交给 paho')

    def publish_stat(self) -> None:
        if self.client is None:
            return
        try:
            payload = self.build_stat_payload()
        except ValueError as exc:
            # 账号多到压不进 191 字节（build_stat_payload 会先丢 err、再丢实例，
            # 丢到只剩一个还超长就抛）。这时宁可不发，也不要让云端静默丢掉。
            self.log(f'状态压不进 {MAX_MESSAGE_BYTES} 字节，跳过本条：{exc}')
            return
        if len(payload.encode('utf-8')) > MAX_MESSAGE_BYTES:
            self.log('状态超长，放弃本条发布')
            return
        topic = self.cfg['stat_topic'] + '/set'
        try:
            info = self.client.publish(topic, payload, qos=1, retain=True)
            self._last_pub_at = time.time()
            self.log(f'状态发布 rc={info.rc} len={len(payload)} topic={topic}')
            if info.rc != 0:
                self.log(f'状态发布失败 rc={info.rc}')
        except Exception as exc:
            self.log(f'状态发布异常：{exc}')

    def publish_ack(self, cmd_id: str, ok: bool, message: str) -> None:
        if self.client is None:
            return
        payload = fit_ack_payload(cmd_id, ok, message)
        try:
            self.client.publish(self.cfg['ack_topic'] + '/set', payload,
                                qos=1, retain=False)
            # HTTP 轮询的手机端没有 ack 主题订阅能力，只能读 topicInfo；
            # 把回执镜像到指令主题，手机轮询 QQget 就能拿到。
            if self.cfg.get('mirror_ack_to_cmd'):
                self.client.publish(self.cfg['cmd_topic'] + '/set', payload,
                                    qos=1, retain=False)
            self.audit('ack', cmd_id, f'{"ok" if ok else "fail"} {message[:200]}')
        except Exception as exc:
            self.log(f'回执发布异常：{exc}')

    def audit(self, kind: str, cmd_id: str, detail: str) -> None:
        try:
            path = Path(self.cfg['audit_file'])
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('a', encoding='utf-8') as fh:
                fh.write(log_line(f'{kind}\t{cmd_id}\t{detail}') + '\n')
        except OSError:
            pass

    def cloud_message_age(self) -> int | None:
        """云端这个主题最后一条消息距今多少秒；读不到返回 None。"""
        import urllib.request
        uid = self.cfg['uid']
        if not uid:
            return None
        url = (f'https://apis.bemfa.com/vb/api/v2/topicInfo'
               f'?openID={uid}&type=1&topic={self.cfg["stat_topic"]}')
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = json.loads(resp.read().decode('utf-8')).get('data') or {}
        unix = data.get('unix')
        if not unix:
            return None
        return max(0, int(time.time()) - int(unix))

    def watchdog_loop(self) -> None:
        """防止 MQTT 假死：连接看着在、消息云端收不到。

        TCP 半开（电脑睡眠、Wi-Fi 切换、被同 clientID 顶掉）时，
        paho 的 publish 仍返回 rc=0，但云端没有新消息。这里定期用 HTTP
        读一下云端最新消息时间，太久没更新就强制重连。
        """
        interval = max(60, _to_int(self.cfg.get('watchdog_interval'), 180))
        while not self.stopped.wait(interval):
            if not self.cfg.get('watchdog', True):
                continue
            try:
                age = self.cloud_message_age()
            except Exception as exc:
                self.log(f'云端探活失败：{type(exc).__name__}: {exc}')
                continue
            if age is None:
                continue
            if age > interval + 60:
                self.log(f'云端状态 {age}s 未更新（疑似假死），重连 MQTT…')
                self.reconnect()

    def reconnect(self) -> None:
        client = self.client
        if client is None:
            return
        try:
            client.disconnect()
        except Exception:
            pass
        time.sleep(1)
        try:
            client.connect(self.cfg['host'], self.cfg['port'], keepalive=60)
            self.log('MQTT 已重连')
        except Exception as exc:
            self.log(f'MQTT 重连失败：{type(exc).__name__}: {exc}')
            return
        self.publish_stat()

    def stat_loop(self) -> None:
        while not self.stopped.wait(self.cfg['stat_interval']):
            self.publish_stat()

    def close(self) -> None:
        self.stopped.set()
        if self.client is not None:
            try:
                self.client.disconnect()
                self.client.loop_stop()
            except Exception:
                pass
        self.log('已退出')
_mutex_handle = None


def single_instance_guard() -> None:
    """同一时间只允许一个 bridge。

    以前用「锁文件里写 PID + OpenProcess 判断」，PID 被系统复用时会把
    已退出的旧进程当成还活着，于是新进程被误判为「已有 bridge 在运行」。
    改用 Windows 命名互斥体：进程退出（包括崩溃）系统自动释放，
    不会留下假阳性。
    """
    global _mutex_handle
    import ctypes
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, 'wanxiangge-mqtt-bridge')
    if not handle:
        raise SystemExit('创建单实例锁失败')
    if kernel32.GetLastError() == 183:          # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        raise SystemExit('已有 bridge 在运行，不重复启动')
    _mutex_handle = handle
    # 顺手记一份 PID，方便排查（不再作为判断依据）
    try:
        lock = HERE / 'data' / 'mqtt-bridge.lock'
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(str(os.getpid()), 'ascii')
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='万象阁 巴法云 MQTT 桥')
    parser.add_argument('--config', default=str(HERE / 'mqtt-bridge.ini'))
    parser.add_argument('--once', action='store_true',
                        help='连上发一条状态就退出（验收用）')
    args = parser.parse_args(argv)
    cfg = load_config(Path(args.config))
    bridge = MqttBridge(cfg)
    single_instance_guard()
    bridge.log(f'bridge 启动 v{VERSION}，主题 cmd={cfg["cmd_topic"]} '
               f'stat={cfg["stat_topic"]} ack={cfg["ack_topic"]}')
    try:
        bridge.start()
    except KeyboardInterrupt:
        bridge.close()
        return 0
    except Exception as exc:
        bridge.log(f'连接失败：{type(exc).__name__}: {exc}')
        bridge.close()
        if args.once:
            return 2
        bridge.log('10 秒后重试连接')
        time.sleep(10)
        return main(argv)

    try:
        if args.once:
            time.sleep(3)
            bridge.publish_stat()
            time.sleep(2)
            return 0
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        bridge.log('收到 Ctrl+C')
    finally:
        bridge.close()
    return 0
if __name__ == '__main__':
    raise SystemExit(main())
