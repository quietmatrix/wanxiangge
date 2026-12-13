# -*- coding: utf-8 -*-
"""系统级插件：插件管理页面。

页面脚本通过限定的 Host API 调用本插件的 action，action 再操作 ctx.loader。
系统插件由 loader 强制加载，不能禁用/卸载。
"""

from __future__ import annotations

import json
from pathlib import Path


def _runtime(loader) -> dict:
    path = loader.data_dir / 'plugins' / 'plugin-runtime.json'
    try:
        return json.loads(path.read_text('utf-8-sig'))
    except Exception:
        return {}


class Plugin:
    def on_load(self, ctx):
        self.ctx = ctx
        ctx.register_action('list', self.list_plugins, permission='read')
        ctx.register_action('install', self.install, permission='manage')
        ctx.register_action('uninstall', self.uninstall, permission='manage')
        ctx.register_action('set_enabled', self.set_enabled, permission='manage')
        ctx.register_action('reload', self.reload, permission='manage')
        ctx.register_action('reload_all', self.reload_all, permission='manage')
        ctx.register_action('save_config', self.save_config, permission='manage')
        ctx.register_action('grant', self.grant, permission='manage')
        ctx.register_action('revoke', self.revoke, permission='manage')
        ctx.register_action('logs', self.logs, permission='read')

    def _load(self):
        loader = self.ctx.loader
        loader.load_all()
        return loader

    def list_plugins(self):
        loader = self._load()
        return {'plugins': loader.all_info(),
                'runtime': _runtime(loader),
                'system_plugin': 'system-plugin-manager'}

    def install(self, source='', replace=False):
        loader = self._load()
        manifest = loader.install_plugin(source, replace=bool(replace))
        loader.load_all()
        return {'id': manifest.id, 'plugins': loader.all_info()}

    def uninstall(self, plugin_id=''):
        loader = self._load()
        loader.uninstall_plugin(str(plugin_id))
        return {'plugins': loader.all_info()}

    def set_enabled(self, plugin_id='', enabled=True):
        loader = self._load()
        loader.set_enabled(str(plugin_id), bool(enabled))
        return {'plugins': loader.all_info()}

    def reload(self, plugin_id=''):
        loader = self._load()
        loader.reload(str(plugin_id))
        return {'plugins': loader.all_info()}

    def reload_all(self):
        loader = self._load()
        loader.reload_all()
        return {'plugins': loader.all_info()}

    def save_config(self, plugin_id='', config=None):
        loader = self._load()
        loader.save_config(str(plugin_id), dict(config or {}))
        return {'plugins': loader.all_info()}

    def grant(self, plugin_id='', scope='', expires=0):
        loader = self._load()
        loader.grant_permission(str(plugin_id), str(scope), int(expires or 0))
        return {'plugins': loader.all_info()}

    def revoke(self, plugin_id='', scope=''):
        loader = self._load()
        loader.revoke_permission(str(plugin_id), str(scope))
        return {'plugins': loader.all_info()}

    def logs(self, plugin_id=None, limit=100):
        loader = self._load()
        return {'logs': loader.audit_log(plugin_id, int(limit or 100))}
