# -*- coding: utf-8 -*-
"""图片理解插件：图片收集逻辑在 vision_service.py。"""

from vision_service import VisionService


class Plugin:
    def on_load(self, ctx):
        self.ctx = ctx
        self.runner = ctx.get_service('runner')
        self.service = VisionService(self.runner)
        ctx.provide_service('vision', self.service)
        ctx.register_action('status', self.status, permission='read')
        ctx.register_action('collect', self.collect, permission='read')
        ctx.register_tool('plugin_vision_status', self.status,
                          description='查看图片理解配置')
        ctx.register_tool('plugin_vision_collect', self.collect,
                          description='从本批消息收集图片像素',
                          parameters={'type': 'object', 'properties': {
                              'messages': {'type': 'array'},
                              'limit': {'type': 'integer'}}})

    def status(self):
        cfg = self.ctx.get_service('config')
        return {'plugin': 'vision', 'ok': True,
                'vision': str(getattr(cfg, 'vision', 'unknown'))}

    def collect(self, messages=None, limit=2):
        if self.runner is None:
            return []
        return self.service.collect(list(messages or []),
                                    int(limit or 2))
