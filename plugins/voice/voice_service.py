# -*- coding: utf-8 -*-
"""语音合成：把文字变成 mp3 字节，交给 OneBot 当 `record` 段发出去。

为什么复用 voice\\ 那套
----------------------
`voice/tts_engine.py` 已经调通了 CosyVoice（阿里云百炼）和 Edge TTS 两条路，
还有语气/语速/instruct 的调参。这里只包一层：找到它、给默认参数、
把结果读成字节，不重复造轮子。

配置在 `voice/config.ini`，跟旧版共用一份 Key。
找不到那个目录时自动退回 Edge TTS（免费，但音色生硬）。
"""

from __future__ import annotations

import configparser
import importlib.util
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent        # wanxiangge\
VOICE_DIR = HERE.parent / 'voice'

# 默认语速：CosyVoice 的 speech_rate 是倍数，0.95 略慢，像说话
DEFAULT_RATE = 0.95


def _engine():
    """把 voice/tts_engine.py 按文件路径加载，避免改 sys.path 污染。"""
    path = VOICE_DIR / 'tts_engine.py'
    if not path.exists():
        return None
    try:
        spec = importlib.util.spec_from_file_location('qq_voice_tts', path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules.setdefault('qq_voice_tts', mod)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


def _read_ini() -> configparser.ConfigParser:
    """直接读 voice/config.ini。

    不再依赖 tts_engine.py 是否存在——发行包里没有 voice 目录时，
    「关闭语音」这类设置在配置页保存了也得能读到。
    """
    cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
    try:
        cfg.read(VOICE_DIR / 'config.ini', encoding='utf-8')
    except Exception:
        pass
    return cfg


def config() -> dict:
    """读 voice/config.ini 里用得到的几项，缺省值都能跑。"""
    cfg = _read_ini()
    data = dict(mode='auto', voice='', instruct='', engine='', max_chars=500,
                fallback=True)

    def get(section: str, key: str, default: str = '') -> str:
        return (cfg.get(section, key, fallback=default) or '').strip()

    mode = get('general', 'mode', 'auto').lower()
    data['mode'] = mode if mode in ('auto', 'edge', 'off') else 'auto'
    data['voice'] = get('aliyun', 'voice')
    data['instruct'] = get('aliyun', 'instruct')
    data['engine'] = get('aliyun', 'model')
    try:
        data['fallback'] = cfg.getboolean('general', 'fallback_edge_tts',
                                          fallback=True)
        data['max_chars'] = cfg.getint('general', 'max_chars', fallback=500)
    except Exception:
        pass
    return data


def available() -> tuple[bool, str]:
    """能不能合成。返回 (能不能, 说明)。"""
    mode = config()['mode']
    if mode == 'off':
        return False, '语音已关闭（配置页「语音合成」）'
    try:
        import edge_tts  # noqa: F401
        edge = True
    except ImportError:
        edge = False
    if mode == 'edge':
        return (True, 'Edge TTS') if edge else (False, '没装 edge-tts')
    if _engine() is not None and (edge or _cosy_ready()):
        return True, 'CosyVoice' if _cosy_ready() else 'Edge TTS'
    if edge:
        return True, 'Edge TTS'
    return False, '既没有 voice/tts_engine.py，也没装 edge-tts'


def _cosy_ready() -> bool:
    eng = _engine()
    if eng is None:
        return False
    try:
        import dashscope  # noqa: F401
    except ImportError:
        return False
    return bool(eng.has_aliyun_key())


def synthesize(text: str, *, rate: float = DEFAULT_RATE) -> bytes:
    """合成一段语音，返回 mp3 字节。失败抛 RuntimeError。"""
    text = (text or '').strip()
    if not text:
        raise RuntimeError('没有要念的内容')
    cfg = config()
    if cfg.get('mode') == 'off':
        raise RuntimeError('语音已关闭（配置页「语音合成」）')
    limit = max(50, int(cfg.get('max_chars') or 500))
    text = text[:limit]

    eng = _engine()
    if cfg.get('mode') != 'edge' and eng is not None and _cosy_ready():
        tmp = Path(tempfile.mkdtemp()) / 'voice.mp3'
        try:
            eng.synth_cosyvoice(
                text, tmp, voice=cfg['voice'] or 'longanrou_v3',
                instruct=cfg['instruct'], model=cfg['engine'] or 'cosyvoice-v3-flash',
                speech_rate=rate)
            if tmp.exists() and tmp.stat().st_size:
                return tmp.read_bytes()
        except Exception:
            if not cfg.get('fallback'):
                raise
        finally:
            try:
                tmp.unlink()
                tmp.parent.rmdir()
            except OSError:
                pass

    # 兜底：Edge TTS（免费）
    try:
        import edge_tts
    except ImportError as exc:
        raise RuntimeError('语音合成不可用：没装 dashscope / edge-tts') from exc

    import asyncio

    async def _run(path: Path) -> None:
        await edge_tts.Communicate(text, 'zh-CN-XiaoxiaoNeural',
                                   rate='-5%').save(str(path))

    tmp = Path(tempfile.mkdtemp()) / 'voice.mp3'
    try:
        asyncio.run(_run(tmp))
        if not tmp.exists() or not tmp.stat().st_size:
            raise RuntimeError('Edge TTS 没返回音频')
        return tmp.read_bytes()
    finally:
        try:
            tmp.unlink()
            tmp.parent.rmdir()
        except OSError:
            pass


def record_segment(audio: bytes) -> dict:
    """OneBot v11 的 record 消息段（base64 直传，不需要落盘路径）。"""
    import base64

    return {'type': 'record',
            'data': {'file': 'base64://' + base64.b64encode(audio).decode()}}
