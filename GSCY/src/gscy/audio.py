"""音频采集 / 播放 / 重采样（基于 sounddevice + PortAudio）。"""

from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass

import numpy as np
import sounddevice as sd

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DeviceInfo:
    index: int
    name: str
    hostapi: str

    @property
    def label(self) -> str:
        return f"{self.index}: {self.name} [{self.hostapi}]"


def list_input_devices() -> list[DeviceInfo]:
    """列出所有可录音的输入设备。"""
    hostapis = sd.query_hostapis()
    result: list[DeviceInfo] = []
    for idx, dev in enumerate(sd.query_devices()):
        if dev["max_input_channels"] <= 0:
            continue
        api = hostapis[dev["hostapi"]]["name"]
        result.append(DeviceInfo(idx, dev["name"], api))
    return result


def list_output_devices() -> list[DeviceInfo]:
    """列出所有可播报的输出设备。"""
    hostapis = sd.query_hostapis()
    result: list[DeviceInfo] = []
    for idx, dev in enumerate(sd.query_devices()):
        if dev["max_output_channels"] <= 0:
            continue
        api = hostapis[dev["hostapi"]]["name"]
        result.append(DeviceInfo(idx, dev["name"], api))
    return result


_MIC_HINTS = ("麦克风", "microphone", "mic")
_NOT_MIC_HINTS = ("立体声混音", "stereo mix", "线路", "line in", "what u hear")


def _prefer_api(devices: list[DeviceInfo]) -> list[DeviceInfo]:
    """优先 WASAPI，其次 DirectSound/MME，最后 WDM-KS（WDM-KS 独占性较强）。"""
    order = ("WASAPI", "DirectSound", "MME", "WDM-KS")
    for key in order:
        subset = [d for d in devices if key in d.hostapi]
        if subset:
            return subset
    return devices


def _match_device(spec: str, devices: list[DeviceInfo], default_index: int | None) -> DeviceInfo:
    """根据名称子串挑选设备；空串时尽量选默认麦克风。"""
    if not spec:
        if not devices:
            raise RuntimeError("系统没有任何可用音频设备")
        for dev in devices:
            if dev.index == default_index:
                return dev
        # 没有系统默认设备：优先“麦克风”类输入，避开线路输入/立体声混音
        candidates = _prefer_api(devices)
        for dev in candidates:
            low = dev.name.casefold()
            if any(h in low for h in _MIC_HINTS) and not any(h in low for h in _NOT_MIC_HINTS):
                return dev
        return candidates[0]

    needle = spec.strip().casefold()
    matches = [d for d in devices if needle in d.name.casefold()]
    if not matches:
        raise RuntimeError(f"找不到名称包含 “{spec}” 的音频设备")
    return _prefer_api(matches)[0]


def pick_input_device(spec: str) -> DeviceInfo:
    default_in = sd.default.device[0]
    return _match_device(spec, list_input_devices(), default_in if default_in >= 0 else None)


def pick_output_device(spec: str) -> DeviceInfo:
    default_out = sd.default.device[1]
    return _match_device(spec, list_output_devices(), default_out if default_out >= 0 else None)


def resample_audio(samples: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    """单声道 float32 重采样。降采样时先做简单滑动平均低通，再线性插值。"""
    x = np.asarray(samples, dtype=np.float32).reshape(-1)
    if sr_in == sr_out or x.size == 0:
        return x
    if sr_in > sr_out:
        ratio = sr_in / sr_out
        win = int(round(ratio))
        if win > 1:
            kernel = np.ones(win, dtype=np.float32) / win
            x = np.convolve(x, kernel, mode="same").astype(np.float32)
    n_out = int(round(x.size * sr_out / sr_in))
    if n_out <= 1:
        return np.zeros(0, dtype=np.float32)
    pos = np.linspace(0.0, x.size - 1, n_out, dtype=np.float64)
    return np.interp(pos, np.arange(x.size, dtype=np.float64), x).astype(np.float32)


class AudioInput:
    """采集指定输入设备，回调中重采样为 16k 单声道 float32 并放入队列。"""

    def __init__(
        self,
        device_spec: str = "",
        target_sr: int = 16000,
        max_queue: int = 400,
        device: DeviceInfo | None = None,
    ):
        self.device_spec = device_spec
        self.target_sr = target_sr
        self.queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=max_queue)
        self.device: DeviceInfo | None = device
        self.device_sr = target_sr
        self._stream: sd.InputStream | None = None
        self._lock = threading.Lock()
        self._callback_errors = 0

    def start(self) -> None:
        device = self.device or pick_input_device(self.device_spec)
        dev_info = sd.query_devices(device.index)
        device_sr = int(dev_info["default_samplerate"])
        channels = 1 if dev_info["max_input_channels"] < 2 else 2
        self.device = device
        self.device_sr = device_sr
        self._stream = self._open_stream(device, channels, device_sr)
        self._stream.start()
        logger.info("录音设备已开启: %s (%d Hz, %d ch)", device.label, device_sr, channels)

    def _open_stream(self, device: DeviceInfo, channels: int, device_sr: int) -> sd.InputStream:
        """打开输入流；立体声失败时回退单声道（某些驱动/独占模式下只允许特定声道数）。"""
        last_exc: Exception | None = None
        for ch in (channels, 1) if channels > 1 else (1,):
            try:
                stream = sd.InputStream(
                    device=device.index,
                    channels=ch,
                    samplerate=device_sr,
                    dtype="float32",
                    blocksize=0,
                    callback=self._callback,
                )
            except sd.PortAudioError as exc:
                last_exc = exc
                logger.warning("打开输入流失败（%d ch）: %s", ch, exc)
                continue
            self.device_sr = device_sr
            if ch != channels:
                logger.info("已回退为单声道采集: %s", device.label)
            return stream
        assert last_exc is not None
        raise last_exc

    def _callback(self, indata, frames, time_info, status) -> None:
        if status:
            self._callback_errors += 1
            if self._callback_errors <= 3:
                logger.warning("音频输入状态: %s", status)
        mono = indata.mean(axis=1).astype(np.float32) if indata.ndim > 1 else indata.astype(np.float32)
        block = resample_audio(mono, self.device_sr, self.target_sr)
        if block.size == 0:
            return
        try:
            self.queue.put_nowait(block)
        except queue.Full:
            # 队列已满：丢弃最旧的一块，保证实时性
            try:
                self.queue.get_nowait()
                self.queue.put_nowait(block)
            except queue.Empty:  # pragma: no cover
                pass

    def stop(self) -> None:
        with self._lock:
            stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception as exc:  # pragma: no cover - 关闭失败不影响退出
                logger.warning("关闭输入流失败: %s", exc)


class AudioPlayer:
    """串行播报队列：TTS 合成的音频依次播放，避免两个方向互相打断。"""

    def __init__(self, device_spec: str = ""):
        self.device_spec = device_spec
        self._queue: queue.Queue[tuple[np.ndarray, int] | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._device_index: int | None = None
        self._device_sr = 48000
        self._channels = 1
        self._enabled = True

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = bool(value)

    def start(self) -> None:
        device = pick_output_device(self.device_spec)
        info = sd.query_devices(device.index)
        self._device_index = device.index
        self._device_sr = int(info["default_samplerate"])
        self._channels = 1 if info["max_output_channels"] < 2 else 2
        logger.info("播报设备: %s (%d Hz, %d ch)", device.label, self._device_sr, self._channels)
        self._thread = threading.Thread(target=self._run, name="audio-player", daemon=True)
        self._thread.start()

    def enqueue(self, samples: np.ndarray, samplerate: int) -> None:
        if not self._enabled or samples.size == 0:
            return
        self._queue.put((samples, samplerate))

    def clear(self) -> None:
        """丢弃尚未播放的片段。"""
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def _run(self) -> None:
        stream: sd.OutputStream | None = None
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    break
                samples, sr = item
                if stream is None:
                    stream = sd.OutputStream(
                        device=self._device_index,
                        samplerate=self._device_sr,
                        channels=self._channels,
                        dtype="float32",
                    )
                    stream.start()
                data = resample_audio(samples, sr, self._device_sr)
                if self._channels > 1:
                    data = np.repeat(data[:, None], self._channels, axis=1)
                stream.write(np.ascontiguousarray(data, dtype=np.float32))
        except Exception as exc:  # pragma: no cover
            logger.exception("播报线程异常: %s", exc)
        finally:
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:  # pragma: no cover
                    pass

    def stop(self) -> None:
        self._queue.put(None)
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
