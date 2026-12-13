# -*- coding: utf-8 -*-
"""群要求插件：业务逻辑在 service.py，不再依赖核心 requirements.py。"""

from requirement_service import RequirementService


class Plugin:
    def on_load(self, ctx):
        self.ctx = ctx
        cfg = ctx.get_service('config')
        base = cfg.base_dir() if cfg is not None else ctx.loader.data_dir.parent
        owners = (list(getattr(cfg, 'owners', []) or [])
                  if cfg is not None else [])
        self.service = RequirementService(
            base, owner=ctx.account, owners=owners, log=ctx.log)
        # runner 通过这个服务注入群要求、写要求
        ctx.provide_service('group-requirements', self.service)
        ctx.register_action('status', self.status, permission='read')
        ctx.register_action('get', self.get, permission='read')
        ctx.register_action('set', self.set_req, permission='manage',
                            confirm=True)
        ctx.register_action('clear', self.clear, permission='manage',
                            confirm=True)
        ctx.register_tool('plugin_group_requirement_get', self.get_req,
                          description='读取当前群要求',
                          parameters={'type': 'object', 'properties': {
                              'group': {'type': 'string', 'description': '群号'}},
                              'required': ['group']})
        ctx.register_tool('plugin_group_requirement_set', self.set_req,
                          description='设置当前群要求',
                          parameters={'type': 'object', 'properties': {
                              'group': {'type': 'string'},
                              'text': {'type': 'string'}},
                              'required': ['group', 'text']})
        ctx.register_tool('plugin_group_requirement_clear', self.clear,
                          description='清除当前群要求',
                          parameters={'type': 'object', 'properties': {
                              'group': {'type': 'string'}},
                              'required': ['group']})

    def status(self):
        return {'plugin': 'group-requirement', 'ok': True,
                'message': '群要求插件已加载'}

    def get_req(self, group=''):
        if not group:
            return '缺少群号'
        text, owner, _ = self.service.load(str(group))
        return text or '（当前群没有要求）'

    def get(self, group=''):
        if not group:
            return {'ok': False, 'msg': '缺少群号'}
        return {'ok': True, **self.service.info(str(group))}

    def set_req(self, group='', text=''):
        self.ctx.require_permission('manage')
        if not group:
            return '缺少群号'
        self.service.save(str(group), str(text), owner=self.ctx.account)
        return '群要求已保存'

    def clear(self, group=''):
        self.ctx.require_permission('manage')
        if not group:
            return '缺少群号'
        return '已清除' if self.service.clear(str(group)) else '没有可清除的要求'
