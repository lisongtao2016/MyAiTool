"""用假 ASR/翻译/TTS 验证管线事件流（不依赖模型与网络）。"""

from __future__ import annotations

import queue
import threading
import time
import unittest
from unittest import mock

import numpy as np

from gscy import pipeline as pipeline_mod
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

    def test_shared_input_dispatches_to_both_directions(self) -> None:
        """同一输入设备供两路使用时，每个音频块都应送进两个方向的 VAD。"""

        class FakeSegmenter:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            def accept(self, block):
                return [block]

            def reset(self) -> None:
                pass

            def flush(self):
                return []

        class FakeInput:
            def __init__(self, blocks: list[np.ndarray]) -> None:
                self.queue: queue.Queue[np.ndarray] = queue.Queue()
                for b in blocks:
                    self.queue.put(b)

        interp, _events = self._make()
        interp._stop.clear()
        blocks = [np.ones(160, dtype=np.float32), np.full(160, 2.0, dtype=np.float32)]
        fake = FakeInput(blocks)
        with mock.patch.object(pipeline_mod, "VadSegmenter", FakeSegmenter):
            t = threading.Thread(
                target=interp._capture_loop,
                args=([(DIR_ZH, "m.onnx"), (DIR_JA, "m.onnx")], fake),  # type: ignore[arg-type]
            )
            t.start()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if interp._segment_queues[DIR_ZH].qsize() >= 2 and interp._segment_queues[DIR_JA].qsize() >= 2:
                    break
                time.sleep(0.01)
            interp._stop.set()
            t.join(timeout=2.0)
        for direction in (DIR_ZH, DIR_JA):
            q = interp._segment_queues[direction]
            got = [q.get_nowait() for _ in range(q.qsize())]
            self.assertEqual(len(got), 2, f"{direction} 方向应收到 2 个片段")
            self.assertTrue(np.array_equal(got[0], blocks[0]))
            self.assertTrue(np.array_equal(got[1], blocks[1]))


if __name__ == "__main__":
    unittest.main()
