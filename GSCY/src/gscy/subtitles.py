"""实时字幕：把 asr/mt 事件按方向配成字幕条，并追加写成标准 SRT 文件。"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


@dataclass
class Cue:
    """一条字幕：原文 + 译文；start / end 为相对字幕开始的秒数。"""

    original: str
    translation: str = ""
    start: float = 0.0
    end: float = 0.0
    index: int = 0
    direction: str = ""  # zh（中→日）/ ja（日→中）；为空表示未知


def format_srt_time(seconds: float) -> str:
    """秒 -> SRT 时间码 00:00:01,234。"""
    ms = int(round(max(seconds, 0.0) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def format_cue(cue: Cue) -> str:
    """一条字幕的 SRT 文本块。"""
    body = [line for line in (cue.original.strip(), cue.translation.strip()) if line]
    return (
        f"{cue.index}\n"
        f"{format_srt_time(cue.start)} --> {format_srt_time(cue.end)}\n"
        + "\n".join(body)
        + "\n\n"
    )


class SubtitleTrack:
    """按方向配对 asr / mt 事件。

    - ``on_asr``：开一条新字幕（同方向上一条先收尾）
    - ``on_mt``：给当前字幕补上译文
    - ``on_error``：翻译失败时收尾，避免一直挂着
    - ``close``：收尾全部未结束的字幕（退出时调用）

    每条字幕收尾时立即追加到 SRT 文件（若给了 path），顺序与时间码天然递增；
    同时记录在 ``cues`` 里，供会话保存/回放使用。

    ``t0`` 可指定时间轴 0 点（monotonic 秒）；录音会话传入录音开始时刻，
    这样字幕的 start/end 与录音 WAV 的时间轴一致。
    """

    def __init__(
        self,
        path: str | Path | None = None,
        clock: Callable[[], float] = time.monotonic,
        tail: float = 2.0,
        t0: float | None = None,
    ) -> None:
        self.path = Path(path) if path else None
        self._clock = clock
        self._t0 = clock() if t0 is None else t0
        self._tail = tail
        self._open: dict[str, Cue] = {}
        self.cues: list[Cue] = []
        self._count = 0
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text("", encoding="utf-8")

    def now(self) -> float:
        return self._clock() - self._t0

    def current(self, direction: str) -> Cue | None:
        """当前未收尾的字幕（界面实时显示用）。"""
        return self._open.get(direction)

    def on_asr(self, direction: str, text: str) -> None:
        text = text.strip()
        if not text:
            return
        self._close(direction)
        self._open[direction] = Cue(
            original=text, start=self.now(), end=self.now(), direction=direction
        )

    def on_mt(self, direction: str, text: str) -> Cue | None:
        text = text.strip()
        if not text:
            return self.current(direction)
        cue = self._open.get(direction)
        if cue is None:
            cue = Cue(original="", start=self.now(), end=self.now(), direction=direction)
            self._open[direction] = cue
        cue.translation = text
        return cue

    def on_error(self, direction: str) -> None:
        self._close(direction)

    def close(self) -> list[Cue]:
        """收尾全部字幕并返回它们。"""
        closed: list[Cue] = []
        for direction in list(self._open):
            cue = self._close(direction, min_tail=self._tail)
            if cue is not None:
                closed.append(cue)
        return closed

    def _close(self, direction: str, min_tail: float = 0.0) -> Cue | None:
        cue = self._open.pop(direction, None)
        if cue is None:
            return None
        cue.end = max(self.now(), cue.start + min_tail, cue.start + 0.2)
        if not (cue.original or cue.translation):
            return None
        self._count += 1
        cue.index = self._count
        self.cues.append(cue)
        if self.path is not None:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(format_cue(cue))
        return cue
