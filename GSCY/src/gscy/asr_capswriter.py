"""CapsWriter-Offline WebSocket 客户端（用于中文语音识别）。

协议（与 CapsWriter-Offline v2.x 的 core/protocol.py 一致）：
  客户端 -> 服务端：JSON AudioMessage
      {task_id, source:'mic', data:base64(float32 16k mono), is_final, time_start,
       seg_duration, seg_overlap, context, language}
  服务端 -> 客户端：JSON RecognitionMessage
      {task_id, is_final, duration, time_start, time_submit, time_complete,
       text, text_accu, tokens, timestamps}
服务端按 websocket 连接维护音频缓存，收到 is_final 才会提交最后一段并重置缓存，
因此每句话使用一条独立连接，并在收到 is_final 结果后才关闭。
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import logging
import sys
import time
import uuid
from typing import Any

import numpy as np
from websockets.asyncio.client import connect

from .config import CapsWriterConfig

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
BYTES_PER_SAMPLE = 4  # float32


def encode_audio_payload(samples: np.ndarray) -> str:
    """float32 单声道 PCM -> base64 字符串。"""
    arr = np.ascontiguousarray(np.asarray(samples, dtype=np.float32).reshape(-1))
    return base64.b64encode(arr.tobytes()).decode("ascii")


def build_audio_message(
    task_id: str,
    samples: np.ndarray,
    *,
    is_final: bool,
    time_start: float,
    seg_duration: float = 6.0,
    seg_overlap: float = 1.0,
    language: str = "zh",
) -> str:
    """构造 AudioMessage JSON（字段与 CapsWriter core/protocol.py 对齐）。"""
    payload: dict[str, Any] = {
        "task_id": task_id,
        "source": "mic",
        "data": encode_audio_payload(samples),
        "is_final": bool(is_final),
        "time_start": float(time_start),
        "seg_duration": float(seg_duration),
        "seg_overlap": float(seg_overlap),
        "context": "",
        "language": language,
    }
    return json.dumps(payload, ensure_ascii=False)


def parse_result_message(raw: str | bytes) -> dict[str, Any] | None:
    """解析 RecognitionMessage；非 JSON 返回 None。"""
    try:
        msg = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(msg, dict) or "task_id" not in msg:
        return None
    return msg


def pick_result_text(msg: dict[str, Any]) -> str:
    text = (msg.get("text") or "").strip()
    if text:
        return text
    return (msg.get("text_accu") or "").strip()


_ZHCONV: Any = None
_ZHCONV_LOADED = False


def simplify_chinese(text: str) -> str:
    """把繁体字转成简体（Qwen3-ASR 等引擎偶尔会输出繁体，如“開放時間”）。

    使用 CapsWriter 发行版自带的 ``core/tools/zhconv`` 词表；找不到词表时原样返回。
    """
    global _ZHCONV, _ZHCONV_LOADED
    if not _ZHCONV_LOADED:
        _ZHCONV_LOADED = True
        try:
            from .config import ROOT

            pkg_dir = ROOT / "vendor" / "CapsWriter-Offline" / "core" / "tools" / "zhconv"
            init = pkg_dir / "__init__.py"
            if init.exists():
                spec = importlib.util.spec_from_file_location(
                    "gscy._vendor_zhconv", init, submodule_search_locations=[str(pkg_dir)]
                )
                if spec is not None and spec.loader is not None:
                    module = importlib.util.module_from_spec(spec)
                    sys.modules[spec.name] = module
                    spec.loader.exec_module(module)
                    _ZHCONV = module.convert
        except Exception as exc:  # pragma: no cover - 词表缺失不影响识别
            logger.debug("加载简繁转换词表失败: %s", exc)
            _ZHCONV = None
    if _ZHCONV is None or not text:
        return text
    try:
        return _ZHCONV(text, "zh-cn")
    except Exception:  # pragma: no cover
        return text


class CapsWriterError(RuntimeError):
    """CapsWriter 服务端不可用或识别失败。"""


class CapsWriterASR:
    """把一句话音频发给 CapsWriter 服务端，取回中文识别文本。"""

    def __init__(self, cfg: CapsWriterConfig, timeout: float = 30.0):
        self.cfg = cfg
        self.timeout = timeout

    def ping(self, timeout: float = 3.0) -> bool:
        """探测服务端端口是否可连接。"""
        return asyncio.run(self._ping(timeout))

    async def _ping(self, timeout: float) -> bool:
        try:
            async with asyncio.timeout(timeout):
                async with connect(self.cfg.url, open_timeout=timeout, close_timeout=1):
                    return True
        except Exception:
            return False

    def transcribe(self, samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> str:
        if sample_rate != SAMPLE_RATE:
            raise ValueError(f"CapsWriter 需要 16k 音频，收到 {sample_rate}")
        return asyncio.run(self._transcribe(samples))

    async def _transcribe(self, samples: np.ndarray) -> str:
        task_id = uuid.uuid4().hex
        time_start = time.time()
        message = build_audio_message(
            task_id,
            samples,
            is_final=True,
            time_start=time_start,
            seg_duration=self.cfg.seg_duration,
            seg_overlap=self.cfg.seg_overlap,
            language=self.cfg.language,
        )
        try:
            async with asyncio.timeout(self.timeout):
                async with connect(
                    self.cfg.url,
                    max_size=None,
                    open_timeout=5,
                    close_timeout=2,
                    subprotocols=["binary"],
                ) as ws:
                    await ws.send(message)
                    async for raw in ws:
                        msg = parse_result_message(raw)
                        if not msg or msg.get("task_id") != task_id:
                            continue
                        if not msg.get("is_final"):
                            text = pick_result_text(msg)
                            if text:
                                logger.debug("CapsWriter 中间结果: %s", text)
                            continue
                        return simplify_chinese(pick_result_text(msg))
        except TimeoutError as exc:
            raise CapsWriterError("CapsWriter 识别超时") from exc
        except OSError as exc:
            raise CapsWriterError(f"无法连接 CapsWriter 服务端 {self.cfg.url}: {exc}") from exc
        raise CapsWriterError("CapsWriter 连接提前关闭，未收到最终结果")
