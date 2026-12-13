# -*- coding: utf-8 -*-
"""上下文来源：合并两个。

读的时候两边都读，按消息正文+时间去重，合并成一条时间线。
好处是 Tulpa 有的、本地有的都不丢，哪边挂了都不至于一片空白。

去重靠「发送者 + 正文前 80 字」：不同来源的 id 格式不同
（Tulpa 给的是数据库自增 id，本地存的是 OneBot 的 message_id），
不能直接比 id。
"""

from __future__ import annotations

from .base import ContextSource


class MergedContext(ContextSource):
    name = 'both'

    def __init__(self, sources: list[ContextSource], log=None):
        self.sources = [s for s in sources if s is not None]
        self.log = log or (lambda *a: None)

    @staticmethod
    def _sign(m: dict) -> str:
        """去重用的签名。

        **自己发的话只看正文，不看发送者。** 因为两边名字不一样：
          本地记的是人格名（「温柔大姐姐鲸鱼」）
          Tulpa 回推时用的是「本人」
        带发送者就永远去不掉，同一句话在 prompt 里出现两遍——
        实测过，模型看到自己说了两次，容易重复发言。

        别人的消息仍然带发送者：两个人各发一句「哈哈」不该合并。
        """
        text = (m.get('text') or '').strip()[:80]
        if m.get('is_self'):
            return f'self|{text}'
        return f"{m.get('sender', '')}|{text}"

    def read(self, conversation_id: str, limit: int = 30,
             *, newest: bool = True) -> list[dict]:
        merged: list[dict] = []
        seen: dict[str, dict] = {}
        for src in self.sources:
            try:
                rows = src.read(conversation_id, limit)
            except Exception as exc:
                self.log(f'[上下文] {src.name} 读失败：{exc}')
                continue
            for m in rows:
                key = self._sign(m)
                if key in seen:
                    # 已存在：补上缺失字段，不重复
                    old = seen[key]
                    if not old.get('time') and m.get('time'):
                        old['time'] = m['time']
                    if not old.get('id') and m.get('id'):
                        old['id'] = m['id']
                    continue
                seen[key] = m
                merged.append(m)
        merged.sort(key=lambda x: x.get('time') or 0)
        limit = max(1, int(limit))
        return merged[-limit:] if newest else merged[:limit]

    def search(self, query: str, conversation_id: str = '',
               limit: int = 10) -> list[dict]:
        merged: list[dict] = []
        seen: set[str] = set()
        for src in self.sources:
            try:
                rows = src.search(query, conversation_id, limit)
            except Exception as exc:
                self.log(f'[上下文] {src.name} 搜失败：{exc}')
                continue
            for m in rows:
                key = self._sign(m)
                if key in seen:
                    continue
                seen.add(key)
                merged.append(m)
                if len(merged) >= limit:
                    break
            if len(merged) >= limit:
                break
        merged.sort(key=lambda x: x.get('time') or 0)
        return merged[:limit]

    def summary(self, conversation_id: str, attach: int = 10) -> str:
        """摘要只本地有。Tulpa 那边不存摘要。"""
        for src in self.sources:
            try:
                text = src.summary(conversation_id, attach)
            except Exception:
                continue
            if text:
                return text
        return ''

    def remember(self, conversation_id: str, message: dict) -> None:
        for src in self.sources:
            try:
                src.remember(conversation_id, message)
            except Exception as exc:
                self.log(f'[上下文] {src.name} 记录失败：{exc}')

    def local(self):
        """取本地那个实现，压缩之类的操作要用。"""
        for src in self.sources:
            if src.name == 'local':
                return src
        return None
