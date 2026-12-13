# -*- coding: utf-8 -*-
"""管理员私聊 / 控制台指令的独立上下文。

管理员私聊不再混进普通好友私聊上下文，而是单独落在
`<实例>/data/控制台/管理员私聊.json`：

    [{"t":..., "direction":"admin", "sender":"170...", "text":"..."},
     {"t":..., "direction":"instance", "sender":"379...", "text":"..."}]

只保留最近 200 条，读写都用原子替换，避免 runner 和指令线程同时写坏。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

MAX_ITEMS = 200


class AdminConsoleContext:
    def __init__(self, data_dir: Path | str,
                 filename: str = '管理员私聊.json'):
        self.path = Path(data_dir) / '控制台' / filename

    def _read(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text('utf-8'))
        except (OSError, ValueError):
            return []
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []

    def items(self, limit: int = 100) -> list[dict]:
        return self._read()[-max(1, limit):]

    def clear(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass

    def append(self, direction: str, sender: str, text: str) -> None:
        text = (text or '').strip()
        if not text:
            return
        rows = self._read()
        rows.append({'t': time.time(), 'direction': direction,
                     'sender': str(sender or ''), 'text': text[:4000]})
        rows = rows[-MAX_ITEMS:]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + '.tmp')
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=0),
                       'utf-8')
        os.replace(tmp, self.path)

    def render(self, limit: int = 30, drop_last: bool = False) -> str:
        rows = self._read()[-max(1, limit):]
        if drop_last and rows:
            rows = rows[:-1]
        lines = []
        for r in rows:
            who = '管理员' if r.get('direction') == 'admin' else '实例'
            lines.append(f"{who}: {r.get('text', '')}")
        return '\n'.join(lines)


class ConsoleChatContext(AdminConsoleContext):
    """控制台聊天窗口的独立上下文，和 QQ 管理员私聊分开。"""

    def __init__(self, data_dir: Path | str):
        super().__init__(data_dir, filename='聊天.json')
