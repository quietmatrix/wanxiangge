# -*- coding: utf-8 -*-
"""群管理插件：业务逻辑在 admin_service.py。"""

from admin_service import AdminService


class Plugin:
    def on_load(self, ctx):
        self.ctx = ctx
        self.runner = ctx.get_service('runner')
        self.service = AdminService(self.runner)
        ctx.provide_service('group-admin', self.service)
        ctx.register_action('status', self.status, permission='read')
        ctx.register_action('admin_tool', self.admin_tool,
                            permission='manage', confirm=True)
        ctx.register_action('console_tool', self.console_tool,
                            permission='manage', confirm=True)
        ctx.register_tool('plugin_group_admin', self.admin_tool,
                          description='调用群管理工具',
                          parameters={'type': 'object', 'properties': {
                              'name': {'type': 'string'},
                              'args': {'type': 'object'}},
                              'required': ['name']})

    def status(self):
        return {'plugin': 'group-admin', 'ok': True,
                'message': '群管理插件已加载'}

    def admin_tool(self, name='', args=None):
        if self.runner is None:
            return 'runner 未运行，无法执行群管理工具'
        self.ctx.require_permission('manage')
        return self.service.admin_tool(str(name), dict(args or {}))

    def console_tool(self, name='', args=None):
        if self.runner is None:
            return 'runner 未运行，无法执行控制台管理工具'
        self.ctx.require_permission('manage')
        return self.service.console_tool(str(name), dict(args or {}))
