# -*- coding: utf-8 -*-
"""系统级插件：记忆系统。"""

from memory_service import MemoryService
from memory_worker import MemoryWorker
from memory_import import import_local_context
from wanxiangge.context import ContextError, LocalContext, make_source


class Plugin:
    def on_load(self, ctx):
        self.ctx = ctx
        cfg = ctx.get_service('config')
        runner = ctx.get_service('runner')
        data_dir = (cfg.data_dir() if cfg is not None
                    else ctx.loader.data_dir)
        account = getattr(cfg, 'account', '') or ctx.account
        source = None
        try:
            if cfg is not None:
                source = make_source(
                    getattr(cfg, 'context_source', 'local'),
                    client=getattr(runner, 'client', None) if runner else None,
                    data_dir=data_dir, account=account, log=ctx.log)
        except ContextError as exc:
            ctx.log(f'记忆系统使用本地原始上下文：{exc}')
        if source is None:
            source = LocalContext(data_dir, account=account, log=ctx.log)

        self.service = MemoryService(
            data_dir, account=account, context_source=source,
            log=ctx.log, config=dict(ctx.config or {}))
        self.service.runner = runner
        ctx.provide_service('memory', self.service)
        ctx.register_action('status', self.status, permission='read')
        ctx.register_action('stats', self.stats, permission='read')
        ctx.register_action('raw', self.raw, permission='read')
        ctx.register_action('search', self.search, permission='read')
        ctx.register_action('recall', self.recall, permission='read')
        ctx.register_action('diary_days', self.diary_days, permission='read')
        ctx.register_action('read_diary', self.read_diary, permission='read')
        ctx.register_action('dreams', self.dreams, permission='read')
        ctx.register_action('request_diary', self.request_diary,
                            permission='read')
        ctx.register_action('request_dream', self.request_dream,
                            permission='read')
        ctx.register_action('import_context', self.import_context,
                            permission='read')
        ctx.register_tool('memory_read_raw', self.raw,
                          description='读取真实聊天原文',
                          parameters={'type': 'object', 'properties': {
                              'conversation_id': {'type': 'string'},
                              'date': {'type': 'string'},
                              'query': {'type': 'string'},
                              'limit': {'type': 'integer'}}})
        ctx.register_tool('memory_search', self.search,
                          description='搜索事件记忆',
                          parameters={'type': 'object', 'properties': {
                              'query': {'type': 'string'},
                              'conversation_id': {'type': 'string'},
                              'limit': {'type': 'integer'}}})
        ctx.register_tool('memory_recall', self.recall,
                          description='读取和当前话题相关的记忆',
                          parameters={'type': 'object', 'properties': {
                              'query': {'type': 'string'},
                              'conversation_id': {'type': 'string'}}})
        if runner is not None:
            self.worker = MemoryWorker(
                self.service, config=dict(ctx.config or {}), log=ctx.log)
            self.worker.start()
            runner.memory = self.service
            runner.memory_worker = self.worker
        else:
            self.worker = None

    def on_unload(self, ctx):
        worker = getattr(self, 'worker', None)
        if worker is not None:
            worker.stop()

    def status(self):
        return {'plugin': 'system-memory', 'ok': True,
                **self.service.stats()}

    def stats(self):
        return self.service.stats()

    def raw(self, conversation_id='', date='', query='', limit=50):
        rows = self.service.read_raw(str(conversation_id or ''),
                                     str(date or ''), str(query or ''),
                                     int(limit or 50))
        return {'messages': rows, 'count': len(rows)}

    def search(self, query='', conversation_id='', limit=10):
        rows = self.service.search_memory(str(query or ''),
                                          str(conversation_id or ''),
                                          int(limit or 10))
        return {'memories': rows, 'count': len(rows)}

    def recall(self, query='', conversation_id=''):
        return self.service.recall_section(str(query or ''),
                                           str(conversation_id or ''))

    def diary_days(self):
        return {'days': self.service.store.diary_days()}

    def read_diary(self, date=''):
        day = str(date or '')
        return {'date': day, 'body': self.service.store.diary(day)}

    def dreams(self):
        return {'dreams': self.service.store.dreams()}

    def request_diary(self, date='', force=False):
        self.service.store.push_command({
            'cmd': 'diary', 'date': str(date or ''),
            'force': bool(force)})
        return {'ok': True, 'queued': True}

    def request_dream(self):
        self.service.store.push_command({'cmd': 'dream'})
        return {'ok': True, 'queued': True}

    def import_context(self):
        cfg = self.ctx.get_service('config')
        data_dir = (cfg.data_dir() if cfg is not None
                    else self.ctx.loader.data_dir)
        account = getattr(cfg, 'account', '') or self.ctx.account
        return import_local_context(self.service, data_dir, account,
                                    log=self.ctx.log)
