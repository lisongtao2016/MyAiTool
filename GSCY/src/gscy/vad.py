"""基于 sherpa-onnx Silero VAD 的流式断句器。"""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import sherpa_onnx

from .config import VadConfig

logger = logging.getLogger(__name__)


def _segment_to_array(segment) -> np.ndarray:
    samples = getattr(segment, "samples", segment)
    arr = np.asarray(samples)
    if arr.dtype != np.float32:
        # sherpa-onnx 某些版本输出 int16 范围
        if np.issubdtype(arr.dtype, np.integer):
            arr = arr.astype(np.float32) / 32768.0
        else:
            arr = arr.astype(np.float32)
    return arr.reshape(-1).copy()


class VadSegmenter:
    """把连续 16k 单声道音频流切成一句一句话。

    调用方不断 `accept(block)`，返回本次新完成的句子列表（np.float32）。
    """

    def __init__(self, cfg: VadConfig, model_path: Path, sample_rate: int = 16000):
        if not model_path.exists():
            raise FileNotFoundError(f"VAD 模型不存在: {model_path}")
        self.sample_rate = sample_rate
        self.window_size = int(cfg.window_size)
        self._pending = np.zeros(0, dtype=np.float32)

        silero = sherpa_onnx.SileroVadModelConfig(
            model=str(model_path),
            threshold=cfg.threshold,
            min_silence_duration=cfg.min_silence_duration,
            min_speech_duration=cfg.min_speech_duration,
            window_size=self.window_size,
            max_speech_duration=cfg.max_speech_duration,
        )
        model_cfg = sherpa_onnx.VadModelConfig(
            silero_vad=silero,
            sample_rate=sample_rate,
            num_threads=cfg.num_threads,
            provider="cpu",
            debug=False,
        )
        buffer_seconds = max(30.0, cfg.max_speech_duration * 2 + 5)
        self._vad = sherpa_onnx.VoiceActivityDetector(model_cfg, buffer_size_in_seconds=buffer_seconds)

    def accept(self, samples: np.ndarray) -> list[np.ndarray]:
        if samples.size == 0:
            return []
        data = np.concatenate([self._pending, np.asarray(samples, dtype=np.float32)])
        usable = (data.size // self.window_size) * self.window_size
        for start in range(0, usable, self.window_size):
            window = data[start : start + self.window_size]
            self._vad.accept_waveform(window.tolist())
        self._pending = data[usable:].copy()
        return self._drain()

    def flush(self) -> list[np.ndarray]:
        """结束录音时调用，把残留的半个句子也吐出来。"""
        self._pending = np.zeros(0, dtype=np.float32)
        self._vad.flush()
        return self._drain()

    def current_speech(self) -> np.ndarray | None:
        """VAD 认为正在说话时，返回当前这句已经采集到的音频（拷贝）；否则返回 None。

        用于“边说边出字”的草稿识别：句子还没结束也能先拿一段识别临时原文。
        """
        try:
            if not self._vad.is_speech_detected():
                return None
            arr = _segment_to_array(self._vad.current_segment)
        except Exception:  # pragma: no cover - 兼容不同版本 sherpa-onnx
            return None
        return arr if arr.size > 0 else None

    def _drain(self) -> list[np.ndarray]:
        out: list[np.ndarray] = []
        while not self._vad.empty():
            segment = self._vad.front
            # 注意：必须先把 samples 拷贝出来再 pop()，pop 后底层的列表会被清空
            arr = _segment_to_array(segment)
            self._vad.pop()
            if arr.size > 0:
                out.append(arr)
        return out

    def reset(self) -> None:
        self._pending = np.zeros(0, dtype=np.float32)
        self._vad.reset()
