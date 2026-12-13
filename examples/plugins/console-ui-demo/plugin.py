# -*- coding: utf-8 -*-
"""控制台 UI 插件示例。

界面由 manifest 的 ui.panels 提供；ui.scripts 通过受限 Host API 交互。
"""


class Plugin:
    def on_load(self, ctx):
        ctx.register_action(
            'pong',
            lambda: 'pong from iframe',
            description='如果面板脚本调用，返回 pong',
            permission='read',
        )
        ctx.log('控制台 UI 插件已加载')

    def on_unload(self, ctx):
        ctx.log('控制台 UI 插件已卸载')
