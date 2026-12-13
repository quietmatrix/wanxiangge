# -*- coding: utf-8 -*-
"""wanxiangge —— 让一个 QQ 号在群里自动接话。

模块分工：
    mcp_client.py       跟 Tulpa 说话的唯一通道
    llm.py              调模型，支持一轮内多次工具调用
    config.py           读 config.ini
    runner.py           主循环：等消息 → 让模型决定 → 发出去
    context/            上下文来源（tulpa / local / both / tulpa+summary）
    tulpa_launcher.py   打包版里负责起停 Tulpa
"""

__version__ = '0.1.5-alpha'
__build__ = '20261122'
__all__ = ['mcp_client', 'llm', 'config', 'runner', 'context', 'tulpa_launcher']
