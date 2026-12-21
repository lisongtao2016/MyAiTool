"""用假 ASR/翻译/TTS 验证管线事件流（不依赖模型与网络）。"""

from __future__ import annotations

import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from gscy import pipeline as pipeline_mod
from gscy.audio import LOOPBACK_HOSTAPI, DeviceInfo, EchoReference
from gscy.config import AppConfig
from gscy.pipeline import DIR_JA, DIR_ZH, Event, Interpreter, active_directions
from gscy.session import SessionRecorder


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

        content = [e for e in events if e.kind != "state"]
        self.assertEqual([(e.kind, e.direction) for e in content], [("asr", "zh"), ("mt", "zh")])
        self.assertEqual(content[0].text, "你好 世界")
        self.assertEqual(content[1].text, "<zh>你好 世界")
        self.assertEqual(interp._translate.calls, [("你好 世界", "zh")])  # type: ignore[attr-defined]
        self.assertEqual(interp._tts.calls, [("<zh>你好 世界", "ja")])  # type: ignore[attr-defined]
        self.assertEqual(len(interp._player.items), 1)  # type: ignore[attr-defined]
        self.assertEqual(
            [(e.kind, e.text) for e in events if e.kind == "state"],
            [("state", "asr"), ("state", "mt"), ("state", "tts"), ("state", "play")],
        )

    def test_ja_direction_full_flow(self) -> None:
        interp, events = self._make()
        interp._sensevoice = DummyASR("こんにちは")  # type: ignore[assignment]
        interp._translator = DummyTranslator()  # type: ignore[assignment]
        interp._tts = DummyTTS()  # type: ignore[assignment]
        interp._player = DummyPlayer()  # type: ignore[assignment]

        interp._process_segment(DIR_JA, np.zeros(1600, dtype=np.float32))

        self.assertEqual([e.kind for e in events if e.kind != "state"], ["asr", "mt"])
        self.assertTrue(all(e.direction == DIR_JA for e in events if e.kind == "state"))
        self.assertEqual(interp._tts.calls, [("<ja>こんにちは", "zh")])  # type: ignore[attr-defined]

    def test_empty_asr_result_skips_downstream(self) -> None:
        interp, events = self._make()
        interp._capswriter = DummyASR("   ")  # type: ignore[assignment]
        interp._translator = DummyTranslator()  # type: ignore[assignment]
        interp._tts = DummyTTS()  # type: ignore[assignment]
        interp._player = DummyPlayer()  # type: ignore[assignment]

        interp._process_segment(DIR_ZH, np.zeros(1600, dtype=np.float32))
        self.assertEqual([e for e in events if e.kind != "state"], [])
        self.assertEqual(
            [(e.kind, e.text) for e in events if e.kind == "state"],
            [("state", "asr"), ("state", "listening")],
        )
        self.assertEqual(interp._translator.calls, [])  # type: ignore[attr-defined]

    def test_translation_failure_emits_error_event(self) -> None:
        interp, events = self._make()
        interp._capswriter = DummyASR("测试")  # type: ignore[assignment]
        interp._translator = DummyFailTranslator()  # type: ignore[assignment]
        interp._tts = DummyTTS()  # type: ignore[assignment]
        interp._player = DummyPlayer()  # type: ignore[assignment]

        interp._process_segment(DIR_ZH, np.zeros(1600, dtype=np.float32))
        content = [e for e in events if e.kind != "state"]
        self.assertEqual([e.kind for e in content], ["asr", "error"])
        self.assertIn("boom", content[1].text)
        self.assertEqual(events[-1].kind, "state")
        self.assertEqual(events[-1].text, "listening")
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
        self.assertEqual([e.kind for e in events if e.kind != "state"], ["asr", "mt"])
        self.assertEqual(events[-1].text, "listening")
        self.assertEqual(interp._tts.calls, [])  # type: ignore[attr-defined]
        self.assertEqual(player.items, [])

    def test_playback_disabled_per_direction_keeps_subtitles(self) -> None:
        """关闭“播报中文”时，日→中只出字幕（asr+mt）不合成不播报；中→日的日语播报不受影响。"""
        interp, events = self._make()
        interp.cfg.tts.play_zh = False
        interp._sensevoice = DummyASR("こんにちは")  # type: ignore[assignment]
        interp._translator = DummyTranslator()  # type: ignore[assignment]
        interp._tts = DummyTTS()  # type: ignore[assignment]
        player = DummyPlayer()
        interp._player = player  # type: ignore[assignment]

        interp._process_segment(DIR_JA, np.zeros(1600, dtype=np.float32))
        self.assertEqual([e.kind for e in events if e.kind != "state"], ["asr", "mt"])
        self.assertEqual(events[-1].kind, "state")
        self.assertEqual(events[-1].text, "listening")
        self.assertEqual(interp._tts.calls, [])  # type: ignore[attr-defined]
        self.assertEqual(player.items, [])

        # 中→日方向（播报日语）照常合成并播报
        interp._capswriter = DummyASR("你好")  # type: ignore[assignment]
        interp._process_segment(DIR_ZH, np.zeros(1600, dtype=np.float32))
        self.assertEqual(interp._tts.calls, [("<zh>你好", "ja")])  # type: ignore[attr-defined]
        self.assertEqual(len(player.items), 1)

    def test_no_tts_engine_still_emits_translation(self) -> None:
        interp, events = self._make()
        interp._capswriter = DummyASR("测试")  # type: ignore[assignment]
        interp._translator = DummyTranslator()  # type: ignore[assignment]
        interp._tts = None
        interp._player = None

        interp._process_segment(DIR_ZH, np.zeros(1600, dtype=np.float32))
        self.assertEqual([e.kind for e in events if e.kind != "state"], ["asr", "mt"])
        self.assertEqual(
            [(e.kind, e.text) for e in events if e.kind == "state"],
            [("state", "asr"), ("state", "mt"), ("state", "listening")],
        )

    def test_state_loop_returns_to_listening_when_player_idle(self) -> None:
        class IdlePlayer(DummyPlayer):
            busy = False

        interp, events = self._make()
        interp._player = IdlePlayer()  # type: ignore[assignment]
        interp._playing.add(DIR_ZH)
        interp._stop.clear()
        t = threading.Thread(target=interp._state_loop, daemon=True)
        t.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and DIR_ZH in interp._playing:
            time.sleep(0.02)
        interp._stop.set()
        t.join(timeout=1.0)
        self.assertNotIn(DIR_ZH, interp._playing)
        self.assertEqual([(e.kind, e.direction, e.text) for e in events], [("state", "zh", "listening")])

    def test_interim_draft_emitted_while_speaking_and_cleared_on_segment(self) -> None:
        """像豆包一样边说边出字：说话中发 interim 草稿，VAD 断句后发空串清掉草稿。"""

        class FakeSegmenter:
            def __init__(self, *_args, **_kwargs) -> None:
                self.calls = 0

            def accept(self, block):
                self.calls += 1
                return [block] if self.calls == 3 else []

            def current_speech(self):
                # 断句后 VAD 不再认为在说话（is_speech_detected -> False）
                return None if self.calls >= 3 else np.ones(16000, dtype=np.float32)

            def reset(self) -> None:
                pass

            def flush(self):
                return []

        class FakeInput:
            def __init__(self, blocks: list[np.ndarray]) -> None:
                self.queue: queue.Queue[np.ndarray] = queue.Queue()
                for b in blocks:
                    self.queue.put(b)

        cfg = AppConfig()
        cfg.sensevoice.interim_interval = 0.0
        events: list[Event] = []
        interp = Interpreter(cfg, on_event=events.append)
        interp._interim_asr = DummyASR("草稿文本")  # type: ignore[assignment]
        interp._stop.clear()
        fake = FakeInput([np.ones(160, dtype=np.float32) for _ in range(4)])
        with mock.patch.object(pipeline_mod, "VadSegmenter", FakeSegmenter):
            t = threading.Thread(
                target=interp._capture_loop,
                args=([(DIR_ZH, "m.onnx")], fake),  # type: ignore[arg-type]
            )
            t.start()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if any(e.kind == "interim" and e.text == "" for e in events):
                    break
                time.sleep(0.01)
            interp._stop.set()
            t.join(timeout=2.0)

        interim = [e for e in events if e.kind == "interim"]
        self.assertTrue(all(e.direction == DIR_ZH for e in interim))
        self.assertIn("草稿文本", [e.text for e in interim])
        self.assertEqual(interim[-1].text, "")
        # 定稿片段照常进入识别队列
        self.assertEqual(interp._segment_queues[DIR_ZH].qsize(), 1)

    def test_interim_disabled_emits_nothing(self) -> None:
        class FakeSegmenter:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            def accept(self, block):
                return []

            def current_speech(self):
                return np.ones(1600 * 2, dtype=np.float32)

            def reset(self) -> None:
                pass

            def flush(self):
                return []

        class FakeInput:
            def __init__(self) -> None:
                self.queue: queue.Queue[np.ndarray] = queue.Queue()
                for _ in range(3):
                    self.queue.put(np.ones(160, dtype=np.float32))

        cfg = AppConfig()
        cfg.sensevoice.interim_interval = 0.0
        events: list[Event] = []
        interp = Interpreter(cfg, on_event=events.append)
        interp._interim_asr = None
        interp._stop.clear()
        with mock.patch.object(pipeline_mod, "VadSegmenter", FakeSegmenter):
            t = threading.Thread(
                target=interp._capture_loop,
                args=([(DIR_ZH, "m.onnx")], FakeInput()),  # type: ignore[arg-type]
            )
            t.start()
            time.sleep(0.3)
            interp._stop.set()
            t.join(timeout=2.0)
        self.assertEqual([e for e in events if e.kind == "interim"], [])

    def test_capture_loop_writes_recording_file(self) -> None:
        """开了录音时，采集线程把音频块写进 WAV（会话保存/回放的音频来源）。"""

        class FakeSegmenter:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            def accept(self, block):
                return []

            def reset(self) -> None:
                pass

            def flush(self):
                return []

        class FakeInput:
            def __init__(self, blocks: list[np.ndarray]) -> None:
                self.queue: queue.Queue[np.ndarray] = queue.Queue()
                for b in blocks:
                    self.queue.put(b)

        with tempfile.TemporaryDirectory() as tmp:
            interp, _events = self._make()
            recorder = SessionRecorder(Path(tmp), 16000, ["zh"])
            interp._recorder = recorder
            interp._stop.clear()
            blocks = [np.full(160, 0.5, dtype=np.float32) for _ in range(3)]
            with mock.patch.object(pipeline_mod, "VadSegmenter", FakeSegmenter):
                t = threading.Thread(
                    target=interp._capture_loop,
                    args=([(DIR_ZH, "m.onnx")], FakeInput(blocks), "zh"),  # type: ignore[arg-type]
                )
                t.start()
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and recorder.duration < 0.03 - 1e-9:
                    time.sleep(0.01)
                interp._stop.set()
                t.join(timeout=2.0)
            interp._recorder = None
            recorder.close()
            self.assertEqual(recorder.audio_files, ["audio.wav"])
            self.assertTrue((Path(tmp) / "audio.wav").exists())
            self.assertAlmostEqual(recorder.duration, 3 * 160 / 16000)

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


class DirectionModeTest(unittest.TestCase):
    """方向模式：只运行选中的方向（zh2ja / ja2zh / both）。"""

    def test_active_directions_mapping(self) -> None:
        self.assertEqual(active_directions("zh2ja"), (DIR_ZH,))
        self.assertEqual(active_directions("ja2zh"), (DIR_JA,))
        self.assertEqual(active_directions("both"), (DIR_ZH, DIR_JA))
        with self.assertRaises(ValueError):
            active_directions("nope")

    def _start(self, direction: str, pick=None, ja_input: str = "") -> Interpreter:
        class FakeSegmenter:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            def accept(self, block):
                return []

            def reset(self) -> None:
                pass

            def flush(self):
                return []

        class FakeInput:
            def __init__(self, *_args, **_kwargs) -> None:
                self.queue: queue.Queue[np.ndarray] = queue.Queue()

            def start(self) -> None:
                pass

            def stop(self) -> None:
                pass

        cfg = AppConfig()
        cfg.direction = direction
        cfg.audio.ja_input = ja_input
        cfg.mt.engine = "echo"
        cfg.tts.engine = "none"
        cfg.tts.playback = False
        interp = Interpreter(cfg)
        dev = DeviceInfo(3, "测试麦克风", "Windows WASAPI")
        picker = pick if pick is not None else mock.Mock(return_value=dev)
        with mock.patch.object(pipeline_mod, "AudioInput", FakeInput), \
                mock.patch.object(pipeline_mod, "pick_input_device", side_effect=picker), \
                mock.patch.object(pipeline_mod, "VadSegmenter", FakeSegmenter), \
                mock.patch.object(pipeline_mod, "SenseVoiceASR", lambda *a, **k: DummyASR("ja")), \
                mock.patch.object(pipeline_mod, "CapsWriterASR", lambda *a, **k: DummyASR("zh")):
            interp.start()
        self.addCleanup(interp.stop)
        return interp

    def test_zh2ja_runs_only_zh_direction(self) -> None:
        interp = self._start("zh2ja")
        names = {t.name for t in interp._threads}
        self.assertEqual(names, {"capture-zh", "work-zh", "state-loop"})
        self.assertIsNotNone(interp._capswriter)
        self.assertIsNone(interp._sensevoice)
        # 中文方向启用了“边说边出字”草稿模型
        self.assertIsNotNone(interp._interim_asr)
        self.assertEqual(len(interp._inputs), 1)

    def test_ja2zh_runs_only_ja_direction(self) -> None:
        interp = self._start("ja2zh")
        names = {t.name for t in interp._threads}
        self.assertEqual(names, {"capture-ja", "work-ja", "state-loop"})
        self.assertIsNone(interp._capswriter)
        self.assertIsNotNone(interp._sensevoice)
        self.assertIsNone(interp._interim_asr)
        self.assertEqual(len(interp._inputs), 1)

    def test_both_runs_both_directions(self) -> None:
        interp = self._start("both")
        names = {t.name for t in interp._threads}
        self.assertEqual(names, {"capture-shared", "work-zh", "work-ja", "state-loop"})
        self.assertEqual(len(interp._inputs), 1)

    def test_both_with_loopback_uses_two_independent_captures(self) -> None:
        """双向模式：中文走麦克风、日语走系统声音回环时，各开一条采集流（不共用）。"""
        mic = DeviceInfo(3, "测试麦克风", "Windows WASAPI")
        loop = DeviceInfo(-14, "ASUS MG278", LOOPBACK_HOSTAPI, loopback_index=14)
        interp = self._start(
            "both",
            pick=lambda spec: loop if "回环" in spec else mic,
            ja_input=f"ASUS MG278@{LOOPBACK_HOSTAPI}",
        )
        names = {t.name for t in interp._threads}
        self.assertEqual(
            names,
            {"capture-ja", "capture-zh", "work-ja", "work-zh", "state-loop"},
        )
        self.assertEqual(len(interp._inputs), 2)

    def test_loopback_on_same_output_endpoint_gets_echo_reference(self) -> None:
        """回环输入与播报输出是同一端点时，采集流应拿到播报参考信号用于回声抵消。"""

        class FakePlayer:
            instances: list["FakePlayer"] = []
            device_name = "ASUS MG278 (2- NVIDIA High Definition Audio)"

            def __init__(self, *_args, **_kwargs) -> None:
                self.device = DeviceInfo(10, self.device_name, "Windows WASAPI")
                self.echo_reference = EchoReference(48000)
                self.enabled = True
                self.busy = False
                FakePlayer.instances.append(self)

            def start(self) -> None:
                pass

            def stop(self) -> None:
                pass

            def enqueue(self, *_args, **_kwargs) -> None:
                pass

            def clear(self) -> None:
                pass

        created: list[dict] = []

        class RecordingInput:
            def __init__(self, *_args, **kwargs) -> None:
                created.append(kwargs)
                self.queue: queue.Queue[np.ndarray] = queue.Queue()

            def start(self) -> None:
                pass

            def stop(self) -> None:
                pass

        mic = DeviceInfo(3, "测试麦克风", "Windows WASAPI")
        loop = DeviceInfo(
            -14, "ASUS MG278 (2- NVIDIA High Definition Audio)", LOOPBACK_HOSTAPI, loopback_index=14
        )
        cfg = AppConfig()
        cfg.direction = "both"
        cfg.audio.ja_input = f"ASUS MG278 (2- NVIDIA High Definition Audio)@{LOOPBACK_HOSTAPI}"
        cfg.mt.engine = "echo"
        cfg.tts.engine = "none"
        cfg.tts.playback = True
        interp = Interpreter(cfg)
        with mock.patch.object(pipeline_mod, "AudioPlayer", FakePlayer), \
                mock.patch.object(pipeline_mod, "AudioInput", RecordingInput), \
                mock.patch.object(pipeline_mod, "pick_input_device", side_effect=lambda spec: loop if "回环" in spec else mic), \
                mock.patch.object(pipeline_mod, "VadSegmenter", lambda *a, **k: mock.Mock(accept=lambda b: [], reset=lambda: None, flush=lambda: [], current_speech=lambda: None)), \
                mock.patch.object(pipeline_mod, "SenseVoiceASR", lambda *a, **k: DummyASR("ja")), \
                mock.patch.object(pipeline_mod, "CapsWriterASR", lambda *a, **k: DummyASR("zh")):
            interp.start()
        self.addCleanup(interp.stop)
        player = FakePlayer.instances[-1]
        refs = {i: kwargs.get("echo_reference") for i, kwargs in enumerate(created)}
        self.assertEqual(len(created), 2)
        self.assertIs(refs[0], None)  # 麦克风不做回声抵消
        self.assertIs(refs[1], player.echo_reference)  # 回环同端点：注入参考信号


if __name__ == "__main__":
    unittest.main()
