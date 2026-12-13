# -*- coding: utf-8 -*-
"""记忆系统文件存储。

文件全部放在 ``<实例>/data/记忆/``：

    fragments.jsonl
    links.jsonl
    diary/YYYY-MM-DD.md
    dreams/YYYY-MM-DD-HHMMSS.md
    commands.jsonl
    state.json
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path


class MemoryStore:
    def __init__(self, data_dir: Path | str):
        self.root = Path(data_dir) / '记忆'
        self.fragments_path = self.root / 'fragments.jsonl'
        self.links_path = self.root / 'links.jsonl'
        self.diary_dir = self.root / '日记'
        self.dream_dir = self.root / '梦境'
        self.commands_path = self.root / 'commands.jsonl'
        self.state_path = self.root / 'state.json'
        self._lock = threading.RLock()
        self.root.mkdir(parents=True, exist_ok=True)
        self.diary_dir.mkdir(parents=True, exist_ok=True)
        self.dream_dir.mkdir(parents=True, exist_ok=True)

    # ---- 基础 ----
    @staticmethod
    def _read_jsonl(path: Path) -> list[dict]:
        out = []
        try:
            lines = path.read_text('utf-8').splitlines()
        except OSError:
            return out
        for line in lines:
            try:
                row = json.loads(line)
            except (ValueError, TypeError):
                continue
            if isinstance(row, dict):
                out.append(row)
        return out

    @staticmethod
    def _append_jsonl(path: Path, row: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + '\n')

    @staticmethod
    def _write_text(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + '.tmp')
        tmp.write_text(text, 'utf-8')
        os.replace(tmp, path)

    # ---- 片段 ----
    def fragment_ids(self) -> set[str]:
        return {str(f.get('id')) for f in self._read_jsonl(self.fragments_path)}

    def add_fragment(self, fragment: dict) -> bool:
        with self._lock:
            if str(fragment.get('id')) in self.fragment_ids():
                return False
            self._append_jsonl(self.fragments_path, fragment)
            return True

    def fragments(self) -> list[dict]:
        return self._read_jsonl(self.fragments_path)

    def get_fragment(self, fragment_id: str) -> dict | None:
        return next((f for f in self.fragments()
                     if str(f.get('id')) == fragment_id), None)

    # ---- 关联 ----
    def links(self) -> list[dict]:
        return self._read_jsonl(self.links_path)

    def add_link(self, a: str, b: str, reason: str = '',
                 kind: str = 'topic', weight: float = 0.5) -> bool:
        if not a or not b or a == b:
            return False
        with self._lock:
            key = tuple(sorted((str(a), str(b))))
            for row in self.links():
                if tuple(sorted((str(row.get('a')), str(row.get('b'))))) == key:
                    return False
            self._append_jsonl(self.links_path, {
                'a': str(a), 'b': str(b), 'reason': str(reason),
                'kind': str(kind), 'weight': float(weight),
                'created': int(time.time()),
            })
            return True

    def links_for(self, fragment_id: str) -> list[dict]:
        return [row for row in self.links()
                if fragment_id in (str(row.get('a')), str(row.get('b')))]

    # ---- 日记 / 梦境 ----
    def write_diary(self, day: str, body: str, sources: list[str]) -> Path:
        path = self.diary_dir / f'{day}.md'
        text = (f'---\ndate: {day}\nsources: '
                + json.dumps(sources, ensure_ascii=False) + '\n---\n\n'
                + body.strip() + '\n')
        self._write_text(path, text)
        return path

    def diary(self, day: str) -> str:
        try:
            return (self.diary_dir / f'{day}.md').read_text('utf-8')
        except OSError:
            return ''

    def diary_days(self) -> list[str]:
        return sorted(p.stem for p in self.diary_dir.glob('*.md'))

    def write_dream(self, created: int, body: str,
                    sources: list[str], links: list[dict]) -> Path:
        stamp = time.strftime('%Y-%m-%d-%H%M%S', time.localtime(created))
        path = self.dream_dir / f'{stamp}.md'
        meta = {
            'created': created,
            'sources': sources,
            'links': links,
        }
        text = ('---\n'
                + json.dumps(meta, ensure_ascii=False, indent=2)
                + '\n---\n\n' + body.strip() + '\n')
        self._write_text(path, text)
        return path

    def dreams(self) -> list[dict]:
        out = []
        for path in sorted(self.dream_dir.glob('*.md'), reverse=True):
            text = path.read_text('utf-8')
            meta = {}
            body = text
            if text.startswith('---'):
                parts = text.split('---', 2)
                if len(parts) >= 3:
                    try:
                        meta = json.loads(parts[1])
                    except ValueError:
                        meta = {}
                    body = parts[2]
            out.append({'name': path.stem, 'path': str(path),
                        'meta': meta, 'body': body.strip()})
        return out

    # ---- 命令 / 状态 ----
    def push_command(self, command: dict) -> None:
        command = dict(command or {})
        command.setdefault('created', int(time.time()))
        self._append_jsonl(self.commands_path, command)

    def consume_commands(self) -> list[dict]:
        with self._lock:
            try:
                text = self.commands_path.read_text('utf-8')
            except OSError:
                return []
            rows = []
            for line in text.splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
            self.commands_path.unlink(missing_ok=True)
            return rows

    def state(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text('utf-8'))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_state(self, data: dict) -> None:
        self._write_text(self.state_path,
                         json.dumps(dict(data or {}), ensure_ascii=False,
                                    indent=2))

    def stats(self) -> dict:
        return {
            'fragments': len(self.fragments()),
            'links': len(self.links()),
            'diary_days': len(self.diary_days()),
            'dreams': len(self.dreams()),
            'state': self.state(),
        }
