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
_ZH_WAV = _MODEL_DIR / "test_wavs" / "zh.wav"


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

    @unittest.skipUnless(_ZH_WAV.exists(), "缺少 zh.wav，跳过草稿识别测试")
    def test_current_speech_available_while_speaking(self) -> None:
        """说话过程中（VAD 还没断句）也能拿到当前这句的音频，供“边说边出字”用。"""
        from gscy.vad import VadSegmenter

        samples, sr = _read_wav(_ZH_WAV)
        segmenter = VadSegmenter(_CFG.vad, _VAD_MODEL)
        sizes: list[int] = []
        for i in range(0, samples.size, 1600):
            segmenter.accept(samples[i : i + 1600])
            speech = segmenter.current_speech()
            if speech is not None:
                sizes.append(speech.size)
        self.assertTrue(sizes, "说话过程中 current_speech 不应一直为空")
        self.assertGreater(max(sizes), sr // 2)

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
