# -*- coding: utf-8 -*-
"""一次性群要求：只对下一条回复生效。

和 `群要求` 的区别
------------------
- `群要求/<群号>.md`：长期，每次拼 prompt 都注入
- `data/一次性要求/<群号>.json`：管理员用 `/require 1 ...` 临时加一条，
  runner 拼下一次 prompt 时读出来，读完就删（所以叫一次性）

为什么要落盘而不是只放内存
--------------------------
runner 可能重启；管理员发完 `/require 1` 后如果程序正好重启，
内存里就丢了。落盘后下一条消息还能生效。

文件格式
--------
    {"text": "不要提舰船等级", "at": 1795350000}
"""

from __future__ import annotations

import json
import time
from pathlib import Path

DIR_NAME = '一次性要求'


class OnceRequirements:
    def __init__(self, base_dir: Path | str):
        self.base = Path(base_dir) / 'data' / DIR_NAME

    def path(self, group: str) -> Path:
        key = str(group).replace(':', '_').replace('/', '_').strip()
        return self.base / f'{key}.json'

    def set(self, group: str, text: str) -> Path:
        """写一条待生效的要求。"""
        p = self.path(group)
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = {'text': (text or '').strip(), 'at': int(time.time())}
        tmp = p.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(payload, ensure_ascii=False), 'utf-8')
        tmp.replace(p)
        return p

    def peek(self, group: str) -> str:
        """读但不算消费。"""
        try:
            raw = json.loads(self.path(group).read_text('utf-8-sig'))
        except (OSError, ValueError):
            return ''
        if not isinstance(raw, dict):
            return ''
        return str(raw.get('text') or '').strip()

    def pop(self, group: str) -> str:
        """读出来并删掉（消费）。"""
        text = self.peek(group)
        if text:
            try:
                self.path(group).unlink()
            except OSError:
                pass
        return text

    def clear(self, group: str) -> bool:
        try:
            self.path(group).unlink()
            return True
        except OSError:
            return False
