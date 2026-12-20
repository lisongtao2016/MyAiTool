"""配置加载：config.toml -> 强类型 dataclass。"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, TypeVar

# src/gscy/config.py -> 项目根目录
ROOT = Path(__file__).resolve().parents[2]


@dataclass
class VadConfig:
    model: str = "models/vad/silero_vad.onnx"
    threshold: float = 0.5
    min_silence_duration: float = 0.55
    min_speech_duration: float = 0.25
    max_speech_duration: float = 12.0
    window_size: int = 512
    num_threads: int = 1


@dataclass
class AudioConfig:
    # 输入设备名称子串；留空表示系统默认输入设备
    zh_input: str = ""
    ja_input: str = ""
    # 播报输出设备名称子串；留空表示系统默认输出设备
    output: str = ""


@dataclass
class CapsWriterConfig:
    url: str = "ws://127.0.0.1:6016"
    autostart: bool = True
    server_dir: str = "vendor/CapsWriter-Offline"
    start_timeout: float = 120.0
    stop_on_exit: bool = False
    seg_duration: float = 6.0
    seg_overlap: float = 1.0
    language: str = "zh"


@dataclass
class SenseVoiceConfig:
    # 必须是通用多语言版 2024-07-17（2025-09-09 是粤语微调版，日语识别不可用）
    model_dir: str = (
        "models/asr/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
    )
    language: str = "ja"
    num_threads: int = 4
    use_itn: bool = True


@dataclass
class OllamaConfig:
    host: str = "http://127.0.0.1:11434"
    model: str = "gemma4:12b"
    think: bool = False
    temperature: float = 0.2
    num_predict: int = 256
    num_ctx: int = 2048
    # 首次调用需等待 Ollama 加载模型，超时给足一些
    timeout: float = 120.0
    keep_alive: str = "30m"


@dataclass
class OpenAIConfig:
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-4o-mini"
    temperature: float = 0.2
    timeout: float = 30.0


@dataclass
class MTConfig:
    # engine: ollama | openai | echo
    engine: str = "ollama"
    ollama: OllamaConfig = field(default_factory=OllamaConfig)
    openai: OpenAIConfig = field(default_factory=OpenAIConfig)


@dataclass
class TTSConfig:
    # engine: kokoro | none
    #   kokoro 模式下：中文用 Kokoro（仅支持中/英），日语用 Supertonic 3（支持 ja）
    engine: str = "kokoro"
    # 中文 TTS（Kokoro multi-lang v1.1）
    zh_model_dir: str = "models/tts/kokoro-int8-multi-lang-v1_1"
    zh_voice: int = 47
    # 日语 TTS（Supertonic 3，31 种语言）
    ja_model_dir: str = "models/tts/sherpa-onnx-supertonic-3-tts-int8-2026-05-11"
    ja_voice: int = 0
    # Supertonic 去噪步数（越大越慢、音质略好）
    ja_num_steps: int = 8
    speed: float = 1.0
    num_threads: int = 2
    playback: bool = True


@dataclass
class AppConfig:
    sample_rate: int = 16000
    log_dir: str = "logs"
    audio: AudioConfig = field(default_factory=AudioConfig)
    vad: VadConfig = field(default_factory=VadConfig)
    capswriter: CapsWriterConfig = field(default_factory=CapsWriterConfig)
    sensevoice: SenseVoiceConfig = field(default_factory=SenseVoiceConfig)
    mt: MTConfig = field(default_factory=MTConfig)
    tts: TTSConfig = field(default_factory=TTSConfig)

    def resolve(self, relative: str) -> Path:
        """把配置里的相对路径解析为项目根目录下的绝对路径。"""
        p = Path(relative)
        return p if p.is_absolute() else ROOT / p


T = TypeVar("T")


def _fill(cls: type[T], data: dict[str, Any] | None) -> T:
    """把 dict 合并进 dataclass，未出现的字段保留默认值。"""
    data = dict(data or {})
    known = {f.name for f in fields(cls)}
    unknown = set(data) - known
    if unknown:
        raise KeyError(f"{cls.__name__} 存在未知配置项: {sorted(unknown)}")
    return cls(**data)


def load_config(path: str | Path | None = None) -> AppConfig:
    """读取 TOML 配置；文件不存在时返回全默认配置。"""
    cfg_path = Path(path) if path else ROOT / "config.toml"
    if not cfg_path.exists():
        return AppConfig()
    with cfg_path.open("rb") as f:
        raw = tomllib.load(f)

    audio = _fill(AudioConfig, raw.get("audio"))
    vad = _fill(VadConfig, raw.get("vad"))
    capswriter = _fill(CapsWriterConfig, raw.get("capswriter"))
    sensevoice = _fill(SenseVoiceConfig, raw.get("sensevoice"))
    tts = _fill(TTSConfig, raw.get("tts"))

    mt_raw = dict(raw.get("mt") or {})
    ollama = _fill(OllamaConfig, mt_raw.pop("ollama", None))
    openai_cfg = _fill(OpenAIConfig, mt_raw.pop("openai", None))
    mt = _fill(MTConfig, mt_raw)
    mt.ollama = ollama
    mt.openai = openai_cfg

    general = dict(raw.get("general") or {})
    sample_rate = int(general.pop("sample_rate", 16000))
    log_dir = str(general.pop("log_dir", "logs"))
    if general:
        raise KeyError(f"[general] 存在未知配置项: {sorted(general)}")
    unknown_sections = set(raw) - {
        "general", "audio", "vad", "capswriter", "sensevoice", "mt", "tts",
    }
    if unknown_sections:
        raise KeyError(f"config.toml 存在未知配置段: {sorted(unknown_sections)}")

    return AppConfig(
        sample_rate=sample_rate,
        log_dir=log_dir,
        audio=audio,
        vad=vad,
        capswriter=capswriter,
        sensevoice=sensevoice,
        mt=mt,
        tts=tts,
    )
