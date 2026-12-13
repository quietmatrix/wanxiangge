# -*- coding: utf-8 -*-
"""知识库插件：业务逻辑在 service.py。"""

from ship_search_service import search_text


class Plugin:
    def on_load(self, ctx):
        self.ctx = ctx
        ctx.register_action('status', self.status, permission='read')
        ctx.register_tool('plugin_knowledge_search', self.search,
                          description='检索舰船知识库',
                          parameters={'type': 'object', 'properties': {
                              'query': {'type': 'string'},
                              'limit': {'type': 'integer'}},
                              'required': ['query']})

    def _knowledge_dir(self):
        cfg = self.ctx.get_service('config')
        if cfg is None:
            return None
        try:
            return cfg.knowledge_dir()
        except Exception:
            return None

    def status(self):
        return {'plugin': 'knowledge', 'ok': True,
                'message': '知识库插件已加载'}

    def search(self, query='', limit=12):
        self.ctx.require_permission('files')
        kdir = self._knowledge_dir()
        if kdir is None:
            return 'runner 未运行，无法读取知识库'
        if not str(query).strip():
            return '查询词不能为空'
        try:
            return search_text(kdir, str(query), limit=int(limit or 12))
        except Exception as exc:
            return f'知识库检索失败：{exc}'
