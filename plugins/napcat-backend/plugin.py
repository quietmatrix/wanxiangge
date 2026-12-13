# -*- coding: utf-8 -*-
"""NapCat / OneBot 后端插件（系统级，优先加载）。"""

from backend_service import BackendService


class Plugin:
    def on_load(self, ctx):
        self.ctx = ctx
        self.runner = ctx.get_service('runner')
        self.cfg = ctx.get_service('config')
        self.service = BackendService(cfg=self.cfg, runner=self.runner)
        ctx.provide_service('napcat-backend', self.service)
        ctx.register_action('status', self.status, permission='read')
        ctx.register_action('endpoints', self.endpoints, permission='read')
        ctx.register_tool('plugin_napcat_status', self.status,
                          description='查看 OneBot/NapCat 后端状态')
        ctx.register_tool('plugin_napcat_endpoints', self.endpoints,
                          description='查看 OneBot HTTP/WS 端点')

    def status(self):
        return {'plugin': 'napcat-backend', **self.service.status()}

    def endpoints(self):
        return self.service.endpoints()
