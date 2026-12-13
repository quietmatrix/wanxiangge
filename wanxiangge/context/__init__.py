# -*- coding: utf-8 -*-
"""上下文系统。

四种来源：
    tulpa          从 Tulpa 读（read_conversation / search_messages）
    local          本地文件（ctx_*.json + summary.txt）
    both           两个都读，合并去重
    tulpa+summary  Tulpa 读近期 50 条原文，更早的用本地摘要补

用哪个由 config.ini 的 [context] source 决定。
控制台里可以切换，改完重启程序生效。

用法
----
    from wanxiangge.context import make_source
    src = make_source(cfg.context_source, client=..., data_dir=..., account=...)
    msgs = src.read(conversation_id, 30)
"""

from __future__ import annotations

from pathlib import Path

from .base import ContextError, ContextSource, render
from .local import LocalContext
from .merged import MergedContext
from .tulpa import TulpaContext
from .tulpa_recent import COMPRESS_PROMPT, TulpaPlusSummary

__all__ = ['ContextError', 'ContextSource', 'render',
           'LocalContext', 'TulpaContext', 'MergedContext', 'TulpaPlusSummary',
           'COMPRESS_PROMPT', 'make_source', 'VALID', 'SOURCE_LABEL']

VALID = ('tulpa', 'local', 'both', 'tulpa+summary')

SOURCE_LABEL = {
    'tulpa': '全部从 Tulpa 读',
    'local': '全部从本地读',
    'both': '两边都读，合并去重',
    'tulpa+summary': '近期读 Tulpa，更早的读摘要',
}


def make_source(kind: str, *, client=None, data_dir: Path | str = '',
                account: str = '', recent: int = 50,
                log=None) -> ContextSource:
    kind = (kind or 'both').strip().lower()
    # 兼容几种写法
    kind = {'tulpa+summary': 'tulpa+summary',
            'summary': 'tulpa+summary',
            'recent': 'tulpa+summary'}.get(kind, kind)
    if kind not in VALID:
        raise ContextError(
            f'[context] source = {kind} 不认识，只能是 ' + ' / '.join(VALID))

    log = log or (lambda *a: None)
    local = LocalContext(data_dir or Path('.'), account=account, log=log)

    if kind == 'tulpa':
        if client is None:
            raise ContextError('source=tulpa 需要 MCP 连接，但没给 client')
        return TulpaContext(client, log=log)

    if kind == 'local':
        return local

    if kind == 'both':
        if client is None:
            log('[上下文] source=both 但没连上 Tulpa，只读本地')
            return local
        return MergedContext([TulpaContext(client, log=log), local], log=log)

    # tulpa+summary
    if client is None:
        log('[上下文] source=tulpa+summary 但没连上 Tulpa，只读本地')
        return local
    return TulpaPlusSummary(client, data_dir or Path('.'), account=account,
                            recent=recent, log=log)
