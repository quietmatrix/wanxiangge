# -*- coding: utf-8 -*-
"""管理员指令队列。

控制台和 QQ 私聊是两条入口，走同一条处理路径：

    ① 指令写进 <实例>\\data\\指令\\inbox\\<id>.json
    ② 正在跑的 runner 认领（原子 rename，谁先抢到谁处理）
    ③ 处理完写 outbox\\<id>.json，控制台读它

为什么用文件而不是 IPC
----------------------
runner 是独立进程，控制台是另一个进程。能选的只有 socket、命名管道、
文件三样。文件最笨也最稳：

  - 进程被杀、重启，指令不丢（inbox 里还在）
  - 出问题可以直接打开看，不用挂调试器
  - 不需要两边同时在线——先下指令、后启动程序也能生效

原子性
------
submit 先写临时文件再 os.replace，认领也是 os.replace。
读的一方永远看不到写了一半的 json，两个进程同时认领也只有一个能抢到。
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

DIR_NAME = '指令'


class InstructionQueue:
    def __init__(self, base_dir: Path | str):
        self.root = Path(base_dir) / DIR_NAME
        self.inbox = self.root / 'inbox'
        self.working = self.root / 'working'
        self.outbox = self.root / 'outbox'

    def _ensure(self) -> None:
        for d in (self.inbox, self.working, self.outbox):
            d.mkdir(parents=True, exist_ok=True)

    # ---- 控制台 / 私聊 都用这个入口 ----
    def submit(self, text: str, source: str = 'console', owner: str = '') -> str:
        text = (text or '').strip()
        if not text:
            raise ValueError('指令是空的')
        self._ensure()
        jid = f'{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}'
        data = dict(id=jid, text=text, source=source,
                    owner=owner, at=time.time())
        tmp = self.inbox / f'.{jid}.tmp'
        tmp.write_text(json.dumps(data, ensure_ascii=False), 'utf-8')
        os.replace(tmp, self.inbox / f'{jid}.json')
        return jid

    # ---- runner 侧 ----
    def claim(self) -> dict | None:
        """认领一条还没人处理的。没有就返回 None。

        认领靠**独占创建锁文件**（O_CREAT|O_EXCL），不靠 rename。
        实测 Windows 上多个线程同时对同一个文件 os.replace，会出现
        两边都「成功」的窗口，同一条指令被执行两次——「禁言」这种
        动作执行两遍不是闹着玩的。

        锁放在 working\\<id>.lock。进程处理到一半被杀，锁会留下，
        所以超过 10 分钟当作过期，允许重新认领。
        """
        try:
            files = sorted(self.inbox.glob('*.json'))
        except OSError:
            return None
        self._ensure()
        now = time.time()
        for p in files:
            lock = self.working / f'{p.stem}.lock'
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    if now - lock.stat().st_mtime > 600:
                        lock.unlink(missing_ok=True)    # 上个进程死在这儿了
                except OSError:
                    pass
                continue
            except OSError:
                continue
            os.close(fd)
            try:
                data = json.loads(p.read_text('utf-8'))
            except (OSError, json.JSONDecodeError):
                # 读不到就放回去下轮再试。**绝不删**——删了就丢指令。
                lock.unlink(missing_ok=True)
                continue
            try:
                p.unlink()
            except OSError:
                pass
            data['_lock'] = str(lock)
            return data
        return None

    def finish(self, jid: str, reply: str = '', ok: bool = True,
               error: str = '', text: str = '') -> None:
        self._ensure()
        data = dict(id=jid, reply=reply, ok=ok, error=error, at=time.time(),
                    text=text)
        p = self.outbox / f'{jid}.json'
        tmp = self.outbox / f'.{jid}.tmp'
        tmp.write_text(json.dumps(data, ensure_ascii=False), 'utf-8')
        os.replace(tmp, p)
        (self.working / f'{jid}.lock').unlink(missing_ok=True)

    # ---- 控制台侧 ----
    def result(self, jid: str, timeout: float = 0.0) -> dict | None:
        """等结果。timeout=0 表示只看一眼。"""
        p = self.outbox / f'{jid}.json'
        deadline = time.time() + max(0.0, timeout)
        while True:
            if p.exists():
                try:
                    return json.loads(p.read_text('utf-8'))
                except (OSError, json.JSONDecodeError):
                    return None
            if time.time() >= deadline:
                return None
            time.sleep(0.25)

    def pending(self) -> int:
        try:
            return len(list(self.inbox.glob('*.json')))
        except OSError:
            return 0
