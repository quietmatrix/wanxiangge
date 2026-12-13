# -*- coding: utf-8 -*-
"""上下文来源：Tulpa。

用两个 MCP 工具：
    read_conversation   读某个群的历史消息原文
    search_messages     按关键词搜

优点：数据只有一份（Tulpa 的 chats.sqlite3），不会和本地不一致。
缺点：本地不缓存，每次都要走一次 MCP 调用。
"""

from __future__ import annotations

from .base import ContextSource, ContextError


class TulpaContext(ContextSource):
    name = 'tulpa'

    # read_conversation 单次最多返回这么多条（Tulpa schema 里写死 maximum=50）。
    # 要更多就得翻页，靠 offset 往后取。
    PAGE = 50
    # 最多翻几页。200 条 / 50 = 4 页，留点余量防止死循环。
    MAX_PAGES = 8

    def __init__(self, client, log=None):
        self.client = client
        self.log = log or (lambda *a: None)
        self._cache: dict[tuple[str, int], list[dict]] = {}

    def _page(self, conversation_id: str, order: str,
              limit: int, offset: int):
        """取一页。返回 (消息列表, 是否还有更多)。"""
        data = self.client.call('read_conversation', {
            'platform': 'qq',
            'conversation_id': conversation_id,
            'order': order,
            'limit': limit,
            'offset': offset,
        }, timeout=45)
        rows = data.get('messages') if isinstance(data, dict) else data
        has_more = bool(data.get('has_more')) if isinstance(data, dict) else False
        return (rows if isinstance(rows, list) else []), has_more

    def read(self, conversation_id: str, limit: int = 30,
             *, newest: bool = True) -> list[dict]:
        """读最近的消息。

        单页上限 50 条，要更多就翻页。面板上「从 Tulpa 注入」最多 200 条，
        这里按页拼够。
        """
        if not conversation_id:
            return []
        want = max(1, int(limit))
        order = 'newest' if newest else 'oldest'

        raw: list = []
        offset = 0
        try:
            while len(raw) < want and offset < self.PAGE * self.MAX_PAGES:
                take = min(self.PAGE, want - len(raw))
                rows, has_more = self._page(conversation_id, order, take, offset)
                if not rows:
                    break
                raw.extend(rows)
                offset += len(rows)
                # 对方说没有更多了，或者这页没取满，就别再翻
                if not has_more or len(rows) < take:
                    break
        except Exception as exc:
            # 第一页就失败才算失败；翻页中途失败就用手上已有的
            if not raw:
                self.log(f'[上下文] 从 Tulpa 读失败：{exc}')
                return []
            self.log(f'[上下文] Tulpa 翻页中断，已取 {len(raw)} 条：{exc}')

        out = []
        for m in raw[:want]:
            n = ContextSource.normalize(m)
            if n:
                out.append(n)
        # read_conversation 的 newest 是新的在前，这里统一成旧→新
        if newest:
            out.reverse()
        return out

    def search(self, query: str, conversation_id: str = '',
               limit: int = 10) -> list[dict]:
        if not query:
            return []
        args = {'query': query, 'platform': 'qq',
                'limit': max(1, min(20, int(limit)))}
        if conversation_id:
            args['conversation_id'] = conversation_id
        try:
            data = self.client.call('search_messages', args, timeout=45)
        except Exception as exc:
            self.log(f'[上下文] Tulpa 搜索失败：{exc}')
            return []
        rows = data.get('messages') if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return []
        out = []
        for m in rows:
            n = ContextSource.normalize(m)
            if n:
                out.append(n)
        out.sort(key=lambda x: x.get('time') or 0)
        return out

    def remember(self, conversation_id: str, message: dict) -> None:
        """Tulpa 自己会记自己的发送，这里什么都不用做。"""
        return None
