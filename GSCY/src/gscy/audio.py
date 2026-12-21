"""音频采集 / 播放 / 重采样（基于 sounddevice + PortAudio）。"""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass

import numpy as np
import sounddevice as sd

logger = logging.getLogger(__name__)


# 系统声音回环（WASAPI loopback）伪设备的宿主 API 名；写在配置里的 spec 形如
# ``ASUS MG278 (2- NVIDIA High Definition Audio)@Windows WASAPI 回环``。
LOOPBACK_HOSTAPI = "Windows WASAPI 回环"


@dataclass(frozen=True)
class DeviceInfo:
    index: int
    name: str
    hostapi: str
    # 系统声音回环设备在 pyaudiowpatch 里的设备编号；None 表示普通录音设备
    loopback_index: int | None = None

    @property
    def label(self) -> str:
        if self.loopback_index is not None:
            return f"{self.name} [系统声音回环]"
        return f"{self.index}: {self.name} [{self.hostapi}]"


def list_loopback_devices() -> list[DeviceInfo]:
    """列出所有可用的系统声音回环设备（WASAPI loopback，直接录电脑正在播放的声音）。

    需要可选依赖 pyaudiowpatch；未安装或枚举失败时返回空列表。
    设备名与对应的播放设备同名（如 ``ASUS MG278 ...``），默认播放设备的回环排在最前。
    """
    try:
        import pyaudiowpatch as pyaudio
    except Exception:  # 未安装可选依赖时不影响普通录音
        logger.debug("未安装 pyaudiowpatch，跳过系统声音回环设备")
        return []
    try:
        pa = pyaudio.PyAudio()
    except Exception as exc:  # pragma: no cover - 驱动异常
        logger.debug("枚举系统声音回环设备失败: %s", exc)
        return []
    result: list[DeviceInfo] = []
    try:
        default_name = ""
        try:
            wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            out_index = wasapi.get("defaultOutputDevice", -1)
            if out_index >= 0:
                default_name = str(pa.get_device_info_by_index(out_index)["name"])
        except Exception:  # pragma: no cover - 宿主 API 不可用时只按枚举顺序
            default_name = ""
        for info in pa.get_loopback_device_info_generator():
            index = int(info["index"])
            name = str(info["name"])
            suffix = " [Loopback]"
            if name.endswith(suffix):
                name = name[: -len(suffix)]
            # 合成负编号，避免与 sounddevice 输入设备编号冲突（pipeline 用 index 做去重键）
            result.append(DeviceInfo(-1 - index, name, LOOPBACK_HOSTAPI, loopback_index=index))
        if default_name:
            result.sort(key=lambda d: 0 if d.name == default_name else 1)
    finally:
        try:
            pa.terminate()
        except Exception:  # pragma: no cover
            pass
    return result


def list_input_devices() -> list[DeviceInfo]:
    """列出所有可录音的输入设备（含系统声音回环伪设备）。"""
    hostapis = sd.query_hostapis()
    result: list[DeviceInfo] = []
    for idx, dev in enumerate(sd.query_devices()):
        if dev["max_input_channels"] <= 0:
            continue
        api = hostapis[dev["hostapi"]]["name"]
        result.append(DeviceInfo(idx, dev["name"], api))
    result.extend(list_loopback_devices())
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
    """根据设备描述挑选设备；空串时尽量选默认麦克风。

    spec 支持三种写法：
      - ``""``           系统默认设备
      - ``"麦克风"``     名称子串（命中多个时优先 WASAPI）
      - ``"麦克风@MME"`` 名称子串 + 宿主 API 子串（界面下拉框保存的就是这种）
      - ``"#13"``        设备编号（PortAudio 索引，重启后可能变化）
    """
    if not spec:
        if not devices:
            raise RuntimeError("系统没有任何可用音频设备")
        for dev in devices:
            if dev.index == default_index:
                return dev
        # 没有系统默认设备：优先“麦克风”类输入，避开线路输入/立体声混音/系统声音回环
        regular = [d for d in devices if d.loopback_index is None] or devices
        candidates = _prefer_api(regular)
        for dev in candidates:
            low = dev.name.casefold()
            if any(h in low for h in _MIC_HINTS) and not any(h in low for h in _NOT_MIC_HINTS):
                return dev
        return candidates[0]

    spec = spec.strip()
    if spec.startswith("#") and spec[1:].isdigit():
        index = int(spec[1:])
        for dev in devices:
            if dev.index == index:
                return dev
        raise RuntimeError(f"找不到编号为 {index} 的音频设备（设备列表可能已变化）")

    name, _, api = spec.partition("@")
    needle = name.strip().casefold()
    api_needle = api.strip().casefold()
    matches = [
        d
        for d in devices
        if needle in d.name.casefold() and (not api_needle or api_needle in d.hostapi.casefold())
    ]
    if not matches:
        raise RuntimeError(f"找不到名称包含 “{spec}” 的音频设备")
    return _prefer_api(matches)[0]


def device_spec(dev: DeviceInfo) -> str:
    """把设备转成可写入配置的 spec（名称@宿主API），供界面下拉框保存。"""
    return f"{dev.name}@{dev.hostapi}"


def pick_input_device(spec: str) -> DeviceInfo:
    default_in = sd.default.device[0]
    return _match_device(spec, list_input_devices(), default_in if default_in >= 0 else None)


def _preferred_default_output() -> int | None:
    """默认输出设备优先用 WASAPI 宿主 API 的默认输出。

    这样与系统声音回环是同一端点、同一采样率，回环采集能精确抵消本程序播报声；
    取不到时退回 PortAudio 默认输出（通常是 MME）。
    """
    try:
        for api in sd.query_hostapis():
            if "WASAPI" in api["name"]:
                idx = int(api.get("default_output_device", -1))
                if idx >= 0:
                    return idx
    except Exception:  # pragma: no cover - 查询失败按原逻辑
        pass
    default_out = sd.default.device[1]
    return int(default_out) if default_out is not None and default_out >= 0 else None


def pick_output_device(spec: str) -> DeviceInfo:
    return _match_device(spec, list_output_devices(), _preferred_default_output())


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


def same_output_endpoint(a: str, b: str) -> bool:
    """两个设备名是否指向同一个播放端点（忽略大小写与 MME 的 31 字符截断）。"""
    x, y = a.strip().casefold(), b.strip().casefold()
    if not x or not y:
        return False
    return x == y or x.startswith(y) or y.startswith(x)


class EchoReference:
    """本程序播报出去的音频（单声道 float32）的真实时间轴，供回环采集做回声抵消。

    播放器每次写出音频时调用 ``append``；两次播报之间按真实时间自动补零，
    因此可以按 monotonic 时间取出任意时刻的参考片段。
    """

    def __init__(self, sample_rate: int, max_seconds: float = 8.0):
        self.sample_rate = int(sample_rate)
        self._size = max(1, int(self.sample_rate * max_seconds))
        self._buf = np.zeros(self._size, dtype=np.float32)
        self._total = 0  # 时间轴末尾（绝对样本下标）
        self._origin: float | None = None  # 时间轴 0 点对应的 monotonic 秒
        self._lock = threading.Lock()

    def append(self, samples: np.ndarray, now: float | None = None) -> None:
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return
        now = time.monotonic() if now is None else now
        with self._lock:
            if self._origin is None:
                self._origin = now
            start = int(round((now - self._origin) * self.sample_rate))
            if start > self._total:
                self._fill_zeros(start - self._total)
                self._total = start
            self._write(x)
            self._total += x.size

    def slice(self, t_start: float, count: int) -> np.ndarray:
        """取时间区间 [t_start, t_start + count/sample_rate) 的参考信号，缺失部分补零。"""
        out = np.zeros(max(0, int(count)), dtype=np.float32)
        if out.size == 0:
            return out
        with self._lock:
            if self._origin is None:
                return out
            start = int(round((t_start - self._origin) * self.sample_rate))
            end = start + out.size
            lo = max(start, self._total - self._size, 0)
            hi = min(end, self._total)
            if hi > lo:
                out[lo - start : hi - start] = self._read(lo, hi - lo)
        return out

    def _fill_zeros(self, count: int) -> None:
        off = 0
        while off < count:
            pos = (self._total + off) % self._size
            take = min(count - off, self._size - pos)
            self._buf[pos : pos + take] = 0.0
            off += take

    def _write(self, x: np.ndarray) -> None:
        off = 0
        while off < x.size:
            pos = (self._total + off) % self._size
            take = min(x.size - off, self._size - pos)
            self._buf[pos : pos + take] = x[off : off + take]
            off += take

    def _read(self, start_abs: int, count: int) -> np.ndarray:
        pos = start_abs % self._size
        if pos + count <= self._size:
            return self._buf[pos : pos + count].copy()
        first = self._buf[pos:].copy()
        return np.concatenate((first, self._buf[: count - first.size]))


class EchoCanceller:
    """从回环采集里减掉本程序自己播报的声音，避免 TTS 又被识别/翻译（自激循环）。

    - 参考与采集采样率相同（默认播放器走 WASAPI，与回环同一端点、同一采样率）时：
      用互相关估计延迟与增益，逐块相减，**视频声音保留**。
    - 采样率不一致（例如播放器走 MME 被系统重采样）或暂时对不齐时：若
      ``gate_when_uncertain`` 为真，播报期间直接把采集块置零，保证不会把 TTS
      当成输入（代价是短暂丢失这段视频音）。
    """

    def __init__(
        self,
        reference: EchoReference,
        sample_rate: int,
        max_lag: float = 0.4,
        window_seconds: float = 0.4,
        min_corr: float = 0.5,
        gate_when_uncertain: bool = True,
        estimate_interval: float = 0.15,
    ):
        self._ref = reference
        self._sr = int(sample_rate)
        self._max_lag = max(1, int(max_lag * self._sr))
        self._win = max(1, int(window_seconds * self._sr))
        self._min_corr = float(min_corr)
        self._gate = bool(gate_when_uncertain)
        self._estimate_interval = float(estimate_interval)
        self._can_cancel = reference.sample_rate == self._sr
        self._hist = np.zeros(0, dtype=np.float32)  # 最近采集（截至当前块）
        self._cap_pos = 0  # 已处理的采集样本数（连续时间轴）
        self._mapped = False  # 是否已有“采集游标 -> 参考时间”映射
        self._anchor = 0
        self._ref_time0 = 0.0
        self._gain = 1.0
        self._confident = False
        self._last_estimate = float("-inf")

    def process(self, block: np.ndarray, now: float | None = None) -> np.ndarray:
        x = np.asarray(block, dtype=np.float32).reshape(-1)
        n = x.size
        if n == 0:
            return x
        now = time.monotonic() if now is None else now
        t_start = now - n / self._sr
        # 当前块可能听到的声音：参考在 [t_start - max_lag, now] 是否有能量
        probe_start = t_start - self._max_lag / self._sr - 0.05
        probe_count = int((self._max_lag + n + 0.1 * self._sr) * self._ref.sample_rate / self._sr)
        probe = self._ref.slice(probe_start, probe_count)
        active = bool(probe.size and float(np.max(np.abs(probe))) > 1e-4)
        block_start = self._cap_pos
        block_end = block_start + n
        self._hist = self._push_hist(x)
        if not active:
            self._confident = False
            self._cap_pos = block_end
            return x
        if not self._can_cancel:
            self._cap_pos = block_end
            return np.zeros_like(x) if self._gate else x
        if not self._confident or now - self._last_estimate >= self._estimate_interval:
            self._estimate(now, block_end)
        out = x
        if self._confident:
            ref_start = self._ref_time0 + (block_start - self._anchor) / self._sr
            ref = self._ref.slice(ref_start, n)
            if float(np.max(np.abs(ref))) > 1e-5:
                out = x - self._gain * ref
        elif self._gate:
            out = np.zeros_like(x)
        self._cap_pos = block_end
        return out

    def _push_hist(self, x: np.ndarray) -> np.ndarray:
        keep = self._win + x.size
        hist = np.concatenate((self._hist, x)) if self._hist.size else x.copy()
        return hist[-keep:] if hist.size > keep else hist

    def _estimate(self, now: float, hist_end: int) -> None:
        """互相关估计“采集相对参考的延迟”和增益；已对齐时只在预测位置附近微调。"""
        self._last_estimate = now
        cw = self._hist[-self._win :]
        min_len = max(512, self._sr // 10)
        if cw.size < min_len or float(np.sqrt(np.mean(cw**2))) < 1e-4:
            self._confident = False
            return
        win_start = hist_end - cw.size
        if self._mapped:
            radius = max(1, int(0.05 * self._sr))
            search_start_t = self._ref_time0 + (win_start - self._anchor) / self._sr
            search_start_t -= radius / self._sr
            seg = self._ref.slice(search_start_t, cw.size + 2 * radius)
        else:
            radius = self._max_lag
            search_start_t = (now - cw.size / self._sr) - self._max_lag / self._sr
            seg = self._ref.slice(search_start_t, cw.size + radius)
        if seg.size < cw.size + radius:
            self._confident = False
            return
        if float(np.sqrt(np.mean(seg**2))) < 1e-5:
            self._confident = False
            return
        m = cw.size
        nfft = 1 << int(np.ceil(np.log2(seg.size + m)))
        cw64 = cw.astype(np.float64)
        seg64 = seg.astype(np.float64)
        spec = np.fft.rfft(seg64, nfft) * np.conj(np.fft.rfft(cw64, nfft))
        corr_vals = np.fft.irfft(spec, nfft)[: seg.size - m + 1]
        energy = np.cumsum(np.concatenate(([0.0], seg64**2)))
        win_energy = np.maximum(energy[m:] - energy[:-m], 0.0)
        denom = np.linalg.norm(cw64) * np.sqrt(win_energy) + 1e-9
        corr = corr_vals / denom
        k = int(np.argmax(corr))
        if float(corr[k]) < self._min_corr:
            self._confident = False
            return
        ref_k = seg64[k : k + m]
        e = float(np.dot(ref_k, ref_k)) + 1e-12
        gain = float(np.dot(cw64, ref_k) / e)
        if gain <= 0.0:
            self._confident = False
            return
        self._gain = min(gain, 4.0)
        self._ref_time0 = search_start_t + k / self._sr
        self._anchor = win_start
        self._mapped = True
        self._confident = True


class AudioInput:
    """采集指定输入设备，回调中重采样为 16k 单声道 float32 并放入队列。

    普通设备走 sounddevice；系统声音回环伪设备（``DeviceInfo.loopback_index`` 非空）
    走 pyaudiowpatch 的 WASAPI loopback，直接录电脑正在播放的声音；给了
    ``echo_reference`` 时还会把本程序自己播报的声音抵消掉（防自激循环）。
    """

    def __init__(
        self,
        device_spec: str = "",
        target_sr: int = 16000,
        max_queue: int = 400,
        device: DeviceInfo | None = None,
        echo_reference: EchoReference | None = None,
        gate_on_echo: bool = True,
    ):
        self.device_spec = device_spec
        self.target_sr = target_sr
        self.queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=max_queue)
        self.device: DeviceInfo | None = device
        self.device_sr = target_sr
        # 回环采集时用来减掉本程序自己播报的声音（见 EchoCanceller）
        self.echo_reference = echo_reference
        self.gate_on_echo = bool(gate_on_echo)
        self._echo: EchoCanceller | None = None
        self._stream: sd.InputStream | None = None
        self._pa_stream = None
        self._pa = None
        self._lock = threading.Lock()
        self._callback_errors = 0

    def start(self) -> None:
        device = self.device or pick_input_device(self.device_spec)
        self.device = device
        if device.loopback_index is not None:
            self._start_loopback(device)
            return
        dev_info = sd.query_devices(device.index)
        device_sr = int(dev_info["default_samplerate"])
        channels = 1 if dev_info["max_input_channels"] < 2 else 2
        self.device_sr = device_sr
        self._stream = self._open_stream(device, channels, device_sr)
        self._stream.start()
        logger.info("录音设备已开启: %s (%d Hz, %d ch)", device.label, device_sr, channels)

    def _start_loopback(self, device: DeviceInfo) -> None:
        """用 WASAPI loopback 采集系统正在播放的声音（网页视频 / 播放器 / 会议等）。"""
        try:
            import pyaudiowpatch as pyaudio
        except Exception as exc:
            raise RuntimeError(
                "系统声音回环采集需要 pyaudiowpatch（执行 uv pip install pyaudiowpatch）"
            ) from exc
        assert device.loopback_index is not None
        pa = pyaudio.PyAudio()
        try:
            info = pa.get_device_info_by_index(device.loopback_index)
            channels = 2 if int(info.get("maxInputChannels", 1)) >= 2 else 1
            device_sr = int(round(float(info.get("defaultSampleRate", self.target_sr))))
            self.device_sr = device_sr
            canceller: EchoCanceller | None = None
            if self.echo_reference is not None:
                canceller = EchoCanceller(
                    self.echo_reference, device_sr, gate_when_uncertain=self.gate_on_echo
                )
                self._echo = canceller

            def callback(in_data, frame_count, time_info, status):
                if status:
                    self._callback_errors += 1
                    if self._callback_errors <= 3:
                        logger.warning("音频输入状态: %s", status)
                mono = np.frombuffer(in_data, dtype=np.float32).astype(np.float32)
                if channels > 1:
                    mono = mono.reshape(-1, channels).mean(axis=1)
                if canceller is not None:
                    # 减掉本程序自己播报的声音，避免 TTS 被回环录到后再次识别/翻译（自激循环）
                    mono = canceller.process(mono, time.monotonic())
                self._push_block(resample_audio(mono, device_sr, self.target_sr))
                return (None, pyaudio.paContinue)

            stream = pa.open(
                format=pyaudio.paFloat32,
                channels=channels,
                rate=device_sr,
                input=True,
                input_device_index=device.loopback_index,
                frames_per_buffer=1024,
                stream_callback=callback,
            )
            stream.start_stream()
        except Exception:
            try:
                pa.terminate()
            except Exception:  # pragma: no cover
                pass
            raise
        self._pa = pa
        self._pa_stream = stream
        logger.info("系统声音回环已开启: %s (%d Hz, %d ch)", device.label, device_sr, channels)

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
        self._push_block(resample_audio(mono, self.device_sr, self.target_sr))

    def _push_block(self, block: np.ndarray) -> None:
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
            pa_stream, self._pa_stream = self._pa_stream, None
            pa, self._pa = self._pa, None
            self._echo = None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception as exc:  # pragma: no cover - 关闭失败不影响退出
                logger.warning("关闭输入流失败: %s", exc)
        if pa_stream is not None:
            try:
                pa_stream.stop_stream()
                pa_stream.close()
            except Exception as exc:  # pragma: no cover - 关闭失败不影响退出
                logger.warning("关闭系统声音回环流失败: %s", exc)
        if pa is not None:
            try:
                pa.terminate()
            except Exception:  # pragma: no cover
                pass


class AudioPlayer:
    """串行播报队列：TTS 合成的音频依次播放，避免两个方向互相打断。"""

    def __init__(self, device_spec: str = ""):
        self.device_spec = device_spec
        self._queue: queue.Queue[tuple[np.ndarray, int] | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._device: DeviceInfo | None = None
        self._device_index: int | None = None
        self._device_sr = 48000
        self._channels = 1
        self._enabled = True
        self._busy = False
        self._echo_ref: EchoReference | None = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def device(self) -> DeviceInfo | None:
        """实际使用的输出设备（start 后可用）。"""
        return self._device

    @property
    def echo_reference(self) -> EchoReference | None:
        """播报音频的参考时间轴，供回环采集做回声抵消（start 后可用）。"""
        return self._echo_ref

    @property
    def busy(self) -> bool:
        """是否还有正在播放或排队待播的音频。"""
        return self._busy or not self._queue.empty()

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = bool(value)

    def start(self) -> None:
        device = pick_output_device(self.device_spec)
        info = sd.query_devices(device.index)
        self._device = device
        self._device_index = device.index
        self._device_sr = int(info["default_samplerate"])
        self._channels = 1 if info["max_output_channels"] < 2 else 2
        self._echo_ref = EchoReference(self._device_sr)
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
                self._busy = True
                try:
                    samples, sr = item
                    if stream is None:
                        stream = sd.OutputStream(
                            device=self._device_index,
                            samplerate=self._device_sr,
                            channels=self._channels,
                            dtype="float32",
                        )
                        stream.start()
                    mono = resample_audio(samples, sr, self._device_sr)
                    # 先登记“我们播了什么”（真实时间轴），回环采集据此抵消自身播报声
                    if self._echo_ref is not None:
                        self._echo_ref.append(mono)
                    data = mono
                    if self._channels > 1:
                        data = np.repeat(data[:, None], self._channels, axis=1)
                    stream.write(np.ascontiguousarray(data, dtype=np.float32))
                finally:
                    self._busy = False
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
