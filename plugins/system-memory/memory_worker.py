# -*- coding: utf-8 -*-
"""记忆调度：日记、空闲做梦、控制台命令。"""

from __future__ import annotations

import threading
import time


class MemoryWorker:
    def __init__(self, service, config: dict | None = None, log=None,
                 interval: int = 20):
        self.service = service
        self.config = dict(config or {})
        self.log = log or (lambda *_a, **_k: None)
        self.interval = max(5, int(interval or 20))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name='memory-worker')
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None

    def notify(self) -> None:
        state = self.service.store.state()
        state['last_activity'] = int(time.time())
        self.service.store.save_state(state)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:
                self.log(f'[记忆] 后台任务失败：{type(exc).__name__}: {exc}')
            self._stop.wait(self.interval)

    def tick(self, now: float | None = None) -> None:
        now = float(now or time.time())
        for cmd in self.service.store.consume_commands():
            self._handle_command(cmd, now)
        if self.config.get('diary_enabled', True):
            self._maybe_diary(now)
        if self.config.get('dream_enabled', True):
            self._maybe_dream(now)

    def _handle_command(self, cmd: dict, now: float) -> None:
        kind = str(cmd.get('cmd') or '')
        if kind == 'diary':
            self.log('[记忆] 手动写日记')
            self.service.write_diary(str(cmd.get('date') or ''),
                                     force=bool(cmd.get('force')))
        elif kind == 'dream':
            self.log('[记忆] 手动做梦')
            self.service.dream(force=True)
        elif kind == 'reindex':
            self.log('[记忆] 收到重建索引请求（当前版本无需重建）')

    def _maybe_diary(self, now: float) -> None:
        tm = str(self.config.get('diary_time') or '03:30')
        try:
            hh, mm = [int(x) for x in tm.split(':', 1)]
        except (TypeError, ValueError):
            hh, mm = 3, 30
        local = time.localtime(now)
        due = local.tm_hour > hh or (local.tm_hour == hh and local.tm_min >= mm)
        if not due:
            return
        yesterday = time.strftime('%Y-%m-%d',
                                  time.localtime(now - 86400))
        state = self.service.store.state()
        if state.get('last_diary') == yesterday:
            return
        self.service.write_diary(yesterday)

    def _maybe_dream(self, now: float) -> None:
        idle = float(self.config.get('dream_idle_minutes') or 45) * 60
        state = self.service.store.state()
        last_activity = float(state.get('last_activity') or 0)
        if last_activity and now - last_activity < idle:
            return
        self.service.dream()
