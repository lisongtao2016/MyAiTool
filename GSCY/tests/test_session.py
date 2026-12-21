import json
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

from gscy.session import (
    AUDIO_FILE,
    SESSION_FILE,
    TRANSCRIPT_FILE,
    ReplayPlayer,
    SessionRecorder,
    cues_at,
    format_clock,
    format_transcript,
    list_sessions,
    load_session,
    save_session,
)
from gscy.subtitles import Cue


class FormatTest(unittest.TestCase):
    def test_format_clock(self) -> None:
        self.assertEqual(format_clock(0), "00:00")
        self.assertEqual(format_clock(61.9), "01:01")
        self.assertEqual(format_clock(3661), "1:01:01")
        self.assertEqual(format_clock(-5), "00:00")

    def test_cues_at(self) -> None:
        cues = [Cue("a", "A", 0, 2), Cue("b", "B", 1, 3), Cue("c", "C", 5, 6)]
        self.assertEqual(cues_at(cues, 0.5), [0])
        self.assertEqual(cues_at(cues, 2.5), [1])
        self.assertEqual(cues_at(cues, 4.0), [1])  # 空档：保留最近一条已开始的
        self.assertEqual(cues_at(cues, 0.0), [0])
        self.assertEqual(cues_at([], 1.0), [])


class SessionRecorderTest(unittest.TestCase):
    @staticmethod
    def _read_wav(path: Path) -> tuple[int, int, int, bytes]:
        with wave.open(str(path), "rb") as fh:
            return (
                fh.getnchannels(),
                fh.getsampwidth(),
                fh.getframerate(),
                fh.readframes(fh.getnframes()),
            )

    def test_single_stream_writes_audio_wav(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rec = SessionRecorder(Path(tmp) / "s1", 16000, ["zh"])
            block = np.full(160, 0.5, dtype=np.float32)
            rec.write("zh", block)
            rec.write("zh", block)
            rec.write("other", block)  # 未知流忽略
            self.assertAlmostEqual(rec.duration, 320 / 16000)
            self.assertEqual(rec.audio_files, [AUDIO_FILE])
            rec.close()
            rec.close()  # 重复关闭无副作用
            path = Path(tmp) / "s1" / AUDIO_FILE
            channels, width, sr, raw = self._read_wav(path)
            self.assertEqual((channels, width, sr), (1, 2, 16000))
            pcm = np.frombuffer(raw, dtype="<i2")
            self.assertEqual(pcm.size, 320)
            self.assertTrue(np.all(pcm == int(0.5 * 32767)))

    def test_two_streams_write_separate_wavs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rec = SessionRecorder(Path(tmp) / "s2", 16000, ["zh", "ja"])
            rec.write("zh", np.ones(100, dtype=np.float32) * 0.25)
            rec.write("ja", np.ones(300, dtype=np.float32) * -0.25)
            rec.close()
            self.assertEqual(rec.audio_files, ["audio_zh.wav", "audio_ja.wav"])
            self.assertAlmostEqual(rec.duration, 300 / 16000)
            for name, frames in (("audio_zh.wav", 100), ("audio_ja.wav", 300)):
                _, _, _, raw = self._read_wav(Path(tmp) / "s2" / name)
                self.assertEqual(len(raw) // 2, frames)



class SessionFileTest(unittest.TestCase):
    @staticmethod
    def _cues() -> list[Cue]:
        return [
            Cue(original="你好", translation="こんにちは", start=1.0, end=3.5, index=1, direction="zh"),
            Cue(original="ありがとう", translation="谢谢", start=4.0, end=5.0, index=2, direction="ja"),
        ]

    def test_save_load_and_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "sessions" / "20261221-200000"
            save_session(
                folder,
                created=1000.0,
                direction="both",
                profile="low",
                sample_rate=16000,
                duration=12.5,
                audio_files=["audio_zh.wav", "audio_ja.wav"],
                cues=self._cues(),
            )
            payload = json.loads((folder / SESSION_FILE).read_text(encoding="utf-8"))
            self.assertEqual(payload["direction"], "both")
            self.assertEqual(payload["profile"], "low")
            self.assertEqual(payload["duration"], 12.5)
            self.assertEqual(payload["audio"], ["audio_zh.wav", "audio_ja.wav"])
            self.assertEqual(len(payload["cues"]), 2)
            self.assertEqual(payload["cues"][0]["direction"], "zh")

            text = (folder / TRANSCRIPT_FILE).read_text(encoding="utf-8")
            self.assertIn("中→日", text)
            self.assertIn("低配", text)
            self.assertIn("原文: 你好", text)
            self.assertIn("译文: こんにちは", text)
            self.assertIn("[00:01 - 00:03] 中→日", text)
            self.assertIn("[00:04 - 00:05] 日→中", text)

            session = load_session(folder)
            self.assertEqual(session.info.cue_count, 2)
            self.assertEqual(session.info.duration, 12.5)
            self.assertEqual(session.info.audio_files, ("audio_zh.wav", "audio_ja.wav"))
            self.assertEqual(session.cues[0], Cue("你好", "こんにちは", 1.0, 3.5, 1, "zh"))
            self.assertEqual(
                session.audio_paths, [folder / "audio_zh.wav", folder / "audio_ja.wav"]
            )

    def test_list_sessions_sorted_and_skips_broken(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            save_session(log_dir / "sessions" / "old", created=1000.0, direction="zh2ja", cues=[])
            save_session(
                log_dir / "sessions" / "new", created=2000.0, direction="ja2zh", cues=self._cues()
            )
            broken = log_dir / "sessions" / "broken"
            broken.mkdir(parents=True)
            (broken / SESSION_FILE).write_text("{not json", encoding="utf-8")
            (log_dir / "sessions" / "empty").mkdir()  # 没有 session.json
            infos = list_sessions(log_dir)
            self.assertEqual([i.directory.name for i in infos], ["new", "old"])
            self.assertEqual(infos[0].cue_count, 2)
            self.assertEqual(infos[1].direction, "zh2ja")
            self.assertEqual(list_sessions(log_dir / "nothing"), [])

    def test_format_transcript_unknown_values(self) -> None:
        text = format_transcript(
            [Cue(original="", translation="只有译文", start=0, end=1)],
            direction="nope",
            profile="weird",
            duration=0,
        )
        self.assertIn("只有译文", text)
        self.assertIn("weird", text)


class ReplayPlayerTest(unittest.TestCase):
    def test_load_reads_wav_into_samples(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rec = SessionRecorder(tmp, 8000, ["zh"])
            rec.write("zh", np.linspace(-0.5, 0.5, 800, dtype=np.float32))
            rec.close()
            player = ReplayPlayer(Path(tmp) / AUDIO_FILE)
            self.assertFalse(player.playing)
            player.load()
            self.assertEqual(player.samplerate, 8000)
            self.assertAlmostEqual(player.duration, 0.1, places=4)
            self.assertEqual(player.position, 0.0)
            player.stop()  # 没在播放时 stop 不报错

    def test_load_rejects_non_16bit_wav(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.wav"
            with wave.open(str(bad), "wb") as fh:
                fh.setnchannels(1)
                fh.setsampwidth(1)
                fh.setframerate(8000)
                fh.writeframes(b"\x80" * 10)
            with self.assertRaises(ValueError):
                ReplayPlayer(bad).load()


if __name__ == "__main__":
    unittest.main()
