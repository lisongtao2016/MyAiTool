"""集成测试：中文 Kokoro / 日语 Supertonic 合成（模型缺失时跳过）。"""

from __future__ import annotations

import unittest
from dataclasses import replace

import numpy as np

from gscy.config import load_config
from gscy.tts import (
    KOKORO_ZH_VOICES,
    SUPERTONIC_JA_VOICES,
    TTS,
    voice_id_for,
)

_CFG = load_config()
_ZH_DIR = _CFG.resolve(_CFG.tts.zh_model_dir)
_JA_DIR = _CFG.resolve(_CFG.tts.ja_model_dir)


class VoiceIdTest(unittest.TestCase):
    def test_gender_to_voice_id(self) -> None:
        self.assertEqual(voice_id_for("zh", "female"), 47)
        self.assertEqual(voice_id_for("zh", "male"), 58)
        self.assertEqual(voice_id_for("ja", "female"), 0)
        self.assertEqual(voice_id_for("ja", "male"), 5)
        self.assertEqual(voice_id_for("zh", "MALE"), 58)
        self.assertEqual(voice_id_for("ja", "unknown"), 0)
        with self.assertRaises(ValueError):
            voice_id_for("en", "female")

    def test_voice_id_tables_match_models(self) -> None:
        # Kokoro v1_1：3~57 女声(zf_*)，58~102 男声(zm_*)；Supertonic：0~4 女声(F1~F5)，5~9 男声(M1~M5)
        self.assertEqual(set(KOKORO_ZH_VOICES), {"female", "male"})
        self.assertEqual(set(SUPERTONIC_JA_VOICES), {"female", "male"})
        self.assertTrue(3 <= KOKORO_ZH_VOICES["female"] <= 57)
        self.assertTrue(58 <= KOKORO_ZH_VOICES["male"] <= 102)
        self.assertTrue(0 <= SUPERTONIC_JA_VOICES["female"] <= 4)
        self.assertTrue(5 <= SUPERTONIC_JA_VOICES["male"] <= 9)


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

    @unittest.skipUnless((_ZH_DIR / "voices.bin").exists(), "中文 TTS 模型未就绪，跳过")
    def test_zh_male_voice(self) -> None:
        tts = TTS(replace(_CFG.tts, zh_gender="male"), _ZH_DIR, _JA_DIR)
        samples, sr = tts.synthesize("今天天气真不错。", "zh")
        self.assertEqual(sr, 24000)
        self.assertGreater(samples.size, sr * 0.5)
        # 男女声不是同一段音频
        tts_f = TTS(replace(_CFG.tts, zh_gender="female"), _ZH_DIR, _JA_DIR)
        samples_f, _ = tts_f.synthesize("今天天气真不错。", "zh")
        self.assertNotEqual(samples.size, samples_f.size)

    @unittest.skipUnless((_JA_DIR / "tts.json").exists(), "日语 TTS 模型未就绪，跳过")
    def test_ja_male_voice(self) -> None:
        tts = TTS(replace(_CFG.tts, ja_gender="male"), _ZH_DIR, _JA_DIR)
        samples, sr = tts.synthesize("こんにちは、元気ですか。", "ja")
        self.assertEqual(sr, 44100)
        self.assertGreater(samples.size, sr // 2)

    def test_empty_text_and_unknown_lang(self) -> None:
        tts = TTS(_CFG.tts, _ZH_DIR, _JA_DIR)
        samples, _sr = tts.synthesize("   ", "zh")
        self.assertEqual(samples.size, 0)
        with self.assertRaises(ValueError):
            tts.synthesize("hello", "en")


if __name__ == "__main__":
    unittest.main()
