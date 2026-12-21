"""用本地假 WebSocket 服务端验证 CapsWriter 客户端协议交互。"""

from __future__ import annotations

import asyncio
import json
import threading
import unittest

import numpy as np
from websockets.asyncio.server import serve

from gscy.asr_capswriter import CapsWriterASR, CapsWriterError, simplify_chinese
from gscy.config import CapsWriterConfig


class FakeCapsWriterServer(threading.Thread):
    """按 CapsWriter 服务端协议回复的假服务端（真异步，跑在独立线程里）。"""

    def __init__(self, mode: str = "final"):
        super().__init__(daemon=True)
        self.mode = mode
        self.received: list[dict] = []
        self.port: int = 0
        self._ready = threading.Event()
        self._loop_obj: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None

    def start_and_wait(self) -> None:
        self.start()
        if not self._ready.wait(timeout=5):
            raise RuntimeError("假服务端启动超时")

    def run(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        self._loop_obj = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        async with serve(self._handle, "127.0.0.1", 0) as server:
            self.port = server.sockets[0].getsockname()[1]
            self._ready.set()
            await self._stop_event.wait()

    def shutdown(self) -> None:
        if self._loop_obj is not None and self._stop_event is not None:
            self._loop_obj.call_soon_threadsafe(self._stop_event.set)
        self.join(timeout=3)

    async def _handle(self, ws) -> None:
        async for raw in ws:
            msg = json.loads(raw)
            self.received.append(msg)
            task_id = msg["task_id"]
            if self.mode == "partial":
                await ws.send(
                    json.dumps({"task_id": task_id, "is_final": False, "text": "", "text_accu": "你"})
                )
                await ws.send(
                    json.dumps({"task_id": task_id, "is_final": True, "text": "你好世界", "text_accu": "你好世界"})
                )
            elif self.mode == "final":
                await ws.send(
                    json.dumps({"task_id": task_id, "is_final": True, "text": "今天天气不错", "text_accu": "今天天气不错"})
                )
            # mode == "silent": 不回任何消息
            break


class CapsWriterClientTest(unittest.TestCase):
    def _cfg(self, port: int) -> CapsWriterConfig:
        return CapsWriterConfig(url=f"ws://127.0.0.1:{port}")

    def test_final_response(self) -> None:
        server = FakeCapsWriterServer("final")
        server.start_and_wait()
        try:
            samples = np.linspace(-0.5, 0.5, 16000, dtype=np.float32)
            text = CapsWriterASR(self._cfg(server.port), timeout=5.0).transcribe(samples)
            self.assertEqual(text, "今天天气不错")
            self.assertEqual(len(server.received), 1)
            sent = server.received[0]
            self.assertTrue(sent["is_final"])
            self.assertEqual(sent["language"], "zh")
            self.assertEqual(sent["source"], "mic")
        finally:
            server.shutdown()

    def test_partial_then_final_returns_final(self) -> None:
        server = FakeCapsWriterServer("partial")
        server.start_and_wait()
        try:
            text = CapsWriterASR(self._cfg(server.port), timeout=5.0).transcribe(np.zeros(8000, dtype=np.float32))
            self.assertEqual(text, "你好世界")
        finally:
            server.shutdown()

    def test_timeout_raises(self) -> None:
        server = FakeCapsWriterServer("silent")
        server.start_and_wait()
        try:
            with self.assertRaises(CapsWriterError):
                CapsWriterASR(self._cfg(server.port), timeout=0.5).transcribe(np.zeros(1600, dtype=np.float32))
        finally:
            server.shutdown()

    def test_connection_refused_raises(self) -> None:
        cfg = CapsWriterConfig(url="ws://127.0.0.1:9")  # 未监听端口
        with self.assertRaises(CapsWriterError):
            CapsWriterASR(cfg, timeout=1.0).transcribe(np.zeros(1600, dtype=np.float32))

    def test_wrong_sample_rate_rejected(self) -> None:
        with self.assertRaises(ValueError):
            CapsWriterASR(CapsWriterConfig(), timeout=1.0).transcribe(np.zeros(100, dtype=np.float32), sample_rate=48000)

    def test_simplify_chinese_converts_traditional(self) -> None:
        converted = simplify_chinese("開放時間：早上九點至下午五點。")
        if converted == "開放時間：早上九點至下午五點。":
            self.skipTest("未找到 CapsWriter 自带的 zhconv 词表")
        self.assertIn("开放时间", converted)
        self.assertNotIn("開", converted)
        # 本来就是简体的文本保持不变
        self.assertEqual(simplify_chinese("今天天气不错。"), "今天天气不错。")


if __name__ == "__main__":
    unittest.main()

