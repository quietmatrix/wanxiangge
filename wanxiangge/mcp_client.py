# -*- coding: utf-8 -*-
"""MCP 客户端 —— 跟 Tulpa 说话的唯一通道。

为什么要单独一层
----------------
MCP 有几个容易踩的地方，集中在这里处理，上层不用管：

1. **认证**：`Authorization: Bearer <token>`，token 43 字符，
   只在 Tulpa 建连接时返回一次，丢了找不回来。

2. **响应可能是 SSE**：Tulpa 有时回 `data: {...}` 这种流式格式，
   不是纯 JSON。这里统一剥掉。

3. **会话编号**：MCP 是会话式的，`initialize` 之后拿到的 session id
   要在后续请求里带上。不带上，Tulpa 不认。

4. **工具返回是嵌套的**：`result.content[0].text` 里才是一层 JSON 字符串，
   要再解一次。

这几条都是实测出来的，不是猜的。
"""

from __future__ import annotations

import json
import random
import urllib.error
import urllib.request


class MCPError(RuntimeError):
    """MCP 层出错。消息直接给人看，所以写清楚人话。"""


class MCPClient:
    def __init__(self, url: str, token: str, timeout: float = 30):
        self.url = (url or '').strip()
        self.token = (token or '').strip()
        self.timeout = timeout
        self.session_id = ''
        # JSON-RPC 的 id 必须在这个 MCP 端点内唯一。
        # 一个进程跑多个会话时会有多个 client（群一个、每个私聊一个），
        # 如果都从 0 开始数，两个线程同一时刻发的 1 号请求会被 Tulpa
        # 当成重复请求，直接回 409 "MCP request denied"——看着像权限问题，
        # 其实是撞号。所以起始值随机取一个大数。
        self._next_id = random.randrange(1_000_000, 2_000_000_000)
        if not self.url:
            raise MCPError('没填 MCP 地址')
        if not self.token:
            raise MCPError('没填 MCP token')

    # ------------------------------------------------------------------
    # 底层
    # ------------------------------------------------------------------
    def _post(self, payload: dict, *, expect_session: bool = True) -> dict:
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json, text/event-stream',
            'Authorization': f'Bearer {self.token}',
        }
        if expect_session and self.session_id:
            headers['Mcp-Session-Id'] = self.session_id
        req = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode('utf-8'),
            method='POST', headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                sid = resp.headers.get('Mcp-Session-Id') or resp.headers.get('mcp-session-id')
                if sid:
                    self.session_id = sid
                raw = resp.read().decode('utf-8', 'replace')
        except urllib.error.HTTPError as exc:
            body = exc.read().decode('utf-8', 'replace')[:300]
            if exc.code == 401:
                raise MCPError(
                    'MCP 认证失败。token 不对，或者 Tulpa 里这个连接被撤销了。') from None
            raise MCPError(f'MCP 返回 HTTP {exc.code}：{body}') from None
        except urllib.error.URLError as exc:
            raise MCPError(
                f'连不上 MCP（{self.url}）：{exc.reason}\n'
                f'检查 Tulpa 是否在运行、MCP 服务是否已启用。') from None
        return self._parse(raw)

    @staticmethod
    def _parse(raw: str) -> dict:
        """回应可能是纯 JSON，也可能是 SSE（data: 开头）。两种都认。"""
        text = raw.strip()
        if not text:
            return {}
        if text.startswith('data:'):
            chunks = []
            for line in text.splitlines():
                if line.startswith('data:'):
                    chunks.append(line[5:].strip())
            text = ''.join(chunks)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise MCPError(f'MCP 返回内容无法解析：{text[:200]}') from None

    # ------------------------------------------------------------------
    # 协议
    # ------------------------------------------------------------------
    def initialize(self) -> dict:
        """握手。之后 self.session_id 会被填上。"""
        payload = {
            'jsonrpc': '2.0', 'id': self._next_id, 'method': 'initialize',
            'params': {
                'protocolVersion': '2024-11-05',
                'capabilities': {},
                'clientInfo': {'name': 'wanxiangge', 'version': '1.0'},
            },
        }
        self._next_id += 1
        result = self._post(payload, expect_session=False)
        if 'error' in result:
            raise MCPError(f'握手失败：{result["error"]}')
        # 握手后发一条 initialized 通知，这是 MCP 规范要求的
        try:
            self._post({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        except MCPError:
            pass          # 有些实现不要求，失败不拦
        return result.get('result') or {}

    def list_tools(self) -> list[str]:
        result = self._post({'jsonrpc': '2.0', 'id': self._next_id,
                             'method': 'tools/list', 'params': {}})
        self._next_id += 1
        if 'error' in result:
            raise MCPError(f'拿工具列表失败：{result["error"]}')
        tools = ((result.get('result') or {}).get('tools') or [])
        return [t.get('name', '') for t in tools if isinstance(t, dict)]

    def call(self, name: str, arguments: dict | None = None,
             timeout: float | None = None) -> object:
        """调一个工具，把嵌套的 JSON 拆开返回。

        Tulpa 的返回值是两层：外层 MCP result，里层 content[0].text 的 JSON 字符串。
        这里统一拆到最里面，上层拿到什么就是什么。
        """
        if timeout is not None:
            old = self.timeout
            self.timeout = timeout
            try:
                return self._call_inner(name, arguments)
            finally:
                self.timeout = old
        return self._call_inner(name, arguments)

    def call_raw(self, name: str, arguments: dict | None = None,
                 timeout: float | None = None) -> dict:
        """调工具但保留 MCP 原始 result。

        图片工具（read_chat_image）返回的是 content 里的 image 项，
        `call()` 只拼 text，会把像素丢掉。要图就必须走这条。
        """
        payload = {
            'jsonrpc': '2.0', 'id': self._next_id, 'method': 'tools/call',
            'params': {'name': name, 'arguments': arguments or {}},
        }
        self._next_id += 1
        old = self.timeout
        if timeout is not None:
            self.timeout = timeout
        try:
            result = self._post(payload)
        finally:
            self.timeout = old
        if 'error' in result:
            err = result['error']
            msg = err.get('message') if isinstance(err, dict) else str(err)
            raise MCPError(f'{name} 调用失败：{msg}')
        inner = result.get('result') or {}
        if inner.get('isError'):
            raise MCPError(f'{name} 返回错误：{self._text_of(inner)[:300]}')
        return inner

    def _call_inner(self, name: str, arguments: dict | None) -> object:
        payload = {
            'jsonrpc': '2.0', 'id': self._next_id, 'method': 'tools/call',
            'params': {'name': name, 'arguments': arguments or {}},
        }
        self._next_id += 1
        result = self._post(payload)
        if 'error' in result:
            err = result['error']
            msg = err.get('message') if isinstance(err, dict) else str(err)
            raise MCPError(f'{name} 调用失败：{msg}')
        inner = result.get('result') or {}
        if inner.get('isError'):
            raise MCPError(f'{name} 返回错误：{self._text_of(inner)[:300]}')
        text = self._text_of(inner)
        if not text:
            return None
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return text          # 不是 JSON 就原样返回

        # Tulpa 有些拒绝是「正常返回但内容里带 error」：isError 没置位，
        # 错误写在数据里。典型是 send_chat_message 缺 plan_id 时返回
        # {"error": ..., "error_code": "chat_rejected"}。
        #
        # 不检查这个的话，调用方会以为发成功了——实测就是这样：
        # 日志打「已发：在」，群里根本没这条，操作表里是
        # send_chat_message status=rejected。所以这里必须抛。
        if isinstance(data, dict) and data.get('error'):
            code = data.get('error_code') or ''
            raise MCPError(f'{name} 被拒绝（{code}）：{str(data["error"])[:200]}')
        return data

    @staticmethod
    def _text_of(inner: dict) -> str:
        content = inner.get('content') or []
        if not isinstance(content, list):
            return ''
        parts = []
        for c in content:
            if isinstance(c, dict) and c.get('type') == 'text':
                parts.append(str(c.get('text') or ''))
        return ''.join(parts)

    # ------------------------------------------------------------------
    # 便捷方法
    # ------------------------------------------------------------------
    def check(self) -> dict:
        """连通性自检。能拿到工具列表就算通了。"""
        self.initialize()
        tools = self.list_tools()
        need = {'list_chat_groups', 'wait_chat_messages', 'send_chat_message'}
        missing = need - set(tools)
        return dict(ok=not missing, tools=len(tools), missing=sorted(missing))

    # ---- 聊天会话 ----
    def start_session(self, conversation_id: str, persona: str,
                      *, participation: str = 'natural',
                      idempotency_key: str = '') -> dict:
        """开一个持续聊天会话。

        几个坑（都是实测出来的）：
          - 必须指定 persona_preset，不指定 Tulpa 直接拒（chat_rejected）
          - 返回的 session_id **不在顶层**，藏在 next_call.arguments 里
          - 返回体很大（chat_prompt / instructions / input_batch），
            上层通常只需要 session_id 和 first input_batch
        """
        args = {
            'conversation_id': conversation_id,
            'persona_preset': persona,
            'participation': participation,
            'idempotency_key': idempotency_key or f'start-{conversation_id}-{_stamp()}',
        }
        result = self.call('start_chat_session', args, timeout=90)
        if not isinstance(result, dict):
            raise MCPError(f'start_chat_session 返回了意外内容：{str(result)[:200]}')
        result = dict(result)
        result['session_id'] = extract_session_id(result)
        if not result['session_id']:
            raise MCPError('start_chat_session 没返回 session_id，无法继续。')
        return result

    def wait(self, session_id: str, *, timeout_seconds: int = 150,
             acknowledge_through_id: int | None = None,
             known_prompt_version: str = '',
             persona_turns: int | None = None,
             affinity_turns: int | None = None) -> dict:
        """阻塞等新消息。

        会一直挂到有新消息、或超时、或 Tulpa 主动返回。
        上层应该把它当「sleep + 拿消息」用，不要在外面再套一个 sleep。
        """
        args: dict = {'session_id': session_id,
                      'timeout_seconds': max(1, min(180, int(timeout_seconds)))}
        if acknowledge_through_id is not None:
            args['acknowledge_through_id'] = acknowledge_through_id
        if known_prompt_version:
            args['known_prompt_version'] = known_prompt_version
        # 心跳计数原样回传，Tulpa 靠它决定要不要重发人格和规则
        if persona_turns is not None:
            args['persona_turns'] = persona_turns
        if affinity_turns is not None:
            args['affinity_turns'] = affinity_turns
        return self.call('wait_chat_messages', args,
                         timeout=float(args['timeout_seconds']) + 30) or {}

    def stop_session(self, session_id: str) -> None:
        try:
            self.call('stop_chat_session', {'session_id': session_id})
        except MCPError:
            pass          # 停不下来不该让程序崩，Tulpa 那边会自己超时


def extract_session_id(result: dict) -> str:
    """从 start_chat_session 的返回里把 session_id 挖出来。

    实测它藏在 next_call.arguments.session_id。
    不同版本可能改位置，所以按几处依次找，别写死一个位置。
    """
    if not isinstance(result, dict):
        return ''
    direct = result.get('session_id')
    if isinstance(direct, str) and direct:
        return direct
    nxt = result.get('next_call') or {}
    if isinstance(nxt, dict):
        val = (nxt.get('arguments') or {}).get('session_id')
        if isinstance(val, str) and val:
            return val
    sess = result.get('session') or {}
    if isinstance(sess, dict):
        val = sess.get('id') or sess.get('session_id')
        if isinstance(val, str) and val:
            return val
    ctx = result.get('context') or {}
    if isinstance(ctx, dict):
        val = ctx.get('session_id')
        if isinstance(val, str) and val:
            return val
    return ''


def message_text(msg: dict) -> str:
    """取一条消息的正文。

    实测 Tulpa 给的字段叫 content，不是 text。
    但不同版本/不同来源可能不一样，所以按优先级都试一遍：
      content → text → message_text → 从 segments 拼
    """
    if not isinstance(msg, dict):
        return ''
    for key in ('content', 'text', 'message_text'):
        val = msg.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    segs = msg.get('segments')
    if isinstance(segs, list):
        parts = []
        for seg in segs:
            if not isinstance(seg, dict):
                continue
            kind = seg.get('type')
            data = seg.get('data') or {}
            if kind == 'text':
                parts.append(str(data.get('text') or ''))
            elif kind == 'at':
                parts.append(f"@{data.get('qq', '')}")
            elif kind == 'image':
                parts.append('[图片]')
            elif kind == 'face':
                parts.append('[表情]')
            elif kind == 'record':
                parts.append('[语音]')
        return ''.join(parts).strip()
    return ''


def message_sender(msg: dict) -> str:
    """取发送者显示名。"""
    if not isinstance(msg, dict):
        return '?'
    who = msg.get('sender')
    if isinstance(who, dict):
        name = who.get('card') or who.get('nickname') or who.get('name')
        if name:
            return str(name)
    elif isinstance(who, str) and who:
        return who
    return str(msg.get('sender_id') or '?')


def _stamp() -> str:
    import time
    return f'{int(time.time() * 1000)}'
