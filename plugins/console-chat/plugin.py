# -*- coding: utf-8 -*-
"""控制台对话插件：上下文与对话服务在 chat_service.py。"""

from chat_service import ConsoleChatService


class Plugin:
    def on_load(self, ctx):
        self.ctx = ctx
        cfg = ctx.get_service('config')
        data_dir = cfg.data_dir() if cfg is not None else ctx.loader.data_dir
        self.service = ConsoleChatService(data_dir, log=ctx.log)
        ctx.provide_service('console-chat', self.service)
        ctx.register_action('status', self.status, permission='read')
        ctx.register_action('state', self.state, permission='read')
        ctx.register_action('clear', self.clear, permission='read')
        ctx.register_tool('plugin_console_chat_status', self.status,
                          description='查看控制台对话状态')

    def status(self):
        return {'plugin': 'console-chat', 'ok': True,
                'messages': len(self.service.chat_ctx.items(200))}

    def state(self, limit=100):
        return {'messages': self.service.chat_ctx.items(int(limit or 100))}

    def clear(self):
        self.service.chat_ctx.clear()
        return {'ok': True}
