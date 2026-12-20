"""集成测试：用模型自带的 test_wavs/ja.wav 验证 VAD 断句 + 日语识别（模型缺失时跳过）。"""

from __future__ import annotations

import re
import unittest
import wave
from pathlib import Path

import numpy as np

from gscy.config import load_config

_CFG = load_config()
_MODEL_DIR = _CFG.resolve(_CFG.sensevoice.model_dir)
_VAD_MODEL = _CFG.resolve(_CFG.vad.model)
_JA_WAV = _MODEL_DIR / "test_wavs" / "ja.wav"


def _read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path)) as w:
        assert w.getsampwidth() == 2
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        return data, w.getframerate()


@unittest.skipUnless(_JA_WAV.exists() and _VAD_MODEL.exists(), "模型未就绪，跳过集成测试")
class SenseVoiceVadIntegrationTest(unittest.TestCase):
    def test_ja_wav_segmented_and_transcribed_as_japanese(self) -> None:
        from gscy.asr_sensevoice import SenseVoiceASR
        from gscy.vad import VadSegmenter

        samples, sr = _read_wav(_JA_WAV)
        self.assertEqual(sr, 16000)

        segmenter = VadSegmenter(_CFG.vad, _VAD_MODEL)
        segments: list[np.ndarray] = []
        for i in range(0, samples.size, 1600):
            segments.extend(segmenter.accept(samples[i : i + 1600]))
        segments.extend(segmenter.flush())

        self.assertTrue(segments, "VAD 应该切出至少一段语音")
        total = sum(s.size for s in segments)
        self.assertGreater(total, sr * 2, "切出的语音总长应超过 2 秒")

        asr = SenseVoiceASR(_CFG.sensevoice, _MODEL_DIR)
        texts = [asr.transcribe(s) for s in segments]
        joined = "".join(texts)
        self.assertTrue(joined.strip(), "识别结果不应为空")
        # 日语结果应包含假名；若全是汉字说明误用了粤语微调版模型
        self.assertTrue(re.search(r"[\u3040-\u30ff]", joined), f"结果不像日语: {joined!r}")

    def test_silence_produces_no_segment(self) -> None:
        from gscy.vad import VadSegmenter

        segmenter = VadSegmenter(_CFG.vad, _VAD_MODEL)
        segments: list[np.ndarray] = []
        silence = np.zeros(16000 * 2, dtype=np.float32)
        for i in range(0, silence.size, 1600):
            segments.extend(segmenter.accept(silence[i : i + 1600]))
        segments.extend(segmenter.flush())
        self.assertEqual(segments, [])


if __name__ == "__main__":
    unittest.main()
