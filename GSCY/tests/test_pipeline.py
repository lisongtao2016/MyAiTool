"""用假 ASR/翻译/TTS 验证管线事件流（不依赖模型与网络）。"""

from __future__ import annotations

import unittest

import numpy as np

from gscy.config import AppConfig
from gscy.pipeline import DIR_JA, DIR_ZH, Event, Interpreter


class DummyASR:
    def __init__(self, text: str):
        self.text = text
        self.calls = 0

    def transcribe(self, samples, sample_rate=16000) -> str:
        self.calls += 1
        return self.text


class DummyTranslator:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def translate(self, text: str, source_lang: str) -> str:
        self.calls.append((text, source_lang))
        return f"<{source_lang}>{text}"


class DummyTTS:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def synthesize(self, text: str, lang: str):
        self.calls.append((text, lang))
        return np.ones(1600, dtype=np.float32), 22050


class DummyPlayer:
    def __init__(self) -> None:
        self.enabled = True
        self.items: list[tuple[np.ndarray, int]] = []

    def enqueue(self, samples, samplerate) -> None:
        self.items.append((samples, samplerate))

    def clear(self) -> None:
        pass


class DummyFailTranslator:
    def translate(self, text: str, source_lang: str) -> str:
        raise RuntimeError("boom")


class PipelineTest(unittest.TestCase):
    def _make(self) -> tuple[Interpreter, list[Event]]:
        events: list[Event] = []
        interp = Interpreter(AppConfig(), on_event=events.append)
        return interp, events

    def test_zh_direction_full_flow(self) -> None:
        interp, events = self._make()
        interp._capswriter = DummyASR("  你好   世界 ")  # type: ignore[assignment]
        interp._translate = DummyTranslator()  # type: ignore[attr-defined]
        interp._translator = interp._translate  # type: ignore[assignment]
        interp._tts = DummyTTS()  # type: ignore[assignment]
        interp._player = DummyPlayer()  # type: ignore[assignment]

        interp._process_segment(DIR_ZH, np.zeros(1600, dtype=np.float32))

        self.assertEqual([(e.kind, e.direction) for e in events], [("asr", "zh"), ("mt", "zh")])
        self.assertEqual(events[0].text, "你好 世界")
        self.assertEqual(events[1].text, "<zh>你好 世界")
        self.assertEqual(interp._translate.calls, [("你好 世界", "zh")])  # type: ignore[attr-defined]
        self.assertEqual(interp._tts.calls, [("<zh>你好 世界", "ja")])  # type: ignore[attr-defined]
        self.assertEqual(len(interp._player.items), 1)  # type: ignore[attr-defined]

    def test_ja_direction_full_flow(self) -> None:
        interp, events = self._make()
        interp._sensevoice = DummyASR("こんにちは")  # type: ignore[assignment]
        interp._translator = DummyTranslator()  # type: ignore[assignment]
        interp._tts = DummyTTS()  # type: ignore[assignment]
        interp._player = DummyPlayer()  # type: ignore[assignment]

        interp._process_segment(DIR_JA, np.zeros(1600, dtype=np.float32))

        self.assertEqual([e.kind for e in events], ["asr", "mt"])
        self.assertEqual(interp._tts.calls, [("<ja>こんにちは", "zh")])  # type: ignore[attr-defined]

    def test_empty_asr_result_skips_downstream(self) -> None:
        interp, events = self._make()
        interp._capswriter = DummyASR("   ")  # type: ignore[assignment]
        interp._translator = DummyTranslator()  # type: ignore[assignment]
        interp._tts = DummyTTS()  # type: ignore[assignment]
        interp._player = DummyPlayer()  # type: ignore[assignment]

        interp._process_segment(DIR_ZH, np.zeros(1600, dtype=np.float32))
        self.assertEqual(events, [])
        self.assertEqual(interp._translator.calls, [])  # type: ignore[attr-defined]

    def test_translation_failure_emits_error_event(self) -> None:
        interp, events = self._make()
        interp._capswriter = DummyASR("测试")  # type: ignore[assignment]
        interp._translator = DummyFailTranslator()  # type: ignore[assignment]
        interp._tts = DummyTTS()  # type: ignore[assignment]
        interp._player = DummyPlayer()  # type: ignore[assignment]

        interp._process_segment(DIR_ZH, np.zeros(1600, dtype=np.float32))
        self.assertEqual([e.kind for e in events], ["asr", "error"])
        self.assertIn("boom", events[1].text)
        self.assertEqual(interp._tts.calls, [])  # type: ignore[attr-defined]

    def test_playback_disabled_skips_tts(self) -> None:
        interp, events = self._make()
        interp._capswriter = DummyASR("测试")  # type: ignore[assignment]
        interp._translator = DummyTranslator()  # type: ignore[assignment]
        interp._tts = DummyTTS()  # type: ignore[assignment]
        player = DummyPlayer()
        player.enabled = False
        interp._player = player  # type: ignore[assignment]

        interp._process_segment(DIR_ZH, np.zeros(1600, dtype=np.float32))
        self.assertEqual([e.kind for e in events], ["asr", "mt"])
        self.assertEqual(interp._tts.calls, [])  # type: ignore[attr-defined]
        self.assertEqual(player.items, [])

    def test_no_tts_engine_still_emits_translation(self) -> None:
        interp, events = self._make()
        interp._capswriter = DummyASR("测试")  # type: ignore[assignment]
        interp._translator = DummyTranslator()  # type: ignore[assignment]
        interp._tts = None
        interp._player = None

        interp._process_segment(DIR_ZH, np.zeros(1600, dtype=np.float32))
        self.assertEqual([e.kind for e in events], ["asr", "mt"])


if __name__ == "__main__":
    unittest.main()
