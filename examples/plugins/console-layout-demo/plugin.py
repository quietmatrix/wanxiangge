# -*- coding: utf-8 -*-
"""声明式布局示例插件。"""


class Plugin:
    def on_load(self, ctx):
        ctx.register_action(
            'layout_summary',
            lambda: '声明式布局操作已触发',
            description='声明式布局按钮动作',
            permission='read',
        )
        ctx.register_action(
            'guarded',
            lambda: '权限动作已执行',
            description='验证细粒度授权',
            permission='send',
            confirm=True,
        )

    def on_unload(self, ctx):
        pass
