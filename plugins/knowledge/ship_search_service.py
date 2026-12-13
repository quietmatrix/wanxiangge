# -*- coding: utf-8 -*-
"""舰船专用检索。

为什么不用现成的 search_local_docs
---------------------------------
Tulpa 那个是**整串子串匹配**：

    search("谷神星")      → 命中
    search("谷神星 配舰") → 0 条   ← 当整句话去找了

而且它只返回「命中的那一行」，不看上下文、不认型号、不认别名。
问「谷神星」和问「谷神星 载机型」在它眼里是两件不同的事。

这个模块做三件事：

    ① 把知识库里的表格解析成**结构化词条**
       {船名, 型号, 说明, 舰种, 行号, 字符偏移, 置信标记}
    ② 支持多关键词、别名（AC 721 / ac721）、模糊（谷神 → 谷神星）
    ③ 返回「词条 + 上下文行 + 可直接 read_local_doc 的字符偏移」

不做的事：不调模型、不联网、不改资料。纯本地检索。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

# 表格里可能出现的列名。不同小节的表头不完全一样：
#   3.1-3.3  | 船 | 型号 | 干什么的 |
#   3.4      | 类别 | 船 | 干什么的 |
#   3.5-3.6  | 船 | 定位 | 特点 |
NAME_COLS = ('船', '舰船', '名称')
MODEL_COLS = ('型号', '定位', '类别')
DESC_COLS = ('干什么的', '干什么', '特点', '说明', '一句话', '备注')

CONFIDENCE = {'✅': 'stable', '⚠️': 'version', '❓': 'doubt'}

# 舰种表里出现的归类（用于把「巡洋舰」这种词映射到 3.3 整节）
SECTION_KIND = re.compile(r'^###\s*3\.\d+\s*(.+)$')


@dataclass
class Entry:
    name: str
    model: str
    desc: str
    kind: str          # 舰种（护卫舰/驱逐舰/…）
    line: int          # 1-based 行号
    offset: int        # 该行在文件里的字符偏移（read_local_doc 直接用）
    path: str
    confidence: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return dict(name=self.name, model=self.model, kind=self.kind,
                    desc=self.desc, line=self.line, offset=self.offset,
                    path=self.path, confidence=self.confidence)


@dataclass
class Section:
    title: str
    level: int
    line: int
    offset: int
    path: str
    body: str          # 该节正文（到下一个同级标题为止）


def _norm(text: str) -> str:
    """归一化：全角转半角、去空格、转小写。

    这样 AC721 / AC 721 / ａｃ７２１ / ac721 都能对上。
    """
    out = []
    for ch in text or '':
        code = ord(ch)
        if code == 0x3000:
            out.append(' ')
        elif 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return ''.join(out).replace(' ', '').replace('\u200b', '').lower()


def _aliases(name: str) -> list[str]:
    """一个船名可能的写法。"""
    out = {_norm(name)}
    # 中英混排：维塔斯B → 维塔斯 b / 维塔斯b
    m = re.match(r'^(.*?)([A-Za-z]+)(\d*)(.*)$', name)
    if m:
        head, latin, digits, tail = m.groups()
        out.add(_norm(f'{head}{latin}{digits}{tail}'))
        out.add(_norm(f'{head}{latin} {digits}{tail}'))
    # 带数字的型号名：列维9 / 列维 9
    m2 = re.match(r'^(.*?)(\d+)$', name)
    if m2:
        out.add(_norm(f'{m2.group(1)} {m2.group(2)}'))
    return [a for a in out if a]


def _split_terms(query: str) -> list[str]:
    """多关键词：空格、逗号、顿号都算分隔。

    中文里也有「斗牛前排」这种连写，不拆——子串匹配本来就能命中。
    """
    parts = re.split(r'[\s,，、;；/]+', (query or '').strip())
    return [p for p in (x.strip() for x in parts) if p]


class ShipIndex:
    def __init__(self, entries: list[Entry], sections: list[Section],
                 lines: list[str], offsets: list[int], paths: list[str],
                 numbers: list[int]):
        self.entries = entries
        self.sections = sections
        self.lines = lines
        self.offsets = offsets          # 每个文件内的字符偏移
        self.paths = paths
        self.numbers = numbers          # 每个文件内的行号（不是全局下标）

    # ---- 构建 ----
    @classmethod
    def build(cls, files: list[Path]) -> 'ShipIndex':
        entries: list[Entry] = []
        sections: list[Section] = []
        all_lines: list[str] = []
        all_offsets: list[int] = []
        all_paths: list[str] = []
        all_numbers: list[int] = []

        for path in files:
            try:
                text = path.read_text('utf-8-sig', errors='replace')
            except OSError:
                continue
            lines = text.splitlines()
            offsets, pos = [], 0
            for ln in lines:
                offsets.append(pos)
                pos += len(ln) + 1

            kind = ''
            heading: tuple[str, int, int, int] | None = None
            in_table = False
            cols: dict[str, int] = {}

            for i, raw in enumerate(lines):
                line = raw.strip()
                offset = offsets[i]
                all_lines.append(raw)
                all_offsets.append(offset)
                all_paths.append(str(path))
                all_numbers.append(i + 1)

                if line.startswith('#'):
                    m = SECTION_KIND.match(line)
                    if m:
                        kind = m.group(1).strip()
                    level = len(line) - len(line.lstrip('#'))
                    title = line[level:].strip()
                    heading = (title, level, i + 1, offset)
                    sections.append(Section(title, level, i + 1, offset,
                                            str(path), ''))
                    in_table = False
                    continue

                if line.startswith('|') and line.endswith('|'):
                    cells = [c.strip() for c in line.strip('|').split('|')]
                    if not in_table:
                        # 表头
                        cols = {}
                        for idx, cell in enumerate(cells):
                            for want in NAME_COLS:
                                if cell == want:
                                    cols['name'] = idx
                            for want in MODEL_COLS:
                                if cell == want:
                                    cols['model'] = idx
                            for want in DESC_COLS:
                                if cell == want:
                                    cols['desc'] = idx
                        in_table = True
                        continue
                    if set(''.join(cells)) <= set('-: '):
                        continue          # 分隔行
                    if 'name' not in cols or cols['name'] >= len(cells):
                        continue
                    name = cells[cols['name']].strip()
                    if not name or name in ('船', '类别'):
                        continue
                    model = (cells[cols['model']] if 'model' in cols
                             and cols['model'] < len(cells) else '').strip()
                    desc = (cells[cols['desc']] if 'desc' in cols
                            and cols['desc'] < len(cells) else '').strip()
                    conf = [tag for tag in CONFIDENCE if tag in line]
                    entries.append(Entry(name, model, desc, kind, i + 1,
                                         offset, str(path), conf))
                    continue

                if line and not line.startswith('|'):
                    in_table = False

        return cls(entries, sections, all_lines, all_offsets, all_paths,
                   all_numbers)

    # ---- 检索 ----
    def search(self, query: str, limit: int = 12) -> dict:
        terms = _split_terms(query)
        if not terms:
            return dict(query=query, count=0, hits=[], note='关键词是空的')

        hits: list[dict] = []
        seen: set[tuple] = set()

        def add(item: dict):
            key = (item['path'], item['line'], item.get('name', ''))
            if key in seen:
                return
            seen.add(key)
            hits.append(item)

        for term in terms:
            t = _norm(term)
            if not t:
                continue

            # ① 词条：船名 / 别名 / 型号 / 舰种
            for e in self.entries:
                score, why = 0, ''
                names = _aliases(e.name)
                if t in names:
                    score, why = 100, 'name'
                elif any(n.startswith(t) for n in names) or t.startswith(_norm(e.name)):
                    score, why = 82, 'prefix'
                elif any(t in n for n in names) or _norm(e.name) in t:
                    score, why = 70, 'substring'
                elif _norm(e.model) and t == _norm(e.model):
                    score, why = 60, 'model'
                elif _norm(e.kind) and t == _norm(e.kind):
                    score, why = 45, 'kind'
                elif len(t) >= 2:
                    ratio = max((SequenceMatcher(None, t, n).ratio()
                                 for n in names), default=0)
                    if ratio >= 0.72:
                        score, why = int(40 + ratio * 20), 'fuzzy'
                if score:
                    item = e.as_dict()
                    item.update(kind_score=score, matched=why, term=term)
                    add(item)

            # ② 小节标题
            for s in self.sections:
                if t in _norm(s.title):
                    add(dict(name=s.title, model='', kind='小节',
                             desc=f'第 {s.line} 行的小节', line=s.line,
                             offset=s.offset, path=s.path, confidence=[],
                             kind_score=55, matched='section', term=term))

            # ③ 正文行（给「直射」「反小」这种机制词留一条路）
            for i, raw in enumerate(self.lines):
                stripped = raw.strip()
                if not stripped or stripped.startswith('#') or stripped.startswith('|'):
                    continue          # 标题和表格行已经由 ① ② 覆盖
                if t in _norm(raw):
                    add(dict(name='', model='', kind='正文',
                             desc=stripped[:120], line=self.numbers[i],
                             offset=self.offsets[i], path=self.paths[i],
                             confidence=[tag for tag in CONFIDENCE
                                         if tag in raw],
                             kind_score=30, matched='body', term=term))

        # 排序：分数高的在前，同分按行号
        hits.sort(key=lambda h: (-h['kind_score'], h['line']))
        hits = hits[:limit]
        return dict(query=query, terms=terms, count=len(hits),
                    hits=hits,
                    note='kind_score 是匹配强度：100 全名、82 前缀、70 子串、'
                         '60 型号、45 舰种、40 模糊、55 小节、30 正文')


def load_index(knowledge_dir: Path | str) -> ShipIndex:
    """从知识库目录建索引。只读 .md，路径统一转绝对。

    转绝对很重要：返回里会附带 read_local_doc 要用的 path，
    Tulpa 那边按白名单绝对路径校验，相对路径会被拒。
    """
    root = Path(knowledge_dir).resolve()
    files = sorted(root.rglob('*.md')) if root.is_dir() else []
    return ShipIndex.build(files)


def format_result(result: dict) -> str:
    """把检索结果拼成模型好读的文本。"""
    hits = result.get('hits') or []
    if not hits:
        terms = '、'.join(result.get('terms') or []) or result.get('query', '')
        return (f'没有找到「{terms}」。\n'
                f'换个说法试试：船名（谷神星）、型号（载机型）、'
                f'舰种（驱逐舰）、机制（曲射）。')

    out = [f"「{result['query']}」命中 {len(hits)} 条："]
    for h in hits:
        where = f"{Path(h['path']).name}:{h['line']}"
        if h.get('name') and h.get('kind') not in ('小节', '正文'):
            conf = ''.join(h.get('confidence') or [])
            head = f"· {h['name']}"
            if h.get('model'):
                head += f"（{h['model']}）"
            if h.get('kind'):
                head += f"｜{h['kind']}"
            if conf:
                head += f"｜{conf}"
            out.append(head)
            if h.get('desc'):
                out.append(f"  {h['desc']}")
            out.append(f"  {where}")
        elif h.get('kind') == '小节':
            out.append(f"· 小节：{h['name']}（{where}）")
        else:
            conf = ''.join(h.get('confidence') or [])
            out.append(f"· {where}{(' ' + conf) if conf else ''}：{h['desc']}")

    first = hits[0]
    out.append(f"\n要读上下文：read_local_doc(path=\"{first['path']}\", "
               f"offset={first['offset']})")
    return '\n'.join(out)


def search_text(knowledge_dir: Path | str, query: str,
                limit: int = 12) -> str:
    """给工具层用的一步到位入口。"""
    try:
        index = load_index(knowledge_dir)
    except Exception as exc:
        return f'舰船索引建不起来：{exc}'
    if not index.entries and not index.sections:
        return f'知识库是空的（{knowledge_dir}），没有可检索的资料。'
    return format_result(index.search(query, limit))


# ---------------------------------------------------------------------------
# 命令行：进入插件目录后直接调用 search_text(...)
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description='舰船专用检索')
    ap.add_argument('query', nargs='+', help='关键词，可以多个')
    ap.add_argument('--dir', default='实例/知镜/知识库',
                    help='知识库目录（默认 实例/知镜/知识库）')
    ap.add_argument('--limit', type=int, default=12)
    ap.add_argument('--json', action='store_true', help='输出 JSON')
    args = ap.parse_args(argv)

    query = ' '.join(args.query)
    index = load_index(Path(args.dir))
    result = index.search(query, args.limit)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_result(result))
    return 0 if result['hits'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
