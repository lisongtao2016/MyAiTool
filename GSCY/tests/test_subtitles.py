import tempfile
import unittest
from pathlib import Path

from gscy.subtitles import Cue, SubtitleTrack, format_srt_time


class FakeClock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class SrtFormatTest(unittest.TestCase):
    def test_format_srt_time(self) -> None:
        self.assertEqual(format_srt_time(0), "00:00:00,000")
        self.assertEqual(format_srt_time(1.234), "00:00:01,234")
        self.assertEqual(format_srt_time(61.5), "00:01:01,500")
        self.assertEqual(format_srt_time(3661.0004), "01:01:01,000")
        self.assertEqual(format_srt_time(-1), "00:00:00,000")


class SubtitleTrackTest(unittest.TestCase):
    def test_pairing_and_srt_output(self) -> None:
        clock = FakeClock()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sub" / "subtitle.srt"
            track = SubtitleTrack(path, clock=clock)

            clock.t = 1.0
            track.on_asr("zh", "你好")
            self.assertEqual(track.current("zh").original, "你好")
            clock.t = 1.5
            cue = track.on_mt("zh", "こんにちは")
            self.assertEqual(cue.translation, "こんにちは")

            clock.t = 4.0
            track.on_asr("zh", "今天天气很好")
            clock.t = 4.4
            track.on_mt("zh", "今日はいい天気です")

            clock.t = 6.0
            track.on_asr("ja", "ありがとう")
            clock.t = 6.3
            track.on_mt("ja", "谢谢")

            clock.t = 8.0
            closed = track.close()
            self.assertEqual(len(closed), 2)  # zh、ja 各一条未收尾（方向互不干扰）
            self.assertEqual([c.index for c in closed], [2, 3])

            text = path.read_text(encoding="utf-8")
            self.assertIn("1\n00:00:01,000 --> 00:00:04,000\n你好\nこんにちは\n\n", text)
            self.assertIn("2\n00:00:04,000 --> 00:00:08,000\n今天天气很好\n今日はいい天気です\n\n", text)
            self.assertIn("3\n00:00:06,000 --> 00:00:08,000\nありがとう\n谢谢\n\n", text)

    def test_close_uses_tail_when_utterance_just_started(self) -> None:
        clock = FakeClock()
        track = SubtitleTrack(clock=clock, tail=2.0)
        clock.t = 5.0
        track.on_asr("zh", "最后一句话")
        clock.t = 5.1
        track.on_mt("zh", "最後の一言")
        closed = track.close()
        self.assertEqual(len(closed), 1)
        self.assertAlmostEqual(closed[0].start, 5.0)
        self.assertAlmostEqual(closed[0].end, 7.0)

    def test_error_closes_without_translation(self) -> None:
        clock = FakeClock()
        track = SubtitleTrack(clock=clock)
        clock.t = 2.0
        track.on_asr("ja", "テスト")
        clock.t = 2.5
        track.on_error("ja")
        self.assertIsNone(track.current("ja"))
        self.assertEqual(track.close(), [])

    def test_empty_text_ignored(self) -> None:
        clock = FakeClock()
        track = SubtitleTrack(clock=clock)
        track.on_asr("zh", "   ")
        track.on_mt("ja", "")
        self.assertIsNone(track.current("zh"))
        self.assertIsNone(track.current("ja"))
        self.assertEqual(track.close(), [])

    def test_mt_without_asr_creates_cue(self) -> None:
        track = SubtitleTrack()
        cue = track.on_mt("zh", "只有译文")
        self.assertIsNotNone(cue)
        closed = track.close()
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0].original, "")
        self.assertEqual(closed[0].translation, "只有译文")
        self.assertIsInstance(closed[0], Cue)

    def test_cues_are_recorded_with_direction(self) -> None:
        """收尾的字幕保存在 track.cues 里，并带方向（会话保存/回放用）。"""
        clock = FakeClock()
        track = SubtitleTrack(clock=clock)
        clock.t = 1.0
        track.on_asr("zh", "你好")
        clock.t = 1.5
        track.on_mt("zh", "こんにちは")
        clock.t = 2.0
        track.on_mt("ja", "只有译文")
        clock.t = 3.0
        track.close()
        self.assertEqual(
            [(c.direction, c.original, c.translation) for c in track.cues],
            [("zh", "你好", "こんにちは"), ("ja", "", "只有译文")],
        )
        self.assertEqual([c.index for c in track.cues], [1, 2])

    def test_t0_aligns_subtitle_clock_with_recording(self) -> None:
        """传入录音开始时刻 t0 后，字幕时间相对录音起点（回放对齐用）。"""
        clock = FakeClock(100.0)
        track = SubtitleTrack(clock=clock, t0=95.0)
        self.assertAlmostEqual(track.now(), 5.0)
        clock.t = 102.0
        track.on_asr("zh", "你好")
        cue = track.current("zh")
        self.assertIsNotNone(cue)
        self.assertAlmostEqual(cue.start, 7.0)


if __name__ == "__main__":
    unittest.main()
