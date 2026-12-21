"""配置加载：config.toml -> 强类型 dataclass。"""

from __future__ import annotations

import re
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


# CapsWriter 服务端可选的 ASR 引擎（见 vendor/CapsWriter-Offline/config_server.py）
#   sensevoice   最快，中文准确率一般
#   qwen_asr     准确率最高（Qwen3-ASR 大模型解码器，类豆包），需独显显存
#   fun_asr_nano 准确率/速度折中
#   paraformer   旧引擎，仅作保留
CAPSWRITER_MODEL_TYPES = ("sensevoice", "qwen_asr", "fun_asr_nano", "paraformer")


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
    # 服务端识别引擎，取值见 CAPSWRITER_MODEL_TYPES
    model_type: str = "sensevoice"


@dataclass
class SenseVoiceConfig:
    # 必须是通用多语言版 2024-07-17（2025-09-09 是粤语微调版，日语识别不可用）
    model_dir: str = (
        "models/asr/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
    )
    language: str = "ja"
    num_threads: int = 4
    use_itn: bool = True
    # 中文“边说边出字”草稿预览（复用同一 SenseVoice 模型，language=zh）：
    # 说话过程中每隔 interim_interval 秒刷新一次临时原文，只显示在字幕窗，不写 SRT
    interim: bool = True
    interim_interval: float = 0.8


@dataclass
class OllamaConfig:
    host: str = "http://127.0.0.1:11434"
    # 默认用专翻小模型：1.1GB，单句约 0.05~0.1s；大模型（如 gemma4:12b）在
    # 同时加载多个模型/显存吃紧时会反复换入换出，单句可能要 10~20s
    model: str = "demonbyron/HY-MT1.5-1.8B"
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


# 播报音色性别；每门语言按性别映射到一个默认音色 ID（见 tts.py 的 KOKORO_ZH_VOICES / SUPERTONIC_JA_VOICES）
TTS_GENDERS = ("female", "male")


@dataclass
class TTSConfig:
    # engine: kokoro | none
    #   kokoro 模式下：中文用 Kokoro（仅支持中/英），日语用 Supertonic 3（支持 ja）
    engine: str = "kokoro"
    # 中文 TTS（Kokoro multi-lang v1.1）
    zh_model_dir: str = "models/tts/kokoro-int8-multi-lang-v1_1"
    # 播报音色性别：female = 女声（Kokoro zf_083）/ male = 男声（Kokoro zm_009）
    zh_gender: str = "female"
    # 日语 TTS（Supertonic 3，31 种语言）
    ja_model_dir: str = "models/tts/sherpa-onnx-supertonic-3-tts-int8-2026-05-11"
    # 播报音色性别：female = 女声（F1）/ male = 男声（M1）
    ja_gender: str = "female"
    # Supertonic 去噪步数（越大越慢、音质略好）
    ja_num_steps: int = 8
    speed: float = 1.0
    num_threads: int = 2
    playback: bool = True
    # 分方向播报开关（按译文语言）：play_zh 控制“日→中”的中文播报；play_ja 控制“中→日”的日语播报。
    # false = 该方向只显示字幕，不合成也不播报译文（例如：我说中文播日语，对方日语只译成中文字幕、不播中文）
    play_zh: bool = True
    play_ja: bool = True


# 翻译方向模式：
#   zh2ja = 我说中文 -> 播放日语（只听中文麦克风）
#   ja2zh = 输入日语（对方/音源）-> 播放中文（只听日语输入设备）
#   both  = 双向同时（两路）
DIRECTION_MODES = ("zh2ja", "ja2zh", "both")

# 性能档位：按电脑配置选 高配 / 中配 / 低配（config.toml 的 [general] profile，界面“性能档位”下拉框可切换）。
# 档位只覆盖与内存/显存开销直接相关的 3 项，其余配置仍以 config.toml 为准：
#   [capswriter].model_type、[mt.ollama].model（仅 mt.engine = "ollama" 时）、[sensevoice].interim
# 翻译默认用专翻小模型 demonbyron/HY-MT1.5-1.8B（约 1.1 GB，单句约 0.05~0.1s）；需要更大模型可把
# [general] mt_model 设为已 pull 的模型（如 gemma4:12b），但多模型常驻或显存吃紧时会明显变慢。
PROFILE_LEVELS = ("high", "mid", "low")


@dataclass(frozen=True)
class ProfilePreset:
    """一个性能档位的预设：中文识别引擎、翻译模型、是否开“边说边出字”草稿。"""

    level: str
    label: str        # 界面显示名：高配 / 中配 / 低配
    hint: str         # 界面/文档里的适用硬件说明
    capswriter_model_type: str
    ollama_model: str
    ollama_model_size: str  # 仅用于提示（模型文件大小）
    interim: bool

    def describe(self) -> str:
        """一行说明，写在界面提示和日志里。"""
        return (
            f"{self.label}（{self.hint}）：中文识别 {self.capswriter_model_type}，"
            f"翻译模型 {self.ollama_model}（约 {self.ollama_model_size}），"
            f"逐字草稿 {'开' if self.interim else '关'}"
        )


PROFILES: dict[str, ProfilePreset] = {
    "high": ProfilePreset(
        level="high",
        label="高配",
        hint="独显（Vulkan）≥4G 显存 / 内存 ≥16G，识别最准",
        capswriter_model_type="qwen_asr",
        ollama_model="demonbyron/HY-MT1.5-1.8B",
        ollama_model_size="1.1 GB",
        interim=True,
    ),
    "mid": ProfilePreset(
        level="mid",
        label="中配",
        hint="16G 内存或 6~8G 独显",
        capswriter_model_type="sensevoice",
        ollama_model="qwen3:4b-instruct-2507-q4_K_M",
        ollama_model_size="2.5 GB",
        interim=True,
    ),
    "low": ProfilePreset(
        level="low",
        label="低配",
        hint="8G 内存、无独显也能跑，关闭逐字草稿",
        capswriter_model_type="sensevoice",
        ollama_model="demonbyron/HY-MT1.5-1.8B",
        ollama_model_size="1.1 GB",
        interim=False,
    ),
}


@dataclass
class AppConfig:
    sample_rate: int = 16000
    log_dir: str = "logs"
    # 翻译方向模式，取值见 DIRECTION_MODES
    direction: str = "zh2ja"
    # 性能档位，取值见 PROFILE_LEVELS；load_config 会调用 apply_profile 套用预设
    profile: str = "high"
    # 手动指定 Ollama 翻译模型（界面“翻译模型”下拉框，写在 [general] mt_model）；
    # 空串 = 跟随性能档位的预设模型
    mt_model: str = ""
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


def apply_profile(cfg: AppConfig, level: str | None = None) -> AppConfig:
    """按性能档位覆盖与硬件开销直接相关的配置项（见 PROFILE_LEVELS 上方说明）。

    level 为 None 时用 cfg.profile；非法档位抛 ValueError。
    """
    name = str(level if level is not None else cfg.profile).strip().lower()
    preset = PROFILES.get(name)
    if preset is None:
        raise ValueError(
            f"[general] profile 只能是 {' / '.join(PROFILE_LEVELS)}，当前为 {name!r}"
        )
    cfg.profile = name
    cfg.capswriter.model_type = preset.capswriter_model_type
    if cfg.mt.engine.strip().lower() == "ollama":
        cfg.mt.ollama.model = cfg.mt_model.strip() or preset.ollama_model
    cfg.sensevoice.interim = preset.interim
    return cfg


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
    if capswriter.model_type not in CAPSWRITER_MODEL_TYPES:
        raise ValueError(
            f"[capswriter] model_type 只能是 {' / '.join(CAPSWRITER_MODEL_TYPES)}，"
            f"当前为 {capswriter.model_type!r}"
        )
    sensevoice = _fill(SenseVoiceConfig, raw.get("sensevoice"))
    tts_raw = dict(raw.get("tts") or {})
    # 旧版本用 zh_voice / ja_voice（音色 ID）选音色，现已改为按性别选；旧键忽略以兼容旧配置
    tts_raw.pop("zh_voice", None)
    tts_raw.pop("ja_voice", None)
    tts = _fill(TTSConfig, tts_raw)
    tts.zh_gender = str(tts.zh_gender).strip().lower()
    tts.ja_gender = str(tts.ja_gender).strip().lower()
    for key, value in (("zh_gender", tts.zh_gender), ("ja_gender", tts.ja_gender)):
        if value not in TTS_GENDERS:
            raise ValueError(
                f"[tts] {key} 只能是 {' / '.join(TTS_GENDERS)}，当前为 {value!r}"
            )

    mt_raw = dict(raw.get("mt") or {})
    ollama = _fill(OllamaConfig, mt_raw.pop("ollama", None))
    openai_cfg = _fill(OpenAIConfig, mt_raw.pop("openai", None))
    mt = _fill(MTConfig, mt_raw)
    mt.ollama = ollama
    mt.openai = openai_cfg

    general = dict(raw.get("general") or {})
    sample_rate = int(general.pop("sample_rate", 16000))
    log_dir = str(general.pop("log_dir", "logs"))
    direction = str(general.pop("direction", "zh2ja")).strip().lower()
    if direction not in DIRECTION_MODES:
        raise ValueError(
            f"[general] direction 只能是 {' / '.join(DIRECTION_MODES)}，当前为 {direction!r}"
        )
    profile = str(general.pop("profile", "high")).strip().lower()
    if profile not in PROFILE_LEVELS:
        raise ValueError(
            f"[general] profile 只能是 {' / '.join(PROFILE_LEVELS)}，当前为 {profile!r}"
        )
    mt_model = str(general.pop("mt_model", "")).strip()
    if general:
        raise KeyError(f"[general] 存在未知配置项: {sorted(general)}")
    unknown_sections = set(raw) - {
        "general", "audio", "vad", "capswriter", "sensevoice", "mt", "tts",
    }
    if unknown_sections:
        raise KeyError(f"config.toml 存在未知配置段: {sorted(unknown_sections)}")

    cfg = AppConfig(
        sample_rate=sample_rate,
        log_dir=log_dir,
        direction=direction,
        profile=profile,
        mt_model=mt_model,
        audio=audio,
        vad=vad,
        capswriter=capswriter,
        sensevoice=sensevoice,
        mt=mt,
        tts=tts,
    )
    return apply_profile(cfg)


def _toml_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def save_config_settings(path: str | Path, section: str, settings: dict[str, str | bool]) -> None:
    """只改写 config.toml 指定段中的指定键，其余内容与注释保持不变（bool 写成 true/false）。"""
    p = Path(path)
    lines = p.read_text(encoding="utf-8").splitlines() if p.exists() else []

    header = f"[{section}]"
    start = next((i for i, ln in enumerate(lines) if ln.strip() == header), None)
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(header)
        start = len(lines) - 1
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")),
        len(lines),
    )

    for key, value in settings.items():
        if isinstance(value, bool):
            new_line = f"{key} = {'true' if value else 'false'}"
        else:
            new_line = f"{key} = {_toml_quote(str(value))}"
        key_re = re.compile(rf"^\s*{re.escape(key)}\s*=")
        for i in range(start + 1, end):
            if key_re.match(lines[i]):
                lines[i] = new_line
                break
        else:
            lines.insert(end, new_line)
            end += 1

    p.write_text("\n".join(lines) + "\n", encoding="utf-8")


def save_audio_settings(path: str | Path, settings: dict[str, str | bool]) -> None:
    """改写 config.toml 的 [audio] 段中的指定键。"""
    save_config_settings(path, "audio", settings)


def save_general_settings(path: str | Path, settings: dict[str, str | bool]) -> None:
    """改写 config.toml 的 [general] 段中的指定键（如 direction）。"""
    save_config_settings(path, "general", settings)
