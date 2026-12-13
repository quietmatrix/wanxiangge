"""合成 TTS 后端：CosyVoice（阿里云百炼，收费、情感指令）优先，Edge TTS 兜底。

配置来自 voice/config.ini：
    [aliyun] api_key / voice / instruct / workspace_id
    [general] fallback_edge_tts / max_chars

不填 api_key 就走 Edge TTS。

CosyVoice 走 dashscope SDK 的 WebSocket 协议（不是普通 HTTP）。
官方文档：https://help.aliyun.com/zh/model-studio/cosyvoice-python-sdk
"""
import configparser
import os
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parent / "config.ini"

CONFIG_TEMPLATE = """[aliyun]
api_key =
voice = longxiaochun
instruct = 用温柔、安抚的语气，语速偏慢，像在跟人说别急
# 业务空间 ID，从控制台「业务空间」复制；留空则用默认域名
workspace_id =

[general]
fallback_edge_tts = true
max_chars = 500
"""


def load_config() -> configparser.ConfigParser:
    cfg = configparser.ConfigParser()
    if not CONFIG_PATH.exists():
        CONFIG_PATH.write_text(CONFIG_TEMPLATE, encoding="utf-8")
    cfg.read(CONFIG_PATH, encoding="utf-8")
    return cfg


def has_aliyun_key() -> bool:
    cfg = load_config()
    return bool(cfg.get("aliyun", "api_key", fallback="").strip())


def synth_cosyvoice(text: str, out_path: Path, *, voice: str, instruct: str,
                    model: str = "cosyvoice-v3-flash",
                    speech_rate: float = 1.0, pitch_rate: float = 1.0) -> None:
    """CosyVoice 合成。需要百炼 API Key 和余额。失败抛异常，由调用方决定回退。

    注意：cosyvoice-v3-plus 不支持 instruction（指令控制），会报 428。
    情绪靠 speech_rate / pitch_rate 调，instruction 只对支持的模型传。
    """
    try:
        import dashscope
        from dashscope.audio.tts_v2 import SpeechSynthesizer
    except ImportError as exc:
        raise RuntimeError("缺少 dashscope：python -m pip install dashscope -i https://mirrors.aliyun.com/pypi/simple/") from exc

    cfg = load_config()
    api_key = cfg.get("aliyun", "api_key", fallback="").strip()
    if not api_key:
        raise RuntimeError("没有配置 CosyVoice 的 api_key")

    dashscope.api_key = api_key
    workspace_id = cfg.get("aliyun", "workspace_id", fallback="").strip()
    if workspace_id:
        # 业务空间专属域名，比公共域名更稳
        dashscope.base_websocket_api_url = (
            f"wss://{workspace_id}.cn-beijing.maas.aliyuncs.com/api-ws/v1/inference"
        )

    kwargs = dict(model=model, voice=voice, speech_rate=speech_rate, pitch_rate=pitch_rate)
    # 只有 v3.5 / v2 等支持的模型才传 instruction；v3-plus 传了会 428
    if instruct and model not in ("cosyvoice-v3-plus", "cosyvoice-v3-flash"):
        kwargs["instruction"] = instruct

    synthesizer = SpeechSynthesizer(**kwargs)
    audio = synthesizer.call(text)
    if not audio:
        resp = None
        try:
            resp = synthesizer.get_response()
        except Exception:  # noqa: BLE001
            pass
        raise RuntimeError(f"CosyVoice 没返回音频：{str(resp)[:300]}")

    out_path.write_bytes(audio)


def synth_fallback_edge(text: str, out_path: Path, rate: str, pitch: str, volume: str) -> str:
    """Edge TTS（免费）。返回实际用的 voice 名。"""
    try:
        import edge_tts
    except ImportError as exc:
        raise RuntimeError("缺少 edge-tts") from exc
    import asyncio

    voice = "zh-CN-XiaoxiaoNeural"

    async def _run():
        await edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, volume=volume).save(str(out_path))

    asyncio.run(_run())
    return voice
