# -*- coding: utf-8 -*-
"""插件状态与配置持久化。

文件位置::

    <实例>/data/plugins/plugin-state.json

结构::

    {
      "version": 1,
      "plugins": {
        "example-hello": {
          "enabled": true,
          "config": {"prefix": "你好"}
        }
      }
    }

只保存与 manifest 不同的覆盖项；manifest 仍然是默认值来源。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path


class PluginStateError(Exception):
    pass


class PluginStateStore:
    def __init__(self, data_dir: Path | str):
        self.path = Path(data_dir) / 'plugins' / 'plugin-state.json'

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text('utf-8-sig'))
        except (OSError, ValueError):
            return {'version': 1, 'plugins': {}}
        if not isinstance(data, dict):
            return {'version': 1, 'plugins': {}}
        plugins = data.get('plugins')
        if not isinstance(plugins, dict):
            data['plugins'] = {}
        data.setdefault('version', 1)
        return data

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + '.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       'utf-8')
        os.replace(tmp, self.path)

    def all(self) -> dict:
        return self._read()

    def get(self, plugin_id: str) -> dict:
        row = self._read().get('plugins', {}).get(plugin_id)
        return dict(row) if isinstance(row, dict) else {}

    def set_enabled(self, plugin_id: str, enabled: bool) -> None:
        if not isinstance(enabled, bool):
            raise PluginStateError('enabled 必须是布尔值')
        data = self._read()
        row = data.setdefault('plugins', {}).setdefault(plugin_id, {})
        row['enabled'] = enabled
        row['updated'] = int(time.time())
        self._write(data)

    def set_config(self, plugin_id: str, config: dict) -> None:
        if not isinstance(config, dict):
            raise PluginStateError('config 必须是 JSON 对象')
        try:
            json.dumps(config, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise PluginStateError(f'config 不能序列化：{exc}') from exc
        data = self._read()
        row = data.setdefault('plugins', {}).setdefault(plugin_id, {})
        row['config'] = dict(config)
        row['updated'] = int(time.time())
        self._write(data)

    def clear(self, plugin_id: str) -> None:
        data = self._read()
        data.get('plugins', {}).pop(plugin_id, None)
        self._write(data)


class PluginPermissionStore:
    """细粒度权限授权记录。

    文件::

        <实例>/data/plugins/plugin-permissions.json

    结构::

        {"version": 1, "plugins": {"id": {"send:group": {"granted": true}}}}
    """

    def __init__(self, data_dir: Path | str):
        self.path = Path(data_dir) / 'plugins' / 'plugin-permissions.json'

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text('utf-8-sig'))
        except (OSError, ValueError):
            return {'version': 1, 'plugins': {}}
        if not isinstance(data, dict):
            return {'version': 1, 'plugins': {}}
        data.setdefault('version', 1)
        if not isinstance(data.get('plugins'), dict):
            data['plugins'] = {}
        return data

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + '.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       'utf-8')
        os.replace(tmp, self.path)

    def all(self, plugin_id: str) -> dict:
        rows = self._read().get('plugins', {}).get(plugin_id)
        return dict(rows) if isinstance(rows, dict) else {}

    def grant(self, plugin_id: str, scope: str,
              expires: int = 0) -> None:
        scope = str(scope or '').strip()
        if not scope:
            raise PluginStateError('scope 不能为空')
        data = self._read()
        rows = data.setdefault('plugins', {}).setdefault(plugin_id, {})
        rows[scope] = {'granted': True, 'expires': int(expires or 0),
                       'updated': int(time.time())}
        self._write(data)

    def revoke(self, plugin_id: str, scope: str | None = None) -> None:
        data = self._read()
        plugins = data.get('plugins', {})
        if scope:
            plugins.get(plugin_id, {}).pop(str(scope), None)
        else:
            plugins.pop(plugin_id, None)
        self._write(data)

    def is_granted(self, plugin_id: str, scope: str) -> bool:
        row = self.all(plugin_id).get(str(scope))
        if not isinstance(row, dict) or not row.get('granted'):
            return False
        expires = int(row.get('expires') or 0)
        return not expires or expires > int(time.time())
