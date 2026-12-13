# -*- coding: utf-8 -*-
"""声明式模型调用系统。

声明格式（plugin.config）：

    {
      "calls": {
        "summarize": {
          "system": "你是总结助手",
          "prompt": "总结：{input}",
          "temperature": 0.2
        }
      }
    }

其他插件可以通过 service ``declarative-model`` 调用：

    ctx.get_service('declarative-model').call('summarize', text)
"""

from __future__ import annotations


class DeclarativeModelService:
    def __init__(self, plugin=None):
        self.plugin = plugin

    def declarations(self) -> dict:
        cfg = getattr(self.plugin, 'config', {}) or {}
        calls = cfg.get('calls') or {}
        return dict(calls) if isinstance(calls, dict) else {}

    def names(self) -> list[str]:
        return sorted(self.declarations())

    def _render(self, template: str, text: str) -> str:
        template = str(template or '')
        if '{input}' in template:
            return template.replace('{input}', str(text))
        return template + ('\n\n' + str(text) if text else '')

    def call(self, name: str, text: str = '') -> str:
        decl = self.declarations().get(str(name))
        if not isinstance(decl, dict):
            raise ValueError(f'没有声明模型调用：{name}')
        runner = self.plugin.runner if self.plugin is not None else None
        llm = getattr(runner, 'llm', None) if runner is not None else None
        if llm is None:
            raise RuntimeError('runner 未运行，无法调用模型')
        system = self._render(decl.get('system') or '', '')
        prompt = self._render(decl.get('prompt') or '{input}', text)
        messages = []
        if system:
            messages.append({'role': 'system', 'content': system})
        messages.append({'role': 'user', 'content': prompt})
        return llm.chat(messages, timeout=90)
