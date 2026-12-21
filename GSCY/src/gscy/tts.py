"""语音合成：sherpa-onnx 离线 TTS（中文 Kokoro，日语 Supertonic 3）。"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import numpy as np
import sherpa_onnx

from .config import TTSConfig

logger = logging.getLogger(__name__)


def _find_first(model_dir: Path, names: tuple[str, ...]) -> Path:
    for name in names:
        p = model_dir / name
        if p.exists():
            return p
    raise FileNotFoundError(f"{model_dir} 下缺少 {names} 之一")


def _collect_files(model_dir: Path, pattern: str) -> str:
    files = sorted(model_dir.glob(pattern))
    return ",".join(str(p) for p in files)


# 音色性别 -> 音色 ID（可在 config.toml 的 [tts] zh_gender / ja_gender 里选 female / male）
# 中文 Kokoro（kokoro-multi-lang-v1_1，103 个说话人）：sid 3~57 是 zf_* 女声，58~102 是 zm_* 男声
KOKORO_ZH_VOICES = {
    "female": 47,  # zf_083
    "male": 58,    # zm_009
}
# 日语 Supertonic 3（10 个说话人）：voice.bin 顺序 F1~F5(0~4)、M1~M5(5~9)
SUPERTONIC_JA_VOICES = {
    "female": 0,   # F1
    "male": 5,     # M1
}


def voice_id_for(lang: str, gender: str) -> int:
    """按语言和性别（female / male）返回音色 ID；未知性别回退女声。"""
    if lang not in ("zh", "ja"):
        raise ValueError(f"不支持的语言: {lang}")
    table = KOKORO_ZH_VOICES if lang == "zh" else SUPERTONIC_JA_VOICES
    return table.get(str(gender).strip().lower(), table["female"])


class TTS:
    """按语言惰性加载对应引擎并合成音频。

    - zh：Kokoro multi-lang v1.1（仅支持中/英）
    - ja：Supertonic 3（31 种语言，内置 ja 音素化；Kokoro 不支持日语）

    `synthesize(text, lang)` 返回 (samples: np.float32, sample_rate)。
    """

    def __init__(self, cfg: TTSConfig, zh_model_dir: Path, ja_model_dir: Path):
        self.cfg = cfg
        self.zh_model_dir = zh_model_dir
        self.ja_model_dir = ja_model_dir
        self._engines: dict[str, sherpa_onnx.OfflineTts] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ 中文：Kokoro
    def _build_kokoro(self) -> sherpa_onnx.OfflineTts:
        d = self.zh_model_dir
        if not d.is_dir():
            raise FileNotFoundError(f"中文 TTS 模型目录不存在: {d}")
        model = _find_first(d, ("model.int8.onnx", "model.onnx", "model.fp16.onnx"))
        voices = _find_first(d, ("voices.bin",))
        tokens = _find_first(d, ("tokens.txt",))
        espeak = d / "espeak-ng-data"
        data_dir = str(espeak) if espeak.is_dir() else ""
        dict_dir_path = d / "dict"
        dict_dir = str(dict_dir_path) if dict_dir_path.is_dir() else ""
        lexicon = _collect_files(d, "lexicon-*.txt")
        rule_fsts = _collect_files(d, "*.fst")

        kokoro = sherpa_onnx.OfflineTtsKokoroModelConfig(
            model=str(model),
            voices=str(voices),
            tokens=str(tokens),
            lexicon=lexicon,
            data_dir=data_dir,
            dict_dir=dict_dir,
            length_scale=1.0,
            lang="zh",
        )
        model_cfg = sherpa_onnx.OfflineTtsModelConfig(
            kokoro=kokoro,
            num_threads=int(self.cfg.num_threads),
            debug=False,
            provider="cpu",
        )
        tts_cfg = sherpa_onnx.OfflineTtsConfig(
            model=model_cfg,
            rule_fsts=rule_fsts,
            max_num_sentences=1,
        )
        if not tts_cfg.validate():
            raise RuntimeError(f"Kokoro TTS 配置校验失败，请检查模型目录 {d}")
        logger.info("加载 Kokoro TTS（zh）: %s", model)
        return sherpa_onnx.OfflineTts(tts_cfg)

    # ------------------------------------------------------------------ 日语：Supertonic
    def _build_supertonic(self) -> sherpa_onnx.OfflineTts:
        d = self.ja_model_dir
        if not d.is_dir():
            raise FileNotFoundError(f"日语 TTS 模型目录不存在: {d}")
        supertonic = sherpa_onnx.OfflineTtsSupertonicModelConfig(
            duration_predictor=str(_find_first(d, ("duration_predictor.int8.onnx", "duration_predictor.onnx"))),
            text_encoder=str(_find_first(d, ("text_encoder.int8.onnx", "text_encoder.onnx"))),
            vector_estimator=str(_find_first(d, ("vector_estimator.int8.onnx", "vector_estimator.onnx"))),
            vocoder=str(_find_first(d, ("vocoder.int8.onnx", "vocoder.onnx"))),
            tts_json=str(_find_first(d, ("tts.json",))),
            unicode_indexer=str(_find_first(d, ("unicode_indexer.bin",))),
            voice_style=str(_find_first(d, ("voice.bin", "voice_style.bin"))),
        )
        model_cfg = sherpa_onnx.OfflineTtsModelConfig(
            supertonic=supertonic,
            num_threads=int(self.cfg.num_threads),
            debug=False,
            provider="cpu",
        )
        tts_cfg = sherpa_onnx.OfflineTtsConfig(
            model=model_cfg,
            max_num_sentences=1,
        )
        if not tts_cfg.validate():
            raise RuntimeError(f"Supertonic TTS 配置校验失败，请检查模型目录 {d}")
        logger.info("加载 Supertonic TTS（ja）: %s", d)
        return sherpa_onnx.OfflineTts(tts_cfg)

    def _get_engine(self, lang: str) -> sherpa_onnx.OfflineTts:
        if lang not in ("zh", "ja"):
            raise ValueError(f"不支持的语言: {lang}")
        engine = self._engines.get(lang)
        if engine is None:
            engine = self._build_kokoro() if lang == "zh" else self._build_supertonic()
            self._engines[lang] = engine
        return engine

    def _synthesize_supertonic(self, engine: sherpa_onnx.OfflineTts, text: str, sid: int):
        gen = sherpa_onnx.GenerationConfig()
        gen.sid = sid
        gen.speed = float(self.cfg.speed)
        gen.num_steps = int(self.cfg.ja_num_steps)
        # 注意：sherpa-onnx 2.0.4 的 Python 绑定里 extra 必须整体赋值，
        # 直接 gen.extra["lang"] = "ja" 会改到临时拷贝而丢失
        gen.extra = {"lang": "ja"}
        return engine.generate(text, gen)

    def warmup(self, langs: tuple[str, ...]) -> None:
        """启动时预加载指定语言的 TTS 引擎，避免第一句播报前才加载（中文约 2~5s）。"""
        for lang in langs:
            if lang not in ("zh", "ja"):
                continue
            with self._lock:
                self._get_engine(lang)

    def synthesize(self, text: str, lang: str) -> tuple[np.ndarray, int]:
        text = text.strip()
        if not text:
            return np.zeros(0, dtype=np.float32), 24000
        with self._lock:
            engine = self._get_engine(lang)
            gender = self.cfg.zh_gender if lang == "zh" else self.cfg.ja_gender
            sid = voice_id_for(lang, gender)
            if sid >= engine.num_speakers:
                logger.warning("音色 %d 超出范围（共 %d 个），改用 0", sid, engine.num_speakers)
                sid = 0
            if lang == "ja":
                audio = self._synthesize_supertonic(engine, text, sid)
            else:
                audio = engine.generate(text, sid=sid, speed=float(self.cfg.speed))
        samples = np.asarray(audio.samples, dtype=np.float32).reshape(-1)
        return samples, int(audio.sample_rate)

    def close(self) -> None:
        self._engines.clear()
