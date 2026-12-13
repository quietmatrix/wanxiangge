# -*- coding: utf-8 -*-
"""群要求存储：插件自己的业务实现。

数据格式仍兼容原 ``群要求/<群>.md``：

    <!-- owner: <QQ号>; updated: <时间> -->
    正文

第一行是元信息，正文才会注入 prompt。
"""

from __future__ import annotations

import re
import time
from pathlib import Path

DIR_NAME = '群要求'
_META_RE = re.compile(r'^<!--\s*(.*?)\s*-->\s*$')


def _meta_value(meta: str, key: str) -> str:
    match = re.search(rf'{key}\s*[:=]\s*([^;；\s]+)', meta)
    return match.group(1).strip() if match else ''


def _stamp(ts: float) -> str:
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(ts))


class RequirementService:
    def __init__(self, base_dir: Path | str, owner: str = '', log=None,
                 owners: list[str] | None = None):
        self.base = Path(base_dir) / DIR_NAME
        raw = list(owners) if owners else ([owner] if owner else [])
        self.owners = {str(x).strip() for x in raw if str(x).strip()}
        self.owner = next(iter(sorted(self.owners)), '')
        self.log = log or (lambda *_a, **_k: None)
        self._cache: dict[str, tuple[float, str, str]] = {}
        self._warned: set[str] = set()

    def _key(self, group: str) -> str:
        return str(group).replace(':', '_').replace('/', '_').strip()

    def path(self, group: str) -> Path:
        return self.base / f'{self._key(group)}.md'

    @staticmethod
    def _split(raw: str) -> tuple[str, str]:
        lines = raw.replace('\r\n', '\n').split('\n')
        owner = ''
        if lines and _META_RE.match(lines[0].strip()):
            owner = _meta_value(lines[0], 'owner')
            lines = lines[1:]
        return '\n'.join(lines).strip(), owner

    def load(self, group: str) -> tuple[str, str, float]:
        key = self._key(group)
        path = self.path(group)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            self._cache.pop(key, None)
            return '', '', 0.0
        hit = self._cache.get(key)
        if hit is not None and hit[0] == mtime:
            return hit[1], hit[2], mtime
        try:
            raw = path.read_text('utf-8')
        except OSError:
            return '', '', 0.0
        text, owner = self._split(raw)
        self._cache[key] = (mtime, text, owner)
        return text, owner, mtime

    def save(self, group: str, text: str,
             owner: str | None = None) -> Path:
        body = (text or '').replace('\r\n', '\n').strip()
        who = (self.owner if owner is None else owner) or ''
        path = self.path(group)
        path.parent.mkdir(parents=True, exist_ok=True)
        head = f'<!-- owner: {who}; updated: {_stamp(time.time())} -->\n'
        path.write_text(head + (body + '\n' if body else ''), encoding='utf-8')
        self._cache.pop(self._key(group), None)
        return path

    def clear(self, group: str) -> bool:
        path = self.path(group)
        self._cache.pop(self._key(group), None)
        try:
            path.unlink()
            return True
        except OSError:
            return False

    def info(self, group: str) -> dict:
        text, owner, mtime = self.load(group)
        return {
            'has': bool(text),
            'owner': owner,
            'updated': _stamp(mtime) if mtime else '',
            'chars': len(text),
            'text': text,
        }

    def section(self, group: str) -> str:
        text, owner, _ = self.load(group)
        if not text:
            return ''
        if self.owners and owner and owner not in self.owners:
            key = f'{self._key(group)}|{owner}'
            if key not in self._warned:
                self._warned.add(key)
                self.log(f'  群要求署名人 {owner} 不在授权名单里，跳过')
            return ''
        return text
