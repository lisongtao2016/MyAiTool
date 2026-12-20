"""集成测试：中文 Kokoro / 日语 Supertonic 合成（模型缺失时跳过）。"""

from __future__ import annotations

import unittest

import numpy as np

from gscy.config import load_config
from gscy.tts import TTS

_CFG = load_config()
_ZH_DIR = _CFG.resolve(_CFG.tts.zh_model_dir)
_JA_DIR = _CFG.resolve(_CFG.tts.ja_model_dir)


class TtsIntegrationTest(unittest.TestCase):
    @unittest.skipUnless((_ZH_DIR / "voices.bin").exists(), "中文 TTS 模型未就绪，跳过")
    def test_zh_kokoro(self) -> None:
        tts = TTS(_CFG.tts, _ZH_DIR, _JA_DIR)
        samples, sr = tts.synthesize("今天天气真不错。", "zh")
        self.assertEqual(sr, 24000)
        self.assertGreater(samples.size, sr, "应合成超过 1 秒的语音")
        self.assertLess(float(np.abs(samples).max()), 1.5)
        self.assertGreater(float(np.abs(samples).max()), 0.05)

    @unittest.skipUnless((_JA_DIR / "tts.json").exists(), "日语 TTS 模型未就绪，跳过")
    def test_ja_supertonic(self) -> None:
        tts = TTS(_CFG.tts, _ZH_DIR, _JA_DIR)
        samples, sr = tts.synthesize("こんにちは、元気ですか。", "ja")
        self.assertEqual(sr, 44100)
        self.assertGreater(samples.size, sr, "应合成超过 1 秒的语音")
        self.assertGreater(float(np.abs(samples).max()), 0.05)

    def test_empty_text_and_unknown_lang(self) -> None:
        tts = TTS(_CFG.tts, _ZH_DIR, _JA_DIR)
        samples, _sr = tts.synthesize("   ", "zh")
        self.assertEqual(samples.size, 0)
        with self.assertRaises(ValueError):
            tts.synthesize("hello", "en")


if __name__ == "__main__":
    unittest.main()
