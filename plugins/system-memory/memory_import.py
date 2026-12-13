# -*- coding: utf-8 -*-
"""把已有的本地上下文原文导入记忆系统。

旧版/内部版已经有 ``data/上下文/ctx_*_original.json``。记忆系统默认只
接收新消息，这个模块用于第一次升级时把历史原文补成记忆片段。
"""

from __future__ import annotations

import re
from pathlib import Path

from wanxiangge.context.local import LocalContext

_NAME_RE = re.compile(r'^ctx_(?P<acc>[^_]+)_(?P<gid>[^_]+)_original\.json$')


def import_local_context(service, data_dir, account: str = '',
                         chunk: int = 40, log=None) -> dict:
    data_dir = Path(data_dir)
    log = log or (lambda *_a, **_k: None)
    local = LocalContext(data_dir, account=account, log=log)
    friends = set()
    try:
        cfg_path = data_dir.parent / 'config.ini'
        import configparser
        cp = configparser.ConfigParser()
        cp.read(cfg_path, encoding='utf-8-sig')
        raw = cp.get('scope', 'scope_friends', fallback='') or ''
        friends = {x.strip() for x in raw.replace('，', ',').split(',')
                   if x.strip()}
    except Exception:
        friends = set()

    imported = 0
    chunks = 0
    files = 0
    for path in sorted((data_dir / '上下文').glob('ctx_*_original.json')):
        m = _NAME_RE.match(path.name)
        if not m:
            continue
        files += 1
        gid = m.group('gid')
        kind = 'direct' if gid in friends else 'group'
        cid = f'{account}:{kind}:{gid}' if account else f'{kind}:{gid}'
        # LocalContext._key 只看最后一段，所以完整 conversation_id 也能读。
        rows = local.read(cid, 1000000)
        for i in range(0, len(rows), max(1, int(chunk))):
            part = rows[i:i + max(1, int(chunk))]
            if not part:
                continue
            imported += service.ingest(cid, part)
            chunks += 1
    result = {'ok': True, 'files': files, 'chunks': chunks,
              'fragments': imported,
              'total': len(service.store.fragments())}
    log(f'[记忆] 导入上下文：{files} 个文件，新增 {imported} 个片段')
    return result
