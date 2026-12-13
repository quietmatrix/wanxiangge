# -*- coding: utf-8 -*-
"""模型调用 —— 支持多轮工具调用。

为什么单独一层
--------------
要和 MCP 配合，模型得能「调工具 → 看结果 → 再决定」。
普通的一次问答做不到这个，必须走 OpenAI 的 tool_calls 协议：

    ① 发请求，带 tools 定义
    ② 模型回 tool_calls（要调哪个、参数是什么）
    ③ 程序执行，把结果以 role="tool" 塞回对话
    ④ 带着完整历史再发一次
    ⑤ 直到模型不再要工具，给出最终文本

这里的循环就是干这个的。轮次有上限，防止模型陷进死循环。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request


class LLMError(RuntimeError):
    """模型调用出错。消息写成能直接给人看的。"""


# 推理强度。off = 现在的行为（关思考）；其余是 DeepSeek 的 reasoning_effort。
REASONING_LEVELS = ('off', 'low', 'medium', 'high')

# 开推理时输出上限要抬。推理 token 也算在 max_tokens 里：
# 实测 400 上限下难题推理到 454 tokens，回答是空的（finish_reason=length）。
REASONING_EXTRA_TOKENS = 1500


def normalize_effort(value: str) -> str:
    """把配置里的值归一成四种之一，认不出来按 off 处理。"""
    v = (value or '').strip().lower()
    return v if v in REASONING_LEVELS else 'off'


class LLM:
    def __init__(self, api_key: str, api_base: str, model: str,
                 max_tokens: int = 400, temperature: float = 0.9,
                 timeout: float = 90, reasoning_effort: str = 'off',
                 web: bool = False, web_search: bool = True,
                 web_read: bool = True):
        self.api_key = (api_key or '').strip()
        self.api_base = (api_base or 'https://api.deepseek.com/v1').rstrip('/')
        self.model = model or 'deepseek-chat'
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.timeout = timeout
        self.reasoning_effort = normalize_effort(reasoning_effort)
        # 服务端联网工具：deepseek_web_search / deepseek_read_url。
        # 由服务方执行，我们只声明、不发请求；结果作为上下文计费。
        self.web = bool(web)
        self.web_search = bool(web_search)
        self.web_read = bool(web_read)
        # 最近一次调用用了多少推理字符 / 联网了几次（日志用）；
        # 以及有没有因为接口不认 reasoning_effort 而退回。
        self.last_reasoning_chars = 0
        self.last_web_calls = 0
        self.last_citations = 0
        self.fallback_used = False

    def _server_tools(self) -> list[dict]:
        if not self.web:
            return []
        out = []
        if self.web_search:
            out.append({'type': 'deepseek_web_search',
                        'name': 'deepseek_web_search'})
        if self.web_read:
            out.append({'type': 'deepseek_read_url',
                        'name': 'deepseek_read_url'})
        return out

    # ------------------------------------------------------------------
    # 底层
    # ------------------------------------------------------------------
    def _build_payload(self, payload: dict, *, use_reasoning: bool) -> dict:
        """拼请求体。推理强度在这里生效。

        off：DeepSeek 官方接口显式关思考（现状，省 token、更像人话）。
        开：传 reasoning_effort，并且把 max_tokens 加上推理额度；
            **不再发 thinking: disabled**，两个一起发会互相抵消。
        """
        out = dict(payload)
        if use_reasoning:
            out['reasoning_effort'] = self.reasoning_effort
            try:
                out['max_tokens'] = int(out.get('max_tokens')
                                        or self.max_tokens) + REASONING_EXTRA_TOKENS
            except (TypeError, ValueError):
                out['max_tokens'] = self.max_tokens + REASONING_EXTRA_TOKENS
        elif 'deepseek.com' in self.api_base:
            out['thinking'] = {'type': 'disabled'}
        return out

    def _post(self, payload: dict, timeout: float | None = None) -> dict:
        if not self.api_key:
            raise LLMError('没填模型 API Key')
        self.fallback_used = False
        if self.reasoning_effort != 'off':
            try:
                return self._request(payload, timeout, use_reasoning=True)
            except LLMError as exc:
                # 有的 OpenAI 兼容接口不认 reasoning_effort，会直接 400。
                # 退回不开推理再试一次，别让整条回复因此失败。
                if 'HTTP 400' not in str(exc):
                    raise
                self.fallback_used = True
                return self._request(payload, timeout, use_reasoning=False)
        return self._request(payload, timeout, use_reasoning=False)

    def _request(self, payload: dict, timeout: float | None,
                 *, use_reasoning: bool) -> dict:
        body = json.dumps(self._build_payload(payload, use_reasoning=use_reasoning),
                          ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(
            f'{self.api_base}/chat/completions', data=body, method='POST',
            headers={'Authorization': f'Bearer {self.api_key}',
                     'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            detail = ''
            try:
                detail = exc.read().decode('utf-8', 'replace')[:200]
            except Exception:
                pass
            if exc.code == 401:
                raise LLMError('模型认证失败：API Key 不对。') from None
            if exc.code == 402:
                raise LLMError('模型账户余额不足。') from None
            if exc.code == 429:
                raise LLMError('模型限流了，稍等一下。') from None
            raise LLMError(f'模型返回 HTTP {exc.code}：{detail}') from None
        except urllib.error.URLError as exc:
            raise LLMError(f'连不上模型接口：{exc.reason}') from None

    def _note_web(self, msg: dict) -> None:
        """统计这一次走了几次服务端联网（搜索/读链接）。"""
        calls = msg.get('server_tool_calls') or []
        if isinstance(calls, list):
            self.last_web_calls += len([c for c in calls if isinstance(c, dict)])
        ann = msg.get('annotations') or []
        if isinstance(ann, list):
            self.last_citations += len(ann)

    @staticmethod
    def _first_message(data: dict) -> dict:
        try:
            return data['choices'][0]['message'] or {}
        except (KeyError, IndexError, TypeError):
            raise LLMError('模型返回格式不符合预期') from None

    # ------------------------------------------------------------------
    # 单轮（不带工具）
    # ------------------------------------------------------------------
    def chat(self, messages: list[dict], *, timeout: float | None = None) -> str:
        payload = dict(model=self.model, messages=messages,
                       max_tokens=self.max_tokens,
                       temperature=self.temperature, stream=False)
        server = self._server_tools()
        if server:
            payload['tools']: list = list(server)
        data = self._post(payload, timeout=timeout)
        msg = self._first_message(data)
        self.last_reasoning_chars = len(msg.get('reasoning_content') or '')
        self._note_web(msg)
        return (msg.get('content') or '').strip()

    # ------------------------------------------------------------------
    # 多轮工具调用
    # ------------------------------------------------------------------
    def chat_with_tools(self, messages: list[dict], tools: list[dict],
                        runner, *, max_rounds: int = 6,
                        on_tool=None, timeout: float | None = None) -> dict:
        """跑完整个工具调用循环，返回最终结果。

        参数
        ----
        messages  初始对话（system + user）
        tools     OpenAI 格式的工具定义列表
        runner    runner(name, arguments) -> 结果字符串
                  执行工具的回调，由调用方提供（它才知道工具怎么执行）
        max_rounds 最多循环几轮，防止模型无限调工具
        on_tool   可选回调 (name, args, result)，用来记日志

        返回
        ----
        dict(
            answer=str,          最终文本（可能为空）
            rounds=int,          实际循环了几轮
            calls=[{name, arguments, result}],   每次工具调用
            messages=list,       完整对话历史（含工具消息）
            exhausted=bool,      是否用完轮次还没收口
        )
        """
        convo = list(messages)
        calls: list[dict] = []
        answer = ''
        rounds = 0
        self.last_reasoning_chars = 0

        all_tools = list(tools or []) + self._server_tools()
        self.last_web_calls = 0
        self.last_citations = 0
        payload_base = dict(model=self.model, tools=all_tools,
                            max_tokens=self.max_tokens,
                            temperature=self.temperature, stream=False)

        for _ in range(max(1, max_rounds)):
            rounds += 1
            payload = dict(payload_base, messages=convo)
            data = self._post(payload, timeout=timeout)
            msg = self._first_message(data)
            reasoning = len(msg.get('reasoning_content') or '')
            self.last_reasoning_chars += reasoning
            self._note_web(msg)
            tool_calls = msg.get('tool_calls') or []

            if not tool_calls:
                answer = (msg.get('content') or '').strip()
                return dict(answer=answer, rounds=rounds, calls=calls,
                            messages=convo, exhausted=False,
                            reasoning=self.last_reasoning_chars,
                            fallback=self.fallback_used,
                            web_calls=self.last_web_calls,
                            citations=self.last_citations)

            # 模型要调工具：把这条 assistant 消息（含 tool_calls）放回历史。
            # 联网工具的结果要原样带回（server_tool_calls / annotations），
            # 否则下一轮读过的网页就丢了——官方文档明确要求 pass back unchanged。
            back = dict(role='assistant',
                        content=msg.get('content') or '',
                        tool_calls=tool_calls)
            for k in ('server_tool_calls', 'annotations'):
                if msg.get(k):
                    back[k] = msg[k]
            convo.append(back)

            for call in tool_calls:
                fn = call.get('function') or {}
                name = fn.get('name') or ''
                raw_args = fn.get('arguments') or '{}'
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    args = {}
                if not isinstance(args, dict):
                    args = {}

                try:
                    result = runner(name, args)
                except Exception as exc:
                    result = f'工具执行失败：{type(exc).__name__}: {exc}'
                if not isinstance(result, str):
                    result = json.dumps(result, ensure_ascii=False)

                calls.append(dict(name=name, arguments=args, result=result))
                if on_tool:
                    try:
                        on_tool(name, args, result)
                    except Exception:
                        pass

                convo.append(dict(role='tool',
                                  tool_call_id=call.get('id') or '',
                                  content=result))

        # 轮次用完还在调工具：裸发一次不带 tools 的，逼它给句话
        try:
            data = self._post(dict(model=self.model, messages=convo,
                                   max_tokens=self.max_tokens,
                                   temperature=self.temperature,
                                   stream=False), timeout=timeout)
            answer = (self._first_message(data).get('content') or '').strip()
        except LLMError:
            answer = ''
        return dict(answer=answer, rounds=rounds, calls=calls,
                    messages=convo, exhausted=True,
                    reasoning=self.last_reasoning_chars,
                    fallback=self.fallback_used,
                    web_calls=self.last_web_calls,
                    citations=self.last_citations)


# ---------------------------------------------------------------------------
# 工具定义辅助
# ---------------------------------------------------------------------------

def tool(name: str, description: str, properties: dict | None = None,
         required: list[str] | None = None) -> dict:
    """按 OpenAI 的格式拼一个工具定义。"""
    params: dict = {'type': 'object', 'properties': properties or {}}
    if required:
        params['required'] = required
    return dict(type='function',
                function=dict(name=name, description=description,
                              parameters=params))
