# -*- coding: utf-8 -*-
"""上下文来源：本地文件。

文件放在 data\\上下文\\ 下，格式跟内部版一致：

    ctx_{账号}_{群号}_original.json     原文，一条一行 JSON
    ctx_{账号}_{群号}_summary.txt       摘要，第一行记 #last_compress

为什么保留本地存储
------------------
1. Tulpa 挂了还能读
2. 可以压缩成摘要省 token（Tulpa 那份不好动）
3. 自己发出去的话能马上记上，不用等 Tulpa 回推

代价是要和 Tulpa 两份数据手动保持一致。所以上层提供了 both 模式，
两边都读、按 id 去重。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .base import ContextSource


def dumps_items(items: list[dict]) -> str:
    """一条消息一行，方便直接打开看。

    以前用紧凑分隔符打成一行，几十条就成了一条长线（截图过：整屏一个字）。
    仍然是合法 JSON 数组，读取端 json.loads 不用改。
    """
    if not items:
        return '[]'
    rows = [json.dumps(x, ensure_ascii=False, separators=(', ', ': '))
            for x in items]
    return '[\n' + ',\n'.join('  ' + r for r in rows) + '\n]'


class LocalContext(ContextSource):
    name = 'local'

    def local(self):
        """自己就是本地存储。

        runner 用 `getattr(context, 'local')()` 决定往哪儿写这一轮的消息。
        只有 MergedContext 有这个转发方法，纯本地模式以前返回 None，
        结果 **ingest 整个被跳过**：群里的消息永远进不了本地记录，
        模型看到的只有自己说过的话，于是对每一句都重复「在 什么事」。
        """
        return self

    def __init__(self, data_dir: Path, *, account: str = '',
                 log=None, max_keep: int = 5000):
        self.root = Path(data_dir) / '上下文'
        self.account = account
        self.log = log or (lambda *a: None)
        self.max_keep = max_keep
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.log(f'[上下文] 建不了目录 {self.root}：{exc}')

    # ---- 路径 ----
    def _key(self, conversation_id: str) -> str:
        """群号从 conversation_id 里取。本地文件名用纯群号，好认。"""
        if not conversation_id:
            return ''
        return conversation_id.split(':')[-1]

    def _original(self, conversation_id: str) -> Path:
        gid = self._key(conversation_id)
        return self.root / f'ctx_{self.account or "x"}_{gid}_original.json'

    def _summary(self, conversation_id: str) -> Path:
        gid = self._key(conversation_id)
        return self.root / f'ctx_{self.account or "x"}_{gid}_summary.txt'

    def _marker(self, conversation_id: str) -> Path:
        """压缩进度的记录文件。

        里面只放一个 JSON：每块摘要压到了哪条消息。
        放在单独文件里而不是塞进 summary.txt，是为了不打乱摘要正文的格式
        （块与块之间空行分隔那套）。
        """
        gid = self._key(conversation_id)
        return self.root / f'ctx_{self.account or "x"}_{gid}_compressed.json'

    # ---- 读 ----
    def _load(self, conversation_id: str) -> list[dict]:
        path = self._original(conversation_id)
        try:
            data = json.loads(path.read_text('utf-8-sig'))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(data, list):
            return []
        out = []
        for x in data:
            n = ContextSource.normalize(x)
            if n:
                out.append(n)
        out.sort(key=lambda x: x.get('time') or 0)
        return out

    def read(self, conversation_id: str, limit: int = 30,
             *, newest: bool = True) -> list[dict]:
        items = self._load(conversation_id)
        if not items:
            return []
        limit = max(1, int(limit))
        return items[-limit:] if newest else items[:limit]

    def search(self, query: str, conversation_id: str = '',
               limit: int = 10) -> list[dict]:
        if not query:
            return []
        words = [w for w in query.split() if w]
        if not words:
            return []
        convs = [conversation_id] if conversation_id else self._all_convs()
        hits: list[dict] = []
        for conv in convs:
            for m in self._load(conv):
                if any(w in m['text'] for w in words):
                    hits.append(m)
                    if len(hits) >= limit:
                        break
            if len(hits) >= limit:
                break
        hits.sort(key=lambda x: x.get('time') or 0)
        return hits[:limit]

    def _all_convs(self) -> list[str]:
        out = []
        for p in self.root.glob('ctx_*_original.json'):
            parts = p.stem.split('_')
            if len(parts) >= 4:
                out.append(parts[-2])
        return out

    # ---- 摘要 ----
    #
    # summary.txt 的格式（跟内部版一致，别改）：
    #
    #     #last_compress: 2026-10-30
    #
    #     2026-10-30
    #       摘要正文……
    #       ……
    #
    #     2026-10-31
    #       ……
    #
    # 一块 = 日期行 + 缩进的正文行，块之间空行分隔。
    def _read_blocks(self, path: Path) -> list[list[str]]:
        blocks: list[list[str]] = []
        cur: list[str] = []
        try:
            text = path.read_text('utf-8-sig')
        except OSError:
            return blocks
        for line in text.splitlines():
            if line.strip().startswith('#last_compress'):
                continue
            if line.strip():
                cur.append(line.rstrip())
            elif cur:
                blocks.append(cur)
                cur = []
        if cur:
            blocks.append(cur)
        return blocks

    def summary(self, conversation_id: str, attach: int = 10) -> str:
        blocks = self._read_blocks(self._summary(conversation_id))
        if not blocks:
            return ''
        picked = blocks[-attach:] if attach > 0 else blocks
        return '\n\n'.join('\n'.join(b) for b in reversed(picked))

    def summary_all(self, conversation_id: str) -> str:
        """全部摘要，按时间从早到晚。

        `summary(attach=0)` 也能拿到全部，但它是**从新到旧**排的
        （聊天时越近的越相关）。指令场景要按时间顺序读，
        所以单独给一个方法，别把两个用途混在一起。
        """
        blocks = self._read_blocks(self._summary(conversation_id))
        if not blocks:
            return ''
        return '\n\n'.join('\n'.join(b) for b in blocks)

    def save_summary(self, conversation_id: str, body: str,
                     *, max_keep: int = 20,
                     through: str = '', mids=None) -> None:
        """追加一块摘要。

        mids 是「这块摘要压了哪几条消息」。给了就记进进度，
        下次 candidates() 会排除它们，不会把同一段再压一遍。
        """
        body = (body or '').strip()
        if not body:
            return
        path = self._summary(conversation_id)
        blocks = self._read_blocks(path)
        day = time.strftime('%Y-%m-%d')
        blocks.append([day] + ['  ' + ln for ln in body.splitlines() if ln.strip()])
        blocks = blocks[-max_keep:]
        lines = [f'#last_compress: {day}', '']
        for b in blocks:
            lines.extend(b)
            lines.append('')
        tmp = path.with_suffix(path.suffix + '.tmp')
        tmp.write_text('\n'.join(lines), 'utf-8')
        os.replace(tmp, path)
        if mids:
            self.mark_compressed(conversation_id, mids)
        elif through:
            self.mark_compressed(conversation_id, [through])

    # ---- 压缩进度 ----
    #
    # 为什么需要这个
    # --------------
    # candidates() 原来取的是「本地除最近 N 条以外的全部」。
    # 这样第 60 条来时压一遍，第 61 条来时会把前 59 条再压一遍，
    # 同一件事在摘要里反复出现，还白花一次模型调用。
    #
    # 现在每次压完把压过的 mid 记进进度文件，下次取候选时排除掉。
    #
    # 为什么记一堆 mid 而不是只记"压到哪条"
    # --------------------------------------
    # 只记最后一条不行：第一批压 1..30，第二批压 31..40 之后
    # "压到 40" 并不表示 1..30 可以重来。消息的 mid 也不保证单调递增
    # （自己的发言是 self-时间戳 生成的）。所以按集合记。
    #
    # 原文照旧一条不删——进度只影响「哪些还要压」，不影响「能读什么」。
    MAX_IDS = 20000          # 只留最近这么多条，防止进度文件无限长大

    def _load_progress(self, conversation_id: str) -> dict:
        try:
            data = json.loads(self._marker(conversation_id).read_text('utf-8-sig'))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def compressed_ids(self, conversation_id: str) -> set[str]:
        """已经压过的消息 mid 集合。"""
        return {str(x) for x in (self._load_progress(conversation_id).get('ids') or [])}

    def compressed_through(self, conversation_id: str) -> str:
        """最近一次压到的那条 mid。日志和排错用。"""
        return str(self._load_progress(conversation_id).get('through') or '')

    def mark_compressed(self, conversation_id: str, mids) -> None:
        """把一批消息记成「已压」。"""
        mids = [str(m) for m in (mids or []) if m]
        if not mids:
            return
        data = self._load_progress(conversation_id)
        ids = [str(x) for x in (data.get('ids') or [])]
        seen = set(ids)
        for m in mids:
            if m not in seen:
                ids.append(m)
                seen.add(m)
        if len(ids) > self.MAX_IDS:
            ids = ids[-self.MAX_IDS:]
        data['ids'] = ids
        data['through'] = mids[-1]
        data['at'] = int(time.time())
        path = self._marker(conversation_id)
        try:
            tmp = path.with_suffix(path.suffix + '.tmp')
            tmp.write_text(json.dumps(data, ensure_ascii=False), 'utf-8')
            os.replace(tmp, path)
        except OSError as exc:
            self.log(f'[上下文] 写压缩进度失败：{exc}')

    @staticmethod
    def _is_compressed(conversation_id: str,
                       message: dict, progress: dict) -> bool:
        """这条消息之前压过没有。只看 mid。

        **不要用时间兜底**：进度里那个 at 是「压缩发生的时刻」，
        而消息时间是「发言时刻」，拿 at 去比消息时间会把压缩之前
        的所有历史消息全判成已压（这个坑踩过）。
        进度文件丢了就重压一次，代价是一次多余的模型调用，
        比漏掉消息安全。
        """
        mid = str(message.get('id') or '')
        return bool(mid) and mid in progress

    # ---- 写 ----
    def remember(self, conversation_id: str, message: dict) -> None:
        """把自己发出去的话记进本地文件。

        自己发的话必须落盘：不记的话，下一轮模型看到的记录里没有自己，
        会把同一句再说一遍。
        """
        path = self._original(conversation_id)
        items: list[dict] = []
        try:
            raw = json.loads(path.read_text('utf-8-sig'))
            if isinstance(raw, list):
                items = [x for x in raw if isinstance(x, dict)]
        except (OSError, json.JSONDecodeError):
            items = []

        now = int(time.time())
        mid = str(message.get('id') or f'self-{now}-{int(time.time()*1000)%1000}')
        if any(str(x.get('mid') or x.get('id')) == mid for x in items):
            return
        items.append(dict(t=now, mid=mid, uid='self',
                          name=message.get('sender') or '我',
                          text=str(message.get('text') or '')[:500],
                          self=True))
        items.sort(key=lambda x: int(x.get('t') or 0))
        if len(items) > self.max_keep:
            items = items[-self.max_keep:]
        try:
            tmp = path.with_suffix(path.suffix + '.tmp')
            tmp.write_text(dumps_items(items), 'utf-8')
            os.replace(tmp, path)
        except OSError as exc:
            self.log(f'[上下文] 写本地失败：{exc}')

    def ingest(self, conversation_id: str, messages: list[dict]) -> int:
        """把一批消息并入本地文件（按 id 去重）。返回新增条数。"""
        if not messages:
            return 0
        path = self._original(conversation_id)
        items: list[dict] = []
        try:
            raw = json.loads(path.read_text('utf-8-sig'))
            if isinstance(raw, list):
                items = [x for x in raw if isinstance(x, dict)]
        except (OSError, json.JSONDecodeError):
            items = []
        seen = {str(x.get('mid') or x.get('id')) for x in items}
        # 自己发的话还要按正文再查一遍：remember() 用 self-时间戳 当 mid，
        # Tulpa 回推时用的是 QQ 消息号，两个永远对不上。不按正文查，
        # 同一句「在的」会在本地存两份（一份名字是人格名，一份是「本人」）。
        own_texts = {(x.get('text') or '').strip()
                     for x in items if x.get('self')}
        added = 0
        for m in messages:
            n = ContextSource.normalize(m)
            if not n:
                continue
            mid = str(n.get('id') or '')
            if mid and mid in seen:
                continue
            text = (n.get('text') or '').strip()
            if n['is_self'] and text in own_texts:
                continue            # 这句自己已经记过了
            items.append(dict(t=int(n.get('time') or time.time()),
                              mid=mid, uid='self' if n['is_self'] else 'other',
                              name=n['sender'], text=n['text'],
                              **({'self': True} if n['is_self'] else {})))
            seen.add(mid)
            if n['is_self']:
                own_texts.add(text)
            added += 1
        if not added:
            return 0
        items.sort(key=lambda x: int(x.get('t') or 0))
        if len(items) > self.max_keep:
            items = items[-self.max_keep:]
        try:
            tmp = path.with_suffix(path.suffix + '.tmp')
            tmp.write_text(dumps_items(items), 'utf-8')
            os.replace(tmp, path)
        except OSError as exc:
            self.log(f'[上下文] 写本地失败：{exc}')
            return 0
        return added

    # ---- 压缩 ----
    def pending(self, conversation_id: str, min_items: int = 10) -> list[dict]:
        """够格压缩的消息。不够就返回空。"""
        items = [m for m in self._load(conversation_id)
                 if len(m.get('text') or '') >= 4]
        return items if len(items) >= min_items else []

    def candidates(self, conversation_id: str, *, keep_recent: int = 0) -> list[dict]:
        """该被压进摘要的消息。

        keep_recent 是「最近这么条留在原文里，不参与这次压缩」。
        原文**从不删除**，压缩只是另外存一份摘要。

        已经压过的不会再出现在这里（见 mark_compressed）。
        这就是之前会重复压缩的修法：压完记下压了哪几条，下次排除它们。

        注意「最近 N 条」是在**排除已压的之后**再切的：
        如果先切窗口再排除，老消息被排除掉、窗口往后挪，
        会把一批本来压在保留区里的消息重新挤进候选，白压一遍。

        边界的稳定性
        ------------
        窗口是跟着「还有多少条没压」滑动的。自己发的话（remember）
        用的是当前时间，历史消息用的是它们自己发言的时间，两者
        在极端情况下会插在一起，窗口因此挪一格——没压过的消息
        被多压一次或少压一次都可能发生。
        这里不追求绝对精确，只保证大方向：压过的不会再压，
        没压过的迟早会被压到。
        """
        rows = self._load(conversation_id)
        progress = self.compressed_ids(conversation_id)
        if progress:
            rows = [m for m in rows
                    if not self._is_compressed(conversation_id, m, progress)]
        if keep_recent:
            # 注意这里是 <=：总数本来就不超过保留区时，**一条都不该压**。
            # 以前写成 `len(rows) > keep_recent` 才切，结果小群（比如 37 条、
            # keep_recent=50）反而把全部消息都算成候选，连刚说的那句一起压掉，
            # 保留区形同虚设。keep_recent=0 才表示「不保留，全压」。
            if len(rows) <= keep_recent:
                return []
            rows = rows[:-keep_recent]
        return rows

    def compress_ready(self, conversation_id: str, *, threshold: int = 30,
                       keep_recent: int = 0) -> tuple[bool, str]:
        """攒够没攒够。原文不删，所以这里只判断够不够量。"""
        cands = self.candidates(conversation_id, keep_recent=keep_recent)
        n = len(cands)
        if n < threshold:
            return False, f'可压 {n} 条，没到 {threshold} 条，继续攒'
        return True, f'可压 {n} 条，够了'
