"""会话录制 / 保存 / 回放：录音 WAV + 翻译文字（session.json / transcript.txt）+ 读取历史会话。

一次同传会话保存到 ``logs/sessions/<时间戳>/``：

- ``audio.wav``（只有一路输入）或 ``audio_zh.wav`` + ``audio_ja.wav``（双向两路不同设备）
  —— 16 kHz 单声道 PCM16，内容就是 VAD/ASR 用的音频；
- ``subtitles.srt`` —— 实时字幕（由 gui 的 SubtitleTrack 写入，时间轴与录音对齐）；
- ``session.json`` —— 会话元数据 + 字幕条目（原文 / 译文 / 起止秒数），供历史列表与回放使用；
- ``transcript.txt`` —— 人能直接打开看的纯文本（原文 + 译文）。
"""

from __future__ import annotations

import json
import logging
import threading
import time
import wave
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

import numpy as np
import sounddevice as sd

from .audio import pick_output_device, resample_audio
from .config import PROFILES
from .subtitles import Cue

logger = logging.getLogger(__name__)

SESSION_FORMAT = 1
SESSION_FILE = "session.json"
TRANSCRIPT_FILE = "transcript.txt"
SUBTITLE_FILE = "subtitles.srt"
AUDIO_FILE = "audio.wav"
SESSIONS_DIR = "sessions"

DIRECTION_TITLES = {"zh2ja": "中→日", "ja2zh": "日→中", "both": "双向（中↔日）"}
_CUE_DIR_TITLES = {"zh": "中→日", "ja": "日→中"}


def format_clock(seconds: float) -> str:
    """秒 -> 可读时长：mm:ss（超过 1 小时为 h:mm:ss）。"""
    total = int(max(float(seconds), 0.0))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


# ---------------------------------------------------------------------- 录音（写 WAV）
class SessionRecorder:
    """把采集到的 16k 单声道音频逐块写入 WAV（PCM16），供事后回放。

    ``names`` 是采集流的名字（zh / ja / shared）；只有一路时写 ``audio.wav``，
    多路时每路写 ``audio_<name>.wav``。``write`` 可在采集线程里调用，线程安全。
    """

    def __init__(
        self,
        directory: str | Path,
        sample_rate: int = 16000,
        names: Iterable[str] = ("zh",),
    ) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.sample_rate = int(sample_rate)
        unique: list[str] = []
        for name in names:
            if name and name not in unique:
                unique.append(name)
        if not unique:
            unique = ["zh"]
        self._single = len(unique) == 1
        self._writers: dict[str, wave.Wave_write] = {}
        self._files: dict[str, str] = {}
        self._frames: dict[str, int] = {}
        self._lock = threading.Lock()
        self._closed = False
        self.created = time.time()
        try:
            for name in unique:
                filename = AUDIO_FILE if self._single else f"audio_{name}.wav"
                fh = wave.open(str(self.directory / filename), "wb")
                fh.setnchannels(1)
                fh.setsampwidth(2)
                fh.setframerate(self.sample_rate)
                self._writers[name] = fh
                self._files[name] = filename
                self._frames[name] = 0
        except Exception:
            for fh in self._writers.values():
                try:
                    fh.close()
                except Exception:  # pragma: no cover
                    pass
            raise
        # 音频时间轴 0 点（monotonic），字幕时间轴与它对齐（见 pipeline.Interpreter.session_t0）
        self.started_at = time.monotonic()

    def write(self, name: str, block: np.ndarray) -> None:
        """追加一块 float32 单声道音频（[-1, 1]）。"""
        with self._lock:
            writer = self._writers.get(name)
            if self._closed or writer is None:
                return
            x = np.asarray(block, dtype=np.float32).reshape(-1)
            if x.size == 0:
                return
            pcm = np.clip(x * 32767.0, -32768.0, 32767.0).astype("<i2")
            writer.writeframes(pcm.tobytes())
            self._frames[name] += int(pcm.size)

    @property
    def duration(self) -> float:
        """最长一路已录时长（秒）。"""
        with self._lock:
            if not self._frames:
                return 0.0
            return max(self._frames.values()) / self.sample_rate

    @property
    def audio_files(self) -> list[str]:
        with self._lock:
            return [self._files[name] for name in self._files]

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for name, fh in self._writers.items():
                try:
                    fh.close()
                except Exception:  # pragma: no cover - 关闭失败只记录
                    logger.exception("关闭录音文件失败: %s", self._files.get(name))
            self._writers.clear()


# ---------------------------------------------------------------------- 会话文件
@dataclass
class SessionInfo:
    """历史会话的概要信息（列表用）。"""

    directory: Path
    created: float
    direction: str = ""
    profile: str = ""
    duration: float = 0.0
    audio_files: tuple[str, ...] = ()
    cue_count: int = 0


@dataclass
class Session:
    """读出来的完整会话：概要 + 字幕条目。"""

    info: SessionInfo
    cues: list[Cue]

    @property
    def audio_paths(self) -> list[Path]:
        return [self.info.directory / name for name in self.info.audio_files]


def _profile_label(profile: str) -> str:
    preset = PROFILES.get(str(profile).strip().lower())
    return preset.label if preset is not None else str(profile)


def format_transcript(
    cues: Iterable[Cue],
    *,
    created: float | None = None,
    direction: str = "",
    profile: str = "",
    duration: float = 0.0,
) -> str:
    """生成 transcript.txt 文本：标题 + 每条字幕（时间 / 原文 / 译文）。"""
    stamp = datetime.fromtimestamp(created if created is not None else time.time())
    lines = [
        "GSCY 会话记录",
        f"时间: {stamp.strftime('%Y-%m-%d %H:%M:%S')}",
        f"方向: {DIRECTION_TITLES.get(direction, direction or '-')}    "
        f"性能档位: {_profile_label(profile) if profile else '-'}    "
        f"录音时长: {format_clock(duration)}",
        "",
    ]
    for cue in cues:
        title = _CUE_DIR_TITLES.get(cue.direction, cue.direction)
        span = f"{format_clock(cue.start)} - {format_clock(cue.end)}"
        lines.append(f"[{span}] {title}".rstrip())
        if cue.original:
            lines.append(f"原文: {cue.original}")
        if cue.translation:
            lines.append(f"译文: {cue.translation}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def save_session(
    directory: str | Path,
    *,
    created: float | None = None,
    direction: str = "",
    profile: str = "",
    sample_rate: int = 16000,
    duration: float = 0.0,
    audio_files: Iterable[str] = (),
    cues: Iterable[Cue] = (),
) -> Path:
    """把会话元数据与字幕写到 ``session.json`` / ``transcript.txt``（录音 WAV 已在目录里）。"""
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    created_ts = float(created) if created is not None else time.time()
    cue_list = list(cues)
    files = [str(name) for name in audio_files]
    payload = {
        "format": SESSION_FORMAT,
        "created": created_ts,
        "direction": direction,
        "profile": profile,
        "sample_rate": int(sample_rate),
        "duration": round(float(duration), 3),
        "audio": files,
        "cues": [
            {
                "index": cue.index,
                "direction": cue.direction,
                "start": round(float(cue.start), 3),
                "end": round(float(cue.end), 3),
                "original": cue.original,
                "translation": cue.translation,
            }
            for cue in cue_list
        ],
    }
    (folder / SESSION_FILE).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (folder / TRANSCRIPT_FILE).write_text(
        format_transcript(
            cue_list,
            created=created_ts,
            direction=direction,
            profile=profile,
            duration=duration,
        ),
        encoding="utf-8",
    )
    return folder


def _parse_session_payload(directory: Path, payload: dict) -> tuple[SessionInfo, list[Cue]]:
    cues: list[Cue] = []
    for raw in payload.get("cues") or []:
        cues.append(
            Cue(
                original=str(raw.get("original", "")),
                translation=str(raw.get("translation", "")),
                start=float(raw.get("start", 0.0)),
                end=float(raw.get("end", 0.0)),
                index=int(raw.get("index", 0)),
                direction=str(raw.get("direction", "")),
            )
        )
    info = SessionInfo(
        directory=directory,
        created=float(payload.get("created", directory.stat().st_mtime)),
        direction=str(payload.get("direction", "")),
        profile=str(payload.get("profile", "")),
        duration=float(payload.get("duration", 0.0)),
        audio_files=tuple(str(name) for name in (payload.get("audio") or [])),
        cue_count=len(cues),
    )
    return info, cues


def load_session(directory: str | Path) -> Session:
    """读取一个会话目录（session.json + 其中的字幕条目）。"""
    folder = Path(directory)
    payload = json.loads((folder / SESSION_FILE).read_text(encoding="utf-8"))
    info, cues = _parse_session_payload(folder, payload)
    return Session(info=info, cues=cues)


def list_sessions(log_dir: str | Path) -> list[SessionInfo]:
    """扫描 ``<log_dir>/sessions/*/session.json``，按时间从新到旧返回会话概要。"""
    root = Path(log_dir) / SESSIONS_DIR
    if not root.is_dir():
        return []
    result: list[SessionInfo] = []
    for child in root.iterdir():
        if not child.is_dir() or not (child / SESSION_FILE).exists():
            continue
        try:
            payload = json.loads((child / SESSION_FILE).read_text(encoding="utf-8"))
            info, _cues = _parse_session_payload(child, payload)
        except Exception as exc:  # 损坏的会话跳过，不影响其他记录
            logger.warning("跳过无法读取的会话 %s: %s", child, exc)
            continue
        result.append(info)
    result.sort(key=lambda item: item.created, reverse=True)
    return result


def cues_at(cues: Iterable[Cue], t: float) -> list[int]:
    """返回 t 秒时正在显示的字幕下标（start <= t < end）；没有时返回最近一条已开始的。"""
    items = list(cues)
    active = [i for i, cue in enumerate(items) if cue.start <= t < cue.end]
    if active:
        return active
    started = [i for i, cue in enumerate(items) if cue.start <= t]
    return [started[-1]] if started else []


# ---------------------------------------------------------------------- 回放
class ReplayPlayer:
    """回放一个 WAV 录音：后台线程播放，``position`` 给出当前播放到第几秒。"""

    def __init__(self, path: str | Path, device_spec: str = "") -> None:
        self.path = Path(path)
        self.device_spec = device_spec
        self.samplerate = 0
        self.duration = 0.0
        self._samples: np.ndarray | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._position = 0.0

    def load(self) -> None:
        """把 WAV 读成 float32 单声道样本（PCM16）。"""
        with wave.open(str(self.path), "rb") as fh:
            sampwidth = fh.getsampwidth()
            if sampwidth != 2:
                raise ValueError(f"不支持的 WAV 位深: {sampwidth * 8} bit（只支持 16 bit）")
            channels = fh.getnchannels()
            sr = fh.getframerate()
            raw = fh.readframes(fh.getnframes())
        if channels < 1:
            raise ValueError("WAV 没有声道数据")
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        if channels > 1:
            data = data.reshape(-1, channels).mean(axis=1)
        self._samples = np.ascontiguousarray(data, dtype=np.float32)
        self.samplerate = int(sr)
        self.duration = data.size / sr if sr > 0 else 0.0

    @property
    def playing(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def position(self) -> float:
        """当前播放位置（秒，0 ~ duration）。"""
        with self._lock:
            return min(self.duration, max(0.0, self._position))

    def _set_position(self, value: float) -> None:
        with self._lock:
            self._position = max(0.0, value)

    def start(self) -> None:
        """开始播放（阻塞操作在后台线程）；已在播放时忽略。"""
        if self.playing:
            return
        if self._samples is None:
            self.load()
        self._stop.clear()
        self._set_position(0.0)
        self._thread = threading.Thread(target=self._run, name="replay-player", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        samples = self._samples
        if samples is None or samples.size == 0 or self.samplerate <= 0:
            return
        total = samples.size / self.samplerate
        stream: sd.OutputStream | None = None
        try:
            device = pick_output_device(self.device_spec)
            info = sd.query_devices(device.index)
            out_sr = int(info["default_samplerate"])
            channels = 1 if info["max_output_channels"] < 2 else 2
            data = resample_audio(samples, self.samplerate, out_sr)
            if channels > 1:
                data = np.repeat(data[:, None], channels, axis=1)
            stream = sd.OutputStream(
                device=device.index,
                samplerate=out_sr,
                channels=channels,
                dtype="float32",
            )
            stream.start()
            chunk = max(1, int(out_sr * 0.1))  # 100ms 一块：停止/进度更及时
            for start in range(0, data.shape[0], chunk):
                if self._stop.is_set():
                    break
                piece = np.ascontiguousarray(data[start : start + chunk], dtype=np.float32)
                stream.write(piece)
                played = min(total, (start + piece.shape[0]) / out_sr)
                self._set_position(played)
            else:
                self._set_position(total)
        except Exception:  # pragma: no cover - 播放失败由界面提示，不崩溃
            logger.exception("回放录音失败: %s", self.path)
        finally:
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:  # pragma: no cover
                    pass

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2.0)

