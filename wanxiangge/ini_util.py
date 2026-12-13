# -*- coding: utf-8 -*-
"""逐行改 ini，保留注释和空行。

为什么不用 configparser 写回
---------------------------
`configparser` 读进来再写出去，会**丢掉所有整行注释和空行**。
实例配置里满是 `; 这一项是干嘛的`，用户从控制台点「修改配置」保存一次，
说明就全没了——这正是 setup_gui 长期存在的 bug。

这里只动目标那几行：别的字符原样不动，段不存在才追加。
跟 panel.pyw 的 update_config / startup.set_ini 是同一个思路，
但一次能改多个键、不碰磁盘，方便测试。
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def _line_key(line: str) -> str:
    """`api_key = xxx` → `api_key`；注释行/无等号行返回空串。"""
    body = line.strip()
    if not body or body.startswith((';', '#')) or '=' not in body:
        return ''
    return body.split('=', 1)[0].strip()


def _is_section(line: str) -> bool:
    body = line.strip()
    return body.startswith('[') and body.endswith(']')


def set_value(text: str, section: str, key: str, value: str) -> str:
    """把 [section] 的 key 改成 value，别的内容一个字符都不动。

    三种情况跟 panel.update_config 一致：
      ① 段和键都在   → 换掉那一行
      ② 段在、键不在 → 插到该段最后一个有效行后面（**不新建段**）
      ③ 段都没有     → 才在文件末尾追加整个段
    """
    lines = text.splitlines()
    out: list[str] = []
    cur = ''
    done = False
    section_seen = False
    insert_at = -1

    for line in lines:
        if _is_section(line):
            # 到下一个段了还没找到这个键 → 补在该段末尾
            if cur == section and not done:
                out.insert(insert_at if insert_at >= 0 else len(out),
                           f'{key} = {value}')
                done = True
            cur = line.strip()[1:-1].strip()
            out.append(line)
            if cur == section:
                section_seen = True
                insert_at = len(out)          # 段头之后就是第一个合法插入点
            continue

        if cur == section and not done:
            if _line_key(line) == key:
                out.append(f'{key} = {value}')
                done = True
                continue
            if line.strip() and not line.strip().startswith((';', '#')):
                insert_at = len(out) + 1      # 每遇到有效行就往后挪
        out.append(line)

    if not done and section_seen:
        out.insert(insert_at if insert_at >= 0 else len(out),
                   f'{key} = {value}')
        done = True

    if not done:
        # 真的没有这个段
        if out and out[-1].strip():
            out.append('')
        out.append(f'[{section}]')
        out.append(f'{key} = {value}')

    return '\n'.join(out) + '\n'


def set_many(text: str, updates) -> str:
    """按顺序改一批 (section, key, value)。"""
    for section, key, value in updates:
        text = set_value(text, section, key, value)
    return text


def write_text_atomic(path: Path | str, text: str) -> None:
    """先写同目录临时文件再换过去。写到一半断电也不留半份配置。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.ini-', suffix='.tmp',
                               dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
