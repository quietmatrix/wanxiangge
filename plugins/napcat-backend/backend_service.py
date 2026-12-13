# -*- coding: utf-8 -*-
"""OneBot/NapCat 后端服务。

系统级插件优先加载，其他功能插件通过 requires 依赖它。
底层适配仍复用 wanxiangge.onebot_backends。
"""

from __future__ import annotations


class BackendService:
    def __init__(self, cfg=None, runner=None):
        self.cfg = cfg
        self.runner = runner

    def _module(self):
        from wanxiangge import onebot_backends
        return onebot_backends

    def endpoints(self) -> dict:
        if self.cfg is None:
            return {}
        return self._module().endpoints(self.cfg)

    def health(self) -> bool:
        if self.cfg is None:
            return False
        return bool(self._module().health(self.cfg))

    def backend_name(self) -> str:
        if self.cfg is None:
            return 'unavailable'
        return str(getattr(self.cfg, 'onebot_backend', 'unknown'))

    def backend(self):
        if self.cfg is None:
            return None
        return self._module().get_backend(self.cfg)

    def status(self) -> dict:
        return {
            'ok': self.cfg is not None,
            'backend': self.backend_name(),
            'endpoints': self.endpoints(),
            'healthy': self.health(),
        }
