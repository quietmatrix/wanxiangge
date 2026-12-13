# -*- coding: utf-8 -*-
"""控制台对话服务：上下文 + 模型回复。"""

from __future__ import annotations

import json

from console_context import AdminConsoleContext, ConsoleChatContext


class ConsoleChatService:
    def __init__(self, data_dir, log=None):
        self.admin_ctx = AdminConsoleContext(data_dir)
        self.chat_ctx = ConsoleChatContext(data_dir)
        self.log = log or (lambda *_a, **_k: None)

    def chat_reply(self, worker, text: str, owner: str = '') -> str:
        """控制台聊天窗口：独立上下文、模型生成回复、不涉及 QQ 发送。"""
        from wanxiangge.runner import (LLMError, build_console_messages,
                                       build_console_tools)
        text = (text or '').strip()
        if not text:
            return ''
        worker._ensure_client()
        recent = self.chat_ctx.render(30, drop_last=True)
        self.chat_ctx.append('admin', owner, text)
        msgs = build_console_messages(
            worker.persona_text, worker.agents_text, text, recent_text=recent)
        worker.log('>>> 控制台对话，调用模型')
        try:
            result = worker.ins_llm.chat_with_tools(
                msgs, list(worker._tools) + build_console_tools(),
                lambda n, a: worker._exec_chat_tool(n, a),
                max_rounds=6,
                on_tool=lambda n, a, r: worker.log(
                    f'    工具：{n}({json.dumps(a, ensure_ascii=False)[:60]})'))
        except LLMError as exc:
            reply = f'模型调用失败：{exc}'
            self.chat_ctx.append('instance', '控制台', reply)
            return reply
        reply = (result.get('answer') or '').strip() or '（模型没有返回内容）'
        self.chat_ctx.append('instance', '控制台', reply)
        extra = (f'，推理 {result["reasoning"]} 字'
                 if result.get('reasoning') else '')
        worker.log(f'  模型 {result["rounds"]} 轮 / {len(result["calls"])} 次工具{extra}')
        return reply

