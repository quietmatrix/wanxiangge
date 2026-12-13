# -*- coding: utf-8 -*-
"""上下文来源：Tulpa 读近期原文 + 本地摘要补更早的。

这是第四种模式，也是最省 token 的一种：

    最近 50 条  → 从 Tulpa 读原文（准确、完整）
    更早的内容   → 读本地摘要（压缩过的，一段话）

为什么这么分
------------
模型接话主要靠最近的对话，50 条足够。更早的内容大多用不上，
但偶尔会被问「昨天说的那个」，这时候摘要就够了。

全读原文太贵：50 条之后每多 10 条就多几百 token，
但真正用到的可能只有一句。

摘要怎么来
----------
自动累积：每次从 Tulpa 读到新的一批，就把它们压成摘要追加到本地。
下次读的时候就是「新 50 条原文 + 之前累积的摘要」。
这样不会随时间越读越多，token 是恒定的。

压缩不在读的时候做——读是高频操作，每次压一次会烧钱。
留到 summarize() 里做，由主循环在合适的时候调。
"""

from __future__ import annotations

import time
from pathlib import Path

from .base import ContextSource
from .local import LocalContext
from .tulpa import TulpaContext


class TulpaPlusSummary(ContextSource):
    name = 'tulpa+summary'

    def __init__(self, client, data_dir: Path, *, account: str = '',
                 recent: int = 50, log=None):
        self.tulpa = TulpaContext(client, log=log)
        self.local = LocalContext(data_dir, account=account, log=log)
        self.recent = max(10, int(recent))
        self.log = log or (lambda *a: None)
        self._last_ids: dict[str, set] = {}

    # ---- 读 ----
    def read(self, conversation_id: str, limit: int = 30,
             *, newest: bool = True) -> list[dict]:
        """先读摘要作为背景，再读近期原文。

        返回的列表里，摘要不进 messages——它是单独一段文本。
        这里只返回原文，摘要通过 summary() 拿。
        """
        n = max(self.recent, int(limit or 0))
        rows = self.tulpa.read(conversation_id, n, newest=newest)
        # 记下这批的 id，压缩时用来判断哪些已经进过摘要
        self._last_ids[conversation_id] = {
            str(m.get('id') or '') for m in rows if m.get('id')}
        if rows:
            self.local.ingest(conversation_id, [
                {'id': m.get('id'), 'sender': m.get('sender'),
                 'content': m.get('text'), 'timestamp': m.get('time'),
                 'is_self': m.get('is_self')} for m in rows])
        if not rows:
            # Tulpa 读不到就退回本地
            rows = self.local.read(conversation_id, n, newest=newest)
        return rows[-max(1, int(limit)):] if newest else rows[:max(1, int(limit))]

    def search(self, query: str, conversation_id: str = '',
               limit: int = 10) -> list[dict]:
        rows = self.tulpa.search(query, conversation_id, limit)
        if not rows:
            rows = self.local.search(query, conversation_id, limit)
        return rows

    # ---- 摘要 ----
    def summary(self, conversation_id: str, attach: int = 10) -> str:
        return self.local.summary(conversation_id, attach)

    def remember(self, conversation_id: str, message: dict) -> None:
        """自己发的话要记，否则下一轮看不到自己说过什么。"""
        self.local.remember(conversation_id, message)

    # ---- 压缩 ----
    def candidates(self, conversation_id: str,
                   *, keep_recent: int = 0) -> list[dict]:
        """该被压进摘要的消息。

        keep_recent 是「最近这么条留在原文里别压」，一般是 self.recent。
        返回早于这条线的部分，并且**排除已经压过的**
        （进度记在 LocalContext 的 ctx_*_compressed.json 里）。
        """
        rows = self.local.read(conversation_id, 10000, newest=True)
        progress = self.local.compressed_ids(conversation_id)
        if progress:
            rows = [m for m in rows
                    if not self.local._is_compressed(conversation_id, m, progress)]
        if len(rows) <= keep_recent:
            return []
        return rows[:len(rows) - keep_recent] if keep_recent else rows

    def compress_ready(self, conversation_id: str, *, threshold: int = 30,
                       keep_recent: int = 0) -> tuple[bool, str]:
        """攒够没攒够，返回 (要不要压, 原因)。

        原文**不删**。压缩只是"再存一份摘要"，原文留着给 search 和
        read 用。这样：
          - 摘要负责"快速了解更早发生了什么"（省 token）
          - 原文负责"查证具体说了什么"（准确）
        两者互不替代，所以不需要删原文。
        """
        cands = self.candidates(conversation_id,
                                keep_recent=keep_recent or self.recent)
        n = len(cands)
        if n < threshold:
            return False, f'可压 {n} 条，没到 {threshold} 条，继续攒'
        return True, f'可压 {n} 条，够了'

    def has_pending(self, conversation_id: str) -> bool:
        """兼容老接口：够不够阈值。"""
        ok, _ = self.compress_ready(conversation_id,
                                    keep_recent=self.recent)
        return ok

    def append_summary(self, conversation_id: str, body: str,
                       *, through: str = '') -> None:
        self.local.save_summary(conversation_id, body, through=through)


# ---------------------------------------------------------------------------
# 压缩提示词
# ---------------------------------------------------------------------------

COMPRESS_PROMPT = '''下面是 QQ 群里的一段聊天记录（共 {count} 条）。请把它缩成两三句话的概况。

**最重要的一条：只写记录里真实出现过的内容。**
没提到的事一律不写。不许推测、不许补剧情、不许按「一天通常会发生什么」去编。
记录里有人问、有人答的，就写「谁问了什么、答了什么」；
纯闲聊没内容的，写「闲聊」或者干脆跳过。

要求：
- 两三句话，最多 100 字。越短越好。
- 写清楚是谁在说，不要写成「有人问」这种含糊表达。
- 用陈述句，像记事，不要带语气词。
- 不要写「记录中」「以上」这类元话语，直接写内容。

聊天记录：
{transcript}

只输出概况本身，不要任何前缀或解释。'''
