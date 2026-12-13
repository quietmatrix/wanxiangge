# -*- coding: utf-8 -*-
"""群里的「/关键词」快捷回复，包括语音。

两类命令
--------
1. **文字**（type=text）：`/rule` → 直接发预设的群规则，不经过模型。
2. **语音**（type=voice）：mode 可选两种
   - `once`   单次：`/talk 你好呀` → 这条用语音说；不带内容就用固定文案；
   - `toggle` 切换：`/talk` 开/关语音模式，开启后**所有回复都用语音**。
     也认 `/talk on`、`/talk off`。

内容为什么不让用户在控制台改
---------------------------
需求是「执行内容固定，只改触发关键词」。内容放在
`实例\\<号>\\快捷回复\\<id>.txt`，要换就改文件；控制台只暴露关键词、
以及语音命令的「单次 / 切换」选择。

文件结构
--------
    实例\\知镜\\快捷回复\\
    ├── config.json     {"commands": [{"id":"rule","keyword":"rule","enabled":true}]}
    ├── state.json      {"conversations": {"<群号>": {"voice": true}}}
    ├── 群规则.txt       文字命令发出去的内容
    └── 语音.txt         语音命令不带内容时念的文案

config 管命令，state 管每个群当前是不是语音模式。分开存是因为
runner 每轮都在读/写 state，而 config 只在控制台改，混在一起会互相覆盖。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

DIR_NAME = '快捷回复'

# 内置命令。id 和内容文件是固定的，用户在控制台只能改 keyword / 语音模式。
DEFAULT_CONTENT = {
    'rule': '''【群规则】

1. 打城：开打前先建集结前哨，等人到齐再出发。打完 12 小时内把战报发给自己的队长，战报要写清目标（哪座城/哪个前哨站/哪片空间站）。
2. 请假：打城、会战要请假，提前一天报给小队长。
3. 配舰、舰船、模块的问题问知镜；群务、考勤、战报问鉴镜。
4. 群平时是备战状态，没被点到不催战报。
5. 有争议找管理，别在群里对线。''',
    'talk': '在的，我在。',
}

DEFAULT_COMMANDS = [
    dict(id='rule', label='群规则', keyword='rule', enabled=True,
         type='text', mode='text', content_file='群规则.txt'),
    dict(id='talk', label='语音', keyword='talk', enabled=True,
         type='voice', mode='once', content_file='语音.txt'),
    # 管理员群的「附加要求」：/require 1 指令（一次性） 或 /require 2 指令（并入群要求）
    dict(id='require', label='管理员要求', keyword='require', enabled=True,
         type='admin', mode='once', content_file=''),
    # 管理员在群里下指令：/群指令 内容，执行结果同时回群和私聊
    dict(id='group_command', label='群指令', keyword='群指令', enabled=True,
         type='admin', mode='once', content_file=''),
]

# 一条消息最多触发一次；同一个群里同一个文字命令 8 秒内不重复发。
# 不是防人，是防自己：机器人自己发出去的内容若含 /rule，会自激。
COOLDOWN_SECONDS = 8.0

# 切换型语音命令不设冷却：`/talk on` 之后 2 秒内又想关掉是正常操作，
# 拦了会让人以为按钮坏了。它也不会自激——回执是「语音模式：开」，
# 里面没有 /talk，机器人自己那条又被 is_self 跳过。
NO_COOLDOWN = 0.0

VOICE_MODES = ('once', 'toggle')
MODE_LABEL = {'once': '单次', 'toggle': '切换'}

# /require 的模式词：1=一次性（下一条），2=并入群要求（每次都注入）
_REQUIRE_ONCE = ('1', 'once', '一次', '一次性', '临时', '这条')
_REQUIRE_KEEP = ('2', 'always', 'persist', '每次', '一直', '永久', '注入', '群要求')

# 切换型命令认的开关词
_ON_WORDS = ('on', '开', '开启', '打开')
_OFF_WORDS = ('off', '关', '关闭', '关掉')


def parse_require(rest: str) -> tuple[str, str]:
    """拆 `/require` 后面的内容：返回 (mode, text)。

    mode:
      - 'once'    ← 1 / once / 一次性 / 临时（不带也默认这个）
      - 'persist' ← 2 / always / 每次 / 永久 / 注入 / 群要求

    例：
      /require 1 不要提舰船等级  → ('once', '不要提舰船等级')
      /require 2 不要发语音      → ('persist', '不要发语音')
      /require 不要发语音        → ('once', '不要发语音')
    """
    text = (rest or '').strip()
    if not text:
        return 'once', ''
    head, sep, tail = text.partition(' ')
    token = head.lower().strip('。．.!！,，:：')
    if token in _REQUIRE_ONCE:
        return 'once', tail.strip()
    if token in _REQUIRE_KEEP:
        return 'persist', tail.strip()
    return 'once', text


def _split_token(text: str) -> tuple[str, str]:
    """把 `/rule 后面的东西` 拆成 (斜杠后的词, 剩余)。

    全角斜杠、前后空格都认。返回的词去掉尾部标点。

    开头允许有 @某人、[CQ:at,...] 这类前缀——群里习惯先 @ 再发命令，
    如果要求「第一个字符必须是 /」，@ 一下就匹配不上了（实测踩过：
    第一次 /rule 没反应，因为前面带了 @）。
    """
    s = (text or '').strip()
    # 去掉开头的 @mention / CQ 码 / 全角空格。
    # 三种写法都见过：`@123456 /rule`、`@123456/rule`（没空格）、`@知镜 /rule`。
    s = re.sub(r'^(?:\s|@\d+|@[^\s/]+(?=\s)|\[CQ:[^\]]+\])+', '', s).strip()
    if not s or s[0] not in '/／':
        return '', ''
    body = s[1:]
    m = re.match(r'^([^\s]+)\s*(.*)$', body, re.S)
    if not m:
        return '', ''
    token = m.group(1).strip('。．.!！?？,，:：')
    return token.lower(), m.group(2)


class QuickReply:
    def __init__(self, base_dir: Path | str):
        self.root = Path(base_dir) / DIR_NAME
        self.config_path = self.root / 'config.json'
        self.state_path = self.root / 'state.json'
        self._cache: tuple[float, list[dict]] | None = None
        self._last: dict[tuple[str, str], float] = {}
        self._state: dict | None = None

    # ---- 初始化 ----
    def ensure_defaults(self) -> None:
        """目录、config.json、内容文件，缺什么补什么。"""
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError:
            return

        stored: dict[str, dict] = {}
        if self.config_path.exists():
            try:
                raw = json.loads(self.config_path.read_text('utf-8-sig'))
                for item in (raw.get('commands') or []):
                    if isinstance(item, dict) and item.get('id'):
                        stored[str(item['id'])] = item
            except (OSError, ValueError):
                stored = {}

        changed = False
        for default in DEFAULT_COMMANDS:
            cid = default['id']
            if cid not in stored:
                stored[cid] = dict(id=cid, keyword=default['keyword'],
                                   enabled=True)
                changed = True
            # 内容文件：没有就用内置默认值落一份，之后用户改文件就行
            # admin 类型没有固定内容（指令随消息给），跳过
            name = default.get('content_file') or ''
            cf = self.root / name if name else None
            if cf is not None and not cf.exists():
                cf.write_text(DEFAULT_CONTENT.get(cid, ''), 'utf-8')

        if changed or not self.config_path.exists():
            self._write([stored[d['id']] for d in DEFAULT_COMMANDS])

        # 清掉不在内置列表里的孤儿条目？（先不删，保留未知 id 无害）
        self._cache = None

    def _read_stored(self) -> dict[str, dict]:
        stored: dict[str, dict] = {}
        if self.config_path.exists():
            try:
                raw = json.loads(self.config_path.read_text('utf-8-sig'))
                for item in (raw.get('commands') or []):
                    if isinstance(item, dict) and item.get('id'):
                        stored[str(item['id'])] = item
            except (OSError, ValueError):
                pass
        return stored

    def _write(self, commands: list[dict]) -> None:
        payload = dict(version=2, commands=[
            dict(id=c['id'], keyword=c.get('keyword', ''),
                 enabled=bool(c.get('enabled', True)),
                 **({'mode': c['mode']} if c.get('mode') else {}))
            for c in commands
        ])
        try:
            tmp = self.config_path.with_suffix('.json.tmp')
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                           'utf-8')
            tmp.replace(self.config_path)
        except OSError:
            pass
        self._cache = None

    # ---- 读取 ----
    def commands(self) -> list[dict]:
        """合并内置定义和用户改过的关键词/模式。按 config.json 的 mtime 缓存。"""
        try:
            mtime = self.config_path.stat().st_mtime
        except OSError:
            mtime = 0.0
        if self._cache and self._cache[0] == mtime:
            return [dict(c) for c in self._cache[1]]

        stored = self._read_stored()
        out = []
        for default in DEFAULT_COMMANDS:
            cid = default['id']
            conf = stored.get(cid) or {}
            name = default.get('content_file') or ''
            cf = self.root / name if name else None
            try:
                content = (cf.read_text('utf-8').strip()
                           if cf is not None else '')
            except OSError:
                content = DEFAULT_CONTENT.get(cid, '').strip()
            mode = str(conf.get('mode') or default['mode'])
            if default['type'] == 'voice' and mode not in VOICE_MODES:
                mode = 'once'
            out.append(dict(
                id=cid,
                label=default['label'],
                keyword=str(conf.get('keyword') or default['keyword']).strip(),
                enabled=bool(conf.get('enabled', True)),
                type=default['type'],
                mode=mode,
                content=content,
                content_file=str(cf),
            ))
        self._cache = (mtime, out)
        return [dict(c) for c in out]

    # ---- 语音模式状态 ----
    def _load_state(self) -> dict:
        try:
            raw = json.loads(self.state_path.read_text('utf-8-sig'))
            if isinstance(raw, dict):
                return raw
        except (OSError, ValueError):
            pass
        return {'conversations': {}}

    def voice_on(self, conversation_id: str) -> bool:
        """这个群现在是不是语音模式。每轮都读，保证控制台/别的进程改的能生效。"""
        st = self._load_state()
        conv = (st.get('conversations') or {}).get(str(conversation_id)) or {}
        return bool(conv.get('voice'))

    def set_voice(self, conversation_id: str, on: bool) -> bool:
        st = self._load_state()
        convs = st.setdefault('conversations', {})
        entry = convs.setdefault(str(conversation_id), {})
        entry['voice'] = bool(on)
        entry['updated'] = int(time.time())
        try:
            tmp = self.state_path.with_suffix('.json.tmp')
            tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2),
                           'utf-8')
            tmp.replace(self.state_path)
        except OSError:
            pass
        return bool(on)

    def toggle_voice(self, conversation_id: str) -> bool:
        return self.set_voice(conversation_id, not self.voice_on(conversation_id))

    # ---- 匹配 ----
    def match(self, text: str, conversation_id: str = '') -> dict | None:
        """这条消息是不是某个快捷命令。命中返回命令（带 content 和 rest）。

        匹配规则：`/关键词` 必须独占第一个词。`/rule`、`/RULE`、全角斜杠都认；
        `/rules` 不算（避免误触）。`rest` 是关键词后面的内容：
        语音单次模式拿它当要念的话，切换模式拿它判断 on/off。
        """
        token, rest = _split_token(text)
        if not token:
            return None
        for cmd in self.commands():
            if not cmd['enabled'] or not cmd['keyword']:
                continue
            if token != cmd['keyword'].lower():
                continue
            # 内容要求按类型区分：
            #   文字      → 必须有内容，空了宁可不回
            #   语音单次  → 关键词后面的文字也算内容，两样都没有才不回
            #   语音切换  → **完全不需要内容**，它只做开关
            if cmd['type'] == 'text':
                if not cmd['content']:
                    return None
            elif cmd['type'] == 'admin':
                if not rest:
                    return None
            elif cmd.get('mode') == 'toggle':
                pass
            elif not (cmd['content'] or rest):
                return None
            keep = (NO_COOLDOWN
                    if cmd.get('mode') == 'toggle' or cmd['type'] == 'admin'
                    else COOLDOWN_SECONDS)
            key = (conversation_id, cmd['id'])
            now = time.time()
            if keep > 0:
                last = self._last.get(key, 0.0)
                if now - last < keep:
                    return dict(cmd, _cooling=True, rest=rest)
                self._last[key] = now
            return dict(cmd, rest=rest)
        return None

    # ---- 控制台 ----
    def set_keyword(self, cid: str, keyword: str) -> str:
        """只改关键词。会做基本校验，返回最终生效的关键词。

        校验：去掉首尾空格和开头的斜杠；不能有空格、斜杠；
        不能和别的命令重名；空的话退回默认值。
        """
        keyword = (keyword or '').strip().lstrip('/／').strip()
        keyword = re.sub(r'\s+', '', keyword)
        if not keyword:
            for default in DEFAULT_COMMANDS:
                if default['id'] == cid:
                    keyword = default['keyword']
                    break
        commands = self.commands()
        for cmd in commands:
            if cmd['id'] != cid and cmd['keyword'].lower() == keyword.lower():
                raise ValueError(f'关键词「{keyword}」已经被「{cmd["label"]}」占用')

        stored = self._read_stored()
        for cmd in commands:
            stored.setdefault(cmd['id'], dict(id=cmd['id'],
                                              keyword=cmd['keyword'],
                                              enabled=cmd['enabled']))
        stored.setdefault(cid, dict(id=cid))
        stored[cid].update(keyword=keyword, enabled=True)
        self._write([stored[d['id']] for d in DEFAULT_COMMANDS if d['id'] in stored]
                    + [v for k, v in stored.items()
                       if k not in {d['id'] for d in DEFAULT_COMMANDS}])
        return keyword

    def set_mode(self, cid: str, mode: str) -> str:
        """改语音命令的模式：once（单次）/ toggle（切换）。"""
        mode = (mode or '').strip().lower()
        if mode not in VOICE_MODES:
            raise ValueError(f'模式只能是 {" / ".join(VOICE_MODES)}')
        default = next((d for d in DEFAULT_COMMANDS if d['id'] == cid), None)
        if default is None:
            raise ValueError(f'没有这个命令：{cid}')
        if default['type'] != 'voice':
            raise ValueError('只有语音命令有单次/切换')

        commands = self.commands()
        stored = self._read_stored()
        for cmd in commands:
            stored.setdefault(cmd['id'], dict(id=cmd['id'],
                                              keyword=cmd['keyword'],
                                              enabled=cmd['enabled']))
        stored.setdefault(cid, dict(id=cid, keyword=default['keyword']))
        stored[cid]['mode'] = mode
        self._write([stored[d['id']] for d in DEFAULT_COMMANDS if d['id'] in stored]
                    + [v for k, v in stored.items()
                       if k not in {d['id'] for d in DEFAULT_COMMANDS}])
        return mode

    def reset_keyword(self, cid: str) -> str:
        for default in DEFAULT_COMMANDS:
            if default['id'] == cid:
                return self.set_keyword(cid, default['keyword'])
        return ''


def reply_text(cmd: dict, max_chars: int = 1800) -> str:
    """文字命令真正发出去的内容。太长截断——QQ 单条有上限，撑爆会整个发不出去。"""
    text = (cmd.get('content') or '').strip()
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip() + '\n…（内容太长，剩下的去控制台看）'


def voice_arg(cmd: dict) -> str:
    """语音单次模式要念的话：关键词后面的内容优先，没有就用固定文案。"""
    return ((cmd.get('rest') or '').strip() or (cmd.get('content') or '').strip())


def voice_switch(cmd: dict, current: bool) -> bool | None:
    """切换模式这次是开还是关。返回 None 表示参数不认识。

    `/talk`（不带参数）→ 反着来；`/talk on` → 开；`/talk off` → 关。
    """
    arg = (cmd.get('rest') or '').strip().lower()
    if not arg:
        return not current
    if arg in _ON_WORDS:
        return True
    if arg in _OFF_WORDS:
        return False
    return None


def onebot_request(kind: str, peer: str, text: str) -> tuple[str, dict]:
    """快捷回复直接走 OneBot 发送时用的 action 和 body。

    不经过 Tulpa 的 plan/send 两段式，也不做换行拆条：
    内容原样一条发出去，多行就是一条多行消息。
    """
    if kind == 'direct':
        return 'send_private_msg', {'user_id': int(peer), 'message': text}
    return 'send_group_msg', {'group_id': int(peer), 'message': text}


def onebot_voice_request(kind: str, peer: str, segment: dict) -> tuple[str, dict]:
    """语音走同一条直发通道，message 换成 record 段。"""
    if kind == 'direct':
        return 'send_private_msg', {'user_id': int(peer), 'message': [segment]}
    return 'send_group_msg', {'group_id': int(peer), 'message': [segment]}


def main(argv: list[str] | None = None) -> int:
    """命令行查/改：python -m wanxiangge.quick_reply [--dir ...] [--set id kw]"""
    import argparse

    ap = argparse.ArgumentParser(description='快捷回复')
    ap.add_argument('--dir', default='实例/鉴镜', help='实例目录')
    ap.add_argument('--set', nargs=2, metavar=('ID', 'KEYWORD'))
    ap.add_argument('--mode', nargs=2, metavar=('ID', 'MODE'),
                    help='改语音命令模式：once / toggle')
    ap.add_argument('--test', metavar='TEXT', help='测试一条消息命中什么')
    args = ap.parse_args(argv)

    q = QuickReply(Path(args.dir))
    q.ensure_defaults()
    if args.set:
        cid, kw = args.set
        print('已改：', cid, '->', q.set_keyword(cid, kw))
    if args.mode:
        cid, mode = args.mode
        print('已改模式：', cid, '->', q.set_mode(cid, mode))
    if args.test:
        hit = q.match(args.test)
        print('命中：', hit and (hit['label'], hit['id'], hit.get('mode')))
    for cmd in q.commands():
        extra = f"，{MODE_LABEL.get(cmd['mode'], cmd['mode'])}" if cmd['type'] == 'voice' else ''
        print(f"/{cmd['keyword']}  →  {cmd['label']}{extra}"
              f"（{len(cmd['content'])} 字，内容 {cmd['content_file']}）")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
