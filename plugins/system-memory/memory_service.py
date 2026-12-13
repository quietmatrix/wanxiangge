# -*- coding: utf-8 -*-
"""记忆系统服务：原文、事件片段、日记、梦境串线。"""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from memory_store import MemoryStore
from prompts import DIARY_PROMPT, DREAM_PROMPT
from wanxiangge.context import (ContextError, ContextSource, LocalContext,
                                render)

_TOKEN_RE = re.compile(r'[\w\u4e00-\u9fff]{2,}')


def _tokens(text: str) -> set[str]:
    return {x.lower() for x in _TOKEN_RE.findall(text or '')}


def _day(ts: float) -> str:
    return time.strftime('%Y-%m-%d', time.localtime(ts or time.time()))


class MemoryService(ContextSource):
    name = 'memory'

    def __init__(self, data_dir: Path | str, *, account: str = '',
                 context_source: ContextSource | None = None,
                 log=None, config: dict | None = None):
        self.data_dir = Path(data_dir)
        self.account = str(account or '')
        self.store = MemoryStore(self.data_dir)
        self.source = context_source or LocalContext(
            self.data_dir, account=self.account, log=log)
        self.log = log or (lambda *_a, **_k: None)
        self.config = dict(config or {})
        self.runner = None

    # ---- ContextSource 兼容 ----
    def read(self, conversation_id: str, limit: int = 30,
             *, newest: bool = True) -> list[dict]:
        return self.source.read(conversation_id, limit, newest=newest)

    def search(self, query: str, conversation_id: str = '',
               limit: int = 10) -> list[dict]:
        return self.source.search(query, conversation_id, limit)

    def summary(self, conversation_id: str, attach: int = 10) -> str:
        return self.source.summary(conversation_id, attach)

    def remember(self, conversation_id: str, message: dict) -> None:
        return self.source.remember(conversation_id, message)

    def local(self):
        return getattr(self.source, 'local', lambda: None)()

    # ---- 原文 ----
    def read_raw(self, conversation_id: str = '', date: str = '',
                 query: str = '', limit: int = 50) -> list[dict]:
        if date:
            start = time.mktime(time.strptime(date, '%Y-%m-%d'))
            end = start + 86400
        else:
            start = end = 0
        rows = self.source.read(conversation_id, 500) if conversation_id else []
        if not rows:
            # 没有 conversation_id 时，尽量从记忆片段反查原文
            for frag in self.store.fragments():
                if date and frag.get('day') != date:
                    continue
                cid = frag.get('conversation_id') or ''
                if cid:
                    rows.extend(self.source.read(cid, 200))
        out = []
        seen = set()
        q = (query or '').strip().lower()
        for msg in rows:
            n = ContextSource.normalize(msg) or msg
            key = (str(n.get('id')), n.get('text'))
            if key in seen:
                continue
            seen.add(key)
            ts = float(n.get('time') or 0)
            if start and not (start <= ts < end):
                continue
            text = str(n.get('text') or '')
            if q and q not in text.lower():
                continue
            out.append({'conversation_id': conversation_id, **n})
        out.sort(key=lambda x: x.get('time') or 0)
        return out[-max(1, min(500, int(limit or 50))):]

    # ---- 事件片段 ----
    def ingest(self, conversation_id: str, messages: list[dict]) -> int:
        normalized = []
        for msg in messages or []:
            if msg.get('is_self'):
                continue
            n = ContextSource.normalize(msg)
            if n:
                normalized.append(n)
        if not normalized:
            return 0
        text = render(normalized)
        first = str(normalized[0].get('id') or '')
        last = str(normalized[-1].get('id') or '')
        seed = f'{conversation_id}|{first}|{last}|{text[:100]}'
        fid = 'f_' + hashlib.sha1(seed.encode('utf-8')).hexdigest()[:16]
        people = []
        for n in normalized:
            name = str(n.get('sender') or '')
            if name and name not in people:
                people.append(name)
        tags = sorted(_tokens(text))[:12]
        start = min(float(n.get('time') or 0) for n in normalized)
        end = max(float(n.get('time') or 0) for n in normalized)
        added = self.store.add_fragment({
            'id': fid,
            'conversation_id': str(conversation_id or ''),
            'day': _day(end or start),
            'start': start,
            'end': end,
            'text': text[:3000],
            'message_ids': [str(n.get('id') or '') for n in normalized],
            'people': people[:20],
            'tags': tags,
            'source': 'batch',
            'created': int(time.time()),
        })
        st = self.store.state()
        st['last_activity'] = int(time.time())
        self.store.save_state(st)
        return 1 if added else 0

    # ---- 搜索 / 回忆 ----
    def search_memory(self, query: str, conversation_id: str = '',
                      limit: int = 10) -> list[dict]:
        terms = _tokens(query)
        scored = []
        for frag in self.store.fragments():
            if conversation_id and frag.get('conversation_id') != conversation_id:
                continue
            text = str(frag.get('text') or '')
            hay = (text + ' ' + ' '.join(frag.get('tags') or [])).lower()
            score = sum(1 for t in terms if t in hay)
            if terms and not score:
                continue
            score += min(3, len(self.store.links_for(frag.get('id') or '')))
            scored.append((score, frag))
        scored.sort(key=lambda x: (x[0], x[1].get('end') or 0), reverse=True)
        return [f for _, f in scored[:max(1, int(limit or 10))]]

    def _expand_links(self, frags: list[dict], limit: int = 4) -> list[dict]:
        out = []
        seen = {f.get('id') for f in frags}
        for frag in frags:
            for link in self.store.links_for(str(frag.get('id') or '')):
                other = link.get('b') if link.get('a') == frag.get('id') else link.get('a')
                if other in seen:
                    continue
                item = self.store.get_fragment(str(other))
                if item:
                    out.append(item)
                    seen.add(other)
                    if len(out) >= limit:
                        return out
        return out

    def recall_section(self, query: str, conversation_id: str = '',
                       limit: int = 6) -> str:
        frags = self.search_memory(query, conversation_id, limit)
        if not frags:
            frags = self.search_memory('', conversation_id, limit)
        expanded = self._expand_links(frags, 3)
        lines = []
        for frag in (frags + expanded)[:limit]:
            lines.append(f"- {frag.get('day')} {frag.get('conversation_id')}："
                         f"{str(frag.get('text') or '')[:160]}")
        diary_days = self.store.diary_days()
        diary = ''
        if diary_days:
            body = self.store.diary(diary_days[-1])
            diary = body.split('---', 2)[-1].strip()[:600]
        if not lines and not diary:
            return ''
        out = []
        if diary:
            out.append('【最近日记】\n' + diary)
        if lines:
            out.append('【相关记忆】\n' + '\n'.join(lines))
        text = '\n\n'.join(out)
        budget = int(self.config.get('recall_chars') or 1200)
        return text[:max(200, budget)]

    # ---- 日记 ----
    def _llm(self):
        llm = getattr(self.runner, 'ins_llm', None) if self.runner else None
        return llm or (getattr(self.runner, 'llm', None) if self.runner else None)

    def _ask(self, prompt: str) -> str:
        llm = self._llm()
        if llm is None:
            return ''
        try:
            return llm.chat([{'role': 'user', 'content': prompt}],
                            timeout=90).strip()
        except Exception as exc:
            self.log(f'[记忆] 模型调用失败：{exc}')
            return ''

    def write_diary(self, date: str = '', force: bool = False) -> dict:
        day = date or _day(time.time() - 86400)
        if not force and self.store.diary(day):
            return {'ok': True, 'skipped': True, 'date': day}
        frags = [f for f in self.store.fragments() if f.get('day') == day]
        if not frags:
            return {'ok': False, 'msg': '当天没有记忆片段', 'date': day}
        body = self._ask(DIARY_PROMPT.format(day=day,
                                             materials=self._materials(frags)))
        if not body:
            return {'ok': False, 'msg': '模型不可用，未写日记', 'date': day}
        path = self.store.write_diary(day, body, [f['id'] for f in frags])
        st = self.store.state()
        st['last_diary'] = day
        self.store.save_state(st)
        return {'ok': True, 'date': day, 'path': str(path)}

    def _materials(self, frags: list[dict]) -> str:
        return '\n'.join(
            f"[{f.get('day')}] {f.get('conversation_id')}: "
            f"{str(f.get('text') or '')[:600]}"
            for f in frags[:80])

    # ---- 做梦串线 ----
    def dream(self, force: bool = False) -> dict:
        state = self.store.state()
        now = int(time.time())
        cooldown = int(self.config.get('dream_cooldown_hours', 6)) * 3600
        if not force and now - int(state.get('last_dream') or 0) < cooldown:
            return {'ok': True, 'skipped': True, 'reason': 'cooldown'}
        frags = self.store.fragments()
        if len(frags) < 3:
            return {'ok': False, 'msg': '记忆片段不足，暂时无法做梦'}
        picked = []
        # 最近、不同会话、较旧各取一个
        ordered = sorted(frags, key=lambda f: f.get('end') or 0, reverse=True)
        picked.append(ordered[0])
        for f in ordered[1:]:
            if f.get('conversation_id') != picked[0].get('conversation_id'):
                picked.append(f)
                break
        picked.append(ordered[-1])
        for f in frags:
            if f not in picked and len(picked) < 4:
                picked.append(f)
        links = []
        for i in range(len(picked)):
            for j in range(i + 1, len(picked)):
                a, b = picked[i], picked[j]
                shared = set(a.get('people') or []) & set(b.get('people') or [])
                st = set(a.get('tags') or []) & set(b.get('tags') or [])
                if shared or st:
                    reason = ('共同人物：' + '、'.join(sorted(shared))
                              if shared else '共同主题：' + '、'.join(sorted(st)))
                    links.append({'a': a['id'], 'b': b['id'],
                                  'reason': reason, 'kind': 'dream',
                                  'weight': 0.6})
                    self.store.add_link(a['id'], b['id'], reason, 'dream', 0.6)
        body = self._ask(DREAM_PROMPT.format(
            materials='\n'.join(
                f"[{f.get('day')} / {f.get('conversation_id')}] "
                f"{str(f.get('text') or '')[:500]}" for f in picked)))
        if not body:
            body = '（仅建立关联，模型不可用）\n\n' + '\n'.join(
                f"- {x['reason']}" for x in links)
        path = self.store.write_dream(now, body, [f['id'] for f in picked],
                                      links)
        state['last_dream'] = now
        self.store.save_state(state)
        return {'ok': True, 'path': str(path), 'links': len(links)}

    def stats(self) -> dict:
        return self.store.stats()
