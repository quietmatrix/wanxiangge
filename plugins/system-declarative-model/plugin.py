# -*- coding: utf-8 -*-
"""系统级插件：声明式模型调用系统。"""

from model_service import DeclarativeModelService


class Plugin:
    def on_load(self, ctx):
        self.ctx = ctx
        self.runner = ctx.get_service('runner')
        self.config = dict(ctx.config or {})
        self.service = DeclarativeModelService(self)
        ctx.provide_service('declarative-model', self.service)
        ctx.register_action('list', self.list_calls, permission='read')
        ctx.register_action('call', self.call, permission='network')
        ctx.register_tool(
            'plugin_model_call', self.call,
            description='按声明的模型调用模板执行一次模型调用',
            parameters={'type': 'object', 'properties': {
                'name': {'type': 'string', 'description': '声明名'},
                'input': {'type': 'string', 'description': '输入文本'},
            }, 'required': ['name', 'input']})

    def list_calls(self):
        return {'calls': self.service.names(),
                'declarations': self.service.declarations()}

    def call(self, name='', input=''):
        self.ctx.require_permission('network')
        if not str(name).strip():
            return '缺少调用名'
        try:
            return self.service.call(str(name), str(input))
        except Exception as exc:
            return f'模型调用失败：{exc}'
