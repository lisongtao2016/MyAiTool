import base64
import json
import unittest

import numpy as np

from gscy.asr_capswriter import (
    build_audio_message,
    encode_audio_payload,
    parse_result_message,
    pick_result_text,
)


class ProtocolTest(unittest.TestCase):
    def test_encode_audio_payload_roundtrip(self) -> None:
        samples = np.array([0.0, 0.25, -0.5, 1.0], dtype=np.float32)
        raw = base64.b64decode(encode_audio_payload(samples))
        self.assertEqual(raw, samples.tobytes())

    def test_build_audio_message_matches_server_fields(self) -> None:
        samples = np.zeros(1600, dtype=np.float32)
        msg = json.loads(
            build_audio_message(
                "task-1", samples, is_final=True, time_start=12.5, seg_duration=6.0, seg_overlap=1.0
            )
        )
        self.assertEqual(
            set(msg),
            {"task_id", "source", "data", "is_final", "time_start", "seg_duration", "seg_overlap", "context", "language"},
        )
        self.assertEqual(msg["task_id"], "task-1")
        self.assertEqual(msg["source"], "mic")
        self.assertTrue(msg["is_final"])
        self.assertEqual(msg["language"], "zh")
        self.assertEqual(msg["time_start"], 12.5)
        decoded = np.frombuffer(base64.b64decode(msg["data"]), dtype=np.float32)
        self.assertEqual(decoded.size, 1600)

    def test_parse_result_message(self) -> None:
        raw = json.dumps({"task_id": "t1", "is_final": True, "text": "你好", "text_accu": "你好"})
        msg = parse_result_message(raw)
        assert msg is not None
        self.assertEqual(msg["task_id"], "t1")
        self.assertIsNone(parse_result_message("not-json"))
        self.assertIsNone(parse_result_message(json.dumps({"foo": 1})))

    def test_pick_result_text_falls_back_to_accu(self) -> None:
        self.assertEqual(pick_result_text({"text": " 完整 "}), "完整")
        self.assertEqual(pick_result_text({"text": "", "text_accu": " 累计 "}), "累计")
        self.assertEqual(pick_result_text({}), "")


if __name__ == "__main__":
    unittest.main()
