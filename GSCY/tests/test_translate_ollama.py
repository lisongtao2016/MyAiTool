"""验证 Ollama 模型检测与自动下载（不依赖真实 Ollama，用假的 httpx.Client）。"""

from __future__ import annotations

import json
import unittest
from unittest import mock

import httpx

from gscy.config import OllamaConfig
from gscy.translate import (
    JA_TO_ZH,
    ZH_TO_JA,
    OllamaTranslator,
    installed_ollama_models,
    ollama_model_ready,
    ollama_models,
    pull_ollama_model,
)


class _FakeResponse:
    def __init__(self, payload=None, lines=None, exc: Exception | None = None):
        self._payload = payload or {}
        self._lines = lines or []
        self._exc = exc

    def raise_for_status(self) -> None:
        if self._exc is not None:
            raise self._exc

    def json(self):
        return self._payload

    def iter_lines(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class _FakeClient:
    def __init__(self, responses: list[_FakeResponse]):
        self._responses = list(responses)
        self.calls: list[tuple] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def get(self, url, **kwargs):
        self.calls.append(("GET", url))
        return self._responses.pop(0)

    def stream(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs.get("json")))
        return self._responses.pop(0)


class OllamaModelTest(unittest.TestCase):
    def test_installed_and_ready(self) -> None:
        cfg = OllamaConfig(model="qwen3:1.7b")
        resp = _FakeResponse({"models": [{"name": "qwen3:1.7b"}, {"name": "gemma4:12b"}]})
        client = _FakeClient([resp])
        with mock.patch("gscy.translate.httpx.Client", return_value=client):
            self.assertEqual(installed_ollama_models(cfg), {"qwen3:1.7b", "gemma4:12b"})
        client = _FakeClient([resp])
        with mock.patch("gscy.translate.httpx.Client", return_value=client):
            self.assertTrue(ollama_model_ready(cfg))

        # 不带 tag 的模型名匹配 name:latest
        resp_latest = _FakeResponse({"models": [{"name": "gemma4:latest"}]})
        with mock.patch("gscy.translate.httpx.Client", return_value=_FakeClient([resp_latest])):
            self.assertTrue(ollama_model_ready(OllamaConfig(model="gemma4")))

        # 连不上 Ollama 时返回 None（不抛异常）
        def boom(*args, **kwargs):
            raise httpx.ConnectError("refused")

        with mock.patch("gscy.translate.httpx.Client", side_effect=boom):
            self.assertIsNone(installed_ollama_models(cfg))
            self.assertIsNone(ollama_model_ready(cfg))

    def test_ollama_models_with_sizes_sorted(self) -> None:
        """/api/tags 的结果整理成 (名称, 字节数) 并按体积升序（界面下拉框展示用）。"""
        cfg = OllamaConfig(model="qwen3:1.7b")
        resp = _FakeResponse(
            {
                "models": [
                    {"name": "gemma4:12b", "size": 8_000_000_000},
                    {"name": "demonbyron/HY-MT1.5-1.8B:latest", "size": 1_200_000_000},
                    {"name": "", "size": 1},
                    "not-a-dict",
                ]
            }
        )
        with mock.patch("gscy.translate.httpx.Client", return_value=_FakeClient([resp])):
            self.assertEqual(
                ollama_models(cfg),
                [
                    ("demonbyron/HY-MT1.5-1.8B:latest", 1_200_000_000),
                    ("gemma4:12b", 8_000_000_000),
                ],
            )

        def boom(*args, **kwargs):
            raise httpx.ConnectError("refused")

        with mock.patch("gscy.translate.httpx.Client", side_effect=boom):
            self.assertIsNone(ollama_models(cfg))

    def test_pull_reports_progress_and_completion(self) -> None:
        lines = [
            json.dumps({"status": "pulling manifest"}),
            json.dumps({"status": "downloading", "total": 1000, "completed": 50}),
            json.dumps({"status": "downloading", "total": 1000, "completed": 120}),
            json.dumps({"status": "downloading", "total": 1000, "completed": 620}),
            json.dumps({"status": "verifying sha256 digest"}),
            json.dumps({"status": "success"}),
        ]
        cfg = OllamaConfig(model="qwen3:1.7b")
        client = _FakeClient([_FakeResponse(lines=lines)])
        progress: list[str] = []
        with mock.patch("gscy.translate.httpx.Client", return_value=client):
            pull_ollama_model(cfg, on_progress=progress.append)
        method, url, payload = client.calls[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "http://127.0.0.1:11434/api/pull")
        self.assertEqual(payload, {"model": "qwen3:1.7b", "stream": True})
        # 百分比按每 10% 一档汇报：5% / 12% / 62%；另有阶段变化与完成提示
        self.assertEqual(sum("下载 qwen3:1.7b: " in p and p.endswith("%") for p in progress), 3)
        self.assertIn("下载 qwen3:1.7b: 5%", progress)
        self.assertIn("下载 qwen3:1.7b: 62%", progress)
        self.assertIn("下载 qwen3:1.7b: pulling manifest", progress)
        self.assertIn("下载 qwen3:1.7b: success", progress)
        self.assertEqual(progress[-1], "模型 qwen3:1.7b 下载完成")

    def test_pull_error_raises(self) -> None:
        cfg = OllamaConfig(model="qwen3:1.7b")
        client = _FakeClient([_FakeResponse(lines=[json.dumps({"error": "model not found"})])])
        with mock.patch("gscy.translate.httpx.Client", return_value=client):
            with self.assertRaises(RuntimeError):
                pull_ollama_model(cfg)

        def boom(*args, **kwargs):
            raise httpx.ConnectError("refused")

        with mock.patch("gscy.translate.httpx.Client", side_effect=boom):
            with self.assertRaises(RuntimeError):
                pull_ollama_model(cfg)


class _FakePostClient:
    """只实现 post 的假 httpx.Client：记录调用次数并返回固定译文。"""

    def __init__(self, content: str):
        self.content = content
        self.calls: list[dict] = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return _FakeResponse({"message": {"content": self.content}})

    def close(self) -> None:
        pass


class OllamaTranslatorTest(unittest.TestCase):
    def test_repeated_text_uses_cache(self) -> None:
        """同一句原文第二次直接命中缓存，不再请求 Ollama；不同方向分开缓存。"""
        client = _FakePostClient("好的。")
        with mock.patch("gscy.translate.httpx.Client", return_value=client):
            tr = OllamaTranslator(OllamaConfig(model="demonbyron/HY-MT1.5-1.8B"))
            self.assertEqual(tr.translate("はい。", JA_TO_ZH), "好的。")
            self.assertEqual(tr.translate("  はい。  ", JA_TO_ZH), "好的。")
            self.assertEqual(len(client.calls), 1)
            self.assertEqual(client.calls[0]["json"]["model"], "demonbyron/HY-MT1.5-1.8B")
            # 同一文本但方向不同：不能复用中文方向的缓存
            tr.translate("はい。", ZH_TO_JA)
            self.assertEqual(len(client.calls), 2)
            self.assertEqual(tr.translate("", JA_TO_ZH), "")
            self.assertEqual(len(client.calls), 2)


if __name__ == "__main__":
    unittest.main()
