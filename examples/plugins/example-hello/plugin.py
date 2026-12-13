# -*- coding: utf-8 -*-
"""最小示例插件。"""


class Plugin:
    def on_load(self, ctx):
        prefix = str(ctx.config.get('prefix') or '你好')

        def echo(value: str = '') -> str:
            return f'{prefix}，{value}' if value else prefix

        ctx.register_tool(
            'hello_echo',
            echo,
            description='示例工具：把输入拼到问候语后面',
            parameters={
                'type': 'object',
                'properties': {
                    'value': {'type': 'string', 'description': '要拼接的文字'}
                },
                'required': ['value'],
            },
        )
        ctx.register_command('hello', lambda: echo(), description='示例问候命令')
        ctx.register_action('ping', self.on_ping,
                            description='示例按钮动作', permission='read')
        ctx.log('示例插件已加载')

    def on_ping(self):
        return 'pong'

    def on_enable(self, ctx):
        ctx.log('示例插件已启用')

    def on_disable(self, ctx):
        ctx.log('示例插件已停用')

    def on_unload(self, ctx):
        ctx.log('示例插件已卸载')
