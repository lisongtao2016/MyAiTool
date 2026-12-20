"""日语语音识别：sherpa-onnx + SenseVoice-Small（支持 zh/en/ja/ko/yue）。"""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import sherpa_onnx

from .config import SenseVoiceConfig

logger = logging.getLogger(__name__)


def find_model_files(model_dir: Path) -> tuple[Path, Path]:
    """在模型目录中定位 onnx 模型与 tokens.txt。"""
    if not model_dir.is_dir():
        raise FileNotFoundError(f"日语 ASR 模型目录不存在: {model_dir}")
    for name in ("model.int8.onnx", "model.onnx", "model.fp16.onnx"):
        model = model_dir / name
        if model.exists():
            tokens = model_dir / "tokens.txt"
            if not tokens.exists():
                raise FileNotFoundError(f"缺少 tokens.txt: {model_dir}")
            return model, tokens
    onnx_files = sorted(model_dir.glob("*.onnx"))
    if onnx_files:
        tokens = model_dir / "tokens.txt"
        if not tokens.exists():
            raise FileNotFoundError(f"缺少 tokens.txt: {model_dir}")
        return onnx_files[0], tokens
    raise FileNotFoundError(f"模型目录中没有 .onnx 文件: {model_dir}")


class SenseVoiceASR:
    """SenseVoice 离线识别（整句输入，适合配合 VAD 断句使用）。"""

    def __init__(self, cfg: SenseVoiceConfig, model_dir: Path, sample_rate: int = 16000):
        self.cfg = cfg
        self.sample_rate = sample_rate
        model, tokens = find_model_files(model_dir)
        logger.info("加载 SenseVoice 模型: %s (language=%s)", model, cfg.language)
        self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model),
            tokens=str(tokens),
            num_threads=int(cfg.num_threads),
            use_itn=bool(cfg.use_itn),
            language=cfg.language,
            provider="cpu",
            debug=False,
        )

    def transcribe(self, samples: np.ndarray, sample_rate: int = 16000) -> str:
        arr = np.asarray(samples, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return ""
        stream = self._recognizer.create_stream()
        stream.accept_waveform(self.sample_rate, arr)
        self._recognizer.decode_stream(stream)
        return (stream.result.text or "").strip()
