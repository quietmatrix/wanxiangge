# -*- coding: utf-8 -*-
"""上下文来源 —— 统一接口。

两种实现，配置里选一个：

    [context]
    source = tulpa     从 Tulpa 读（read_conversation / search_messages）
    source = local     本地存一份（ctx_*.json + summary.txt）
    source = both      两个都读，合并去重

为什么要接口
------------
两种来源的读法完全不同：
    Tulpa  走 MCP 工具，一次读一个群，能搜关键词
    本地   读文件，一次读一个群的历史，能压缩成摘要

但上层（拼 prompt 的地方）不该关心这个。所以这里定死几个方法，
上层只管调，换实现不用改上层。

每条消息统一成这个结构：
    dict(id=int|str, sender=str, text=str, time=float, is_self=bool)
"""

from __future__ import annotations


class ContextError(RuntimeError):
    """上下文读取出错。消息直接给人看。"""


class ContextSource:
    """上下文来源的接口。子类实现 read 和 search。"""

    name = 'base'

    def read(self, conversation_id: str, limit: int = 30,
             *, newest: bool = True) -> list[dict]:
        """读最近的消息。

        返回按时间从旧到新排好序的列表。
        读不到就返回空列表，不抛异常——上下文缺一块不该让整个回复失败。
        """
        raise NotImplementedError

    def search(self, query: str, conversation_id: str = '',
               limit: int = 10) -> list[dict]:
        """按关键词搜历史。搜不到返回空列表。"""
        raise NotImplementedError

    def summary(self, conversation_id: str, attach: int = 10) -> str:
        """更早内容的自然语言概况。没有就返回空串。"""
        return ''

    def remember(self, conversation_id: str, message: dict) -> None:
        """记一条自己发出去的消息。

        本地实现会写进文件，Tulpa 实现什么都不做（Tulpa 自己会记）。
        """
        return None

    # ---- 给上层用的小工具 ----
    @staticmethod
    def normalize(msg: dict) -> dict | None:
        """把各种来源的消息统一成标准结构。"""
        if not isinstance(msg, dict):
            return None
        text = ''
        for key in ('content', 'text', 'message_text', 'transcript'):
            v = msg.get(key)
            if isinstance(v, str) and v.strip():
                text = v.strip()
                break
        if not text:
            segs = msg.get('segments')
            if isinstance(segs, list):
                parts = []
                for seg in segs:
                    if not isinstance(seg, dict):
                        continue
                    kind = seg.get('type')
                    data = seg.get('data') or {}
                    if kind == 'text':
                        parts.append(str(data.get('text') or ''))
                    elif kind == 'at':
                        parts.append(f"@{data.get('qq', '')}")
                    elif kind == 'image':
                        parts.append('[图片]')
                    elif kind == 'face':
                        parts.append('[表情]')
                    elif kind == 'record':
                        parts.append('[语音]')
                    elif kind == 'file':
                        parts.append('[文件]')
                text = ''.join(parts).strip()
        if not text:
            return None

        sender = msg.get('sender')
        if isinstance(sender, dict):
            name = sender.get('card') or sender.get('nickname') or sender.get('name')
        else:
            name = sender
        if not name:
            name = msg.get('name') or msg.get('sender_id') or '?'

        t = msg.get('timestamp') or msg.get('time') or msg.get('t') or 0
        try:
            t = float(t)
        except (TypeError, ValueError):
            t = 0.0
        if t > 1e11:            # 毫秒转秒
            t /= 1000.0

        return dict(
            id=msg.get('id') or msg.get('mid') or msg.get('onebot_message_id') or '',
            sender=str(name),
            text=text[:500],
            time=t,
            is_self=bool(msg.get('is_self') or msg.get('self')),
        )


def render(messages: list[dict]) -> str:
    """把消息列表渲染成给模型读的几行。

    Tulpa 每轮会带 sender_id（QQ 号）和 sender（群昵称/名片）。
    这里把两者一起写进上下文，模型才知道「这个群昵称对应哪个 QQ 号」，
    管理工具要踢人/同意申请时才能准确填 user_id。
    """
    if not messages:
        return '（暂无对话）'
    lines = []
    for m in messages:
        mark = '[自己] ' if m.get('is_self') else ''
        name = str(m.get('sender') or '?')
        uid = str(m.get('sender_id') or '').strip()
        if uid and not m.get('is_self'):
            name = f'{name}（{uid}）'
        lines.append(f"{mark}{name}: {m.get('text', '')}")
    return '\n'.join(lines)
