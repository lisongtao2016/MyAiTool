import sys
import types
import unittest
from unittest import mock

import numpy as np

from gscy.audio import (
    LOOPBACK_HOSTAPI,
    AudioInput,
    DeviceInfo,
    EchoCanceller,
    EchoReference,
    _match_device,
    device_spec,
    list_loopback_devices,
    resample_audio,
    same_output_endpoint,
)


def _fake_pyaudio_module():
    """构造一个假的 pyaudiowpatch 模块，用于测试设备枚举与回环采集（不碰真实声卡）。"""

    class FakeStream:
        def __init__(self) -> None:
            self.started = False
            self.stopped = False
            self.closed = False

        def start_stream(self) -> None:
            self.started = True

        def stop_stream(self) -> None:
            self.stopped = True

        def close(self) -> None:
            self.closed = True

    class FakePyAudio:
        instances = []
        devices = {
            10: {"index": 10, "name": "ASUS MG278", "maxOutputChannels": 2, "defaultSampleRate": 48000.0},
            13: {
                "index": 13,
                "name": "Realtek Digital Output [Loopback]",
                "maxInputChannels": 2,
                "defaultSampleRate": 48000.0,
                "isLoopbackDevice": True,
            },
            14: {
                "index": 14,
                "name": "ASUS MG278 [Loopback]",
                "maxInputChannels": 2,
                "defaultSampleRate": 48000.0,
                "isLoopbackDevice": True,
            },
        }

        def __init__(self) -> None:
            self.streams = []
            self.terminated = False
            FakePyAudio.instances.append(self)

        def get_host_api_info_by_type(self, _kind):
            return {"defaultOutputDevice": 10}

        def get_device_info_by_index(self, index):
            return self.devices[index]

        def get_loopback_device_info_generator(self):
            yield self.devices[13]
            yield self.devices[14]

        def open(self, **kwargs):
            stream = FakeStream()
            stream.kwargs = kwargs
            self.streams.append(stream)
            return stream

        def terminate(self) -> None:
            self.terminated = True

    module = types.SimpleNamespace(
        PyAudio=FakePyAudio,
        paWASAPI=2,
        paFloat32=1,
        paContinue=0,
        FakePyAudio=FakePyAudio,
        FakeStream=FakeStream,
    )
    return module


class ResampleTest(unittest.TestCase):
    def test_same_rate_is_identity(self) -> None:
        x = np.linspace(-1, 1, 100, dtype=np.float32)
        self.assertTrue(np.array_equal(resample_audio(x, 16000, 16000), x))

    def test_downsample_48k_to_16k(self) -> None:
        t = np.arange(48000, dtype=np.float32) / 48000
        tone = np.sin(2 * np.pi * 440 * t).astype(np.float32)
        out = resample_audio(tone, 48000, 16000)
        self.assertEqual(out.size, 16000)
        self.assertEqual(out.dtype, np.float32)
        # 440Hz 正弦波降采样后幅度应保持接近 1
        self.assertGreater(float(np.abs(out).max()), 0.8)

    def test_empty_input(self) -> None:
        self.assertEqual(resample_audio(np.zeros(0, dtype=np.float32), 48000, 16000).size, 0)


class MatchDeviceTest(unittest.TestCase):
    DEVICES = [
        DeviceInfo(12, "线路输入 (Realtek USB Audio)", "Windows WDM-KS"),
        DeviceInfo(13, "麦克风 (Realtek USB Audio)", "Windows WDM-KS"),
        DeviceInfo(14, "立体声混音 (Realtek USB Audio)", "Windows WDM-KS"),
        DeviceInfo(20, "Microphone Array (USB)", "Windows WASAPI"),
        DeviceInfo(21, "Stereo Mix (USB)", "Windows WASAPI"),
    ]

    def test_empty_spec_prefers_microphone(self) -> None:
        self.assertEqual(_match_device("", self.DEVICES, None).index, 20)

    def test_empty_spec_uses_default_when_valid(self) -> None:
        self.assertEqual(_match_device("", self.DEVICES, 14).index, 14)

    def test_substring_prefers_wasapi(self) -> None:
        self.assertEqual(_match_device("立体声混音", self.DEVICES, None).index, 14)
        devices = list(self.DEVICES) + [DeviceInfo(22, "立体声混音 (USB)", "Windows WASAPI")]
        self.assertEqual(_match_device("立体声混音", devices, None).index, 22)

    def test_missing_device_raises(self) -> None:
        with self.assertRaises(RuntimeError):
            _match_device("不存在的设备", self.DEVICES, None)

    def test_name_at_hostapi(self) -> None:
        self.assertEqual(_match_device("麦克风 (Realtek USB Audio)@WDM-KS", self.DEVICES, None).index, 13)
        self.assertEqual(_match_device("Stereo Mix@WASAPI", self.DEVICES, None).index, 21)
        with self.assertRaises(RuntimeError):
            _match_device("麦克风@WASAPI", self.DEVICES, None)

    def test_index_spec(self) -> None:
        self.assertEqual(_match_device("#13", self.DEVICES, None).index, 13)
        with self.assertRaises(RuntimeError):
            _match_device("#99", self.DEVICES, None)

    def test_device_spec_roundtrip(self) -> None:
        dev = DeviceInfo(13, "麦克风 (Realtek USB Audio)", "Windows WDM-KS")
        spec = device_spec(dev)
        self.assertEqual(spec, "麦克风 (Realtek USB Audio)@Windows WDM-KS")
        self.assertEqual(_match_device(spec, self.DEVICES, None).index, 13)

    def test_loopback_spec_roundtrip(self) -> None:
        loop = DeviceInfo(-14, "ASUS MG278", LOOPBACK_HOSTAPI, loopback_index=14)
        devices = list(self.DEVICES) + [loop]
        self.assertEqual(loop.label, "ASUS MG278 [系统声音回环]")
        spec = device_spec(loop)
        self.assertEqual(spec, f"ASUS MG278@{LOOPBACK_HOSTAPI}")
        self.assertEqual(_match_device(spec, devices, None), loop)
        self.assertIs(_match_device("", devices, None).loopback_index, None)


class LoopbackDeviceTest(unittest.TestCase):
    def test_list_loopback_devices_default_first_and_negative_index(self) -> None:
        fake = _fake_pyaudio_module()
        with mock.patch.dict(sys.modules, {"pyaudiowpatch": fake}):
            devices = list_loopback_devices()
        self.assertEqual([d.name for d in devices], ["ASUS MG278", "Realtek Digital Output"])
        self.assertEqual([d.loopback_index for d in devices], [14, 13])
        self.assertTrue(all(d.index < 0 for d in devices))
        self.assertEqual(len({d.index for d in devices}), 2)
        self.assertEqual(devices[0].hostapi, LOOPBACK_HOSTAPI)
        self.assertTrue(fake.FakePyAudio.instances[-1].terminated)

    def test_list_loopback_devices_without_module(self) -> None:
        with mock.patch.dict(sys.modules, {"pyaudiowpatch": None}):
            self.assertEqual(list_loopback_devices(), [])

    def test_audio_input_records_loopback(self) -> None:
        fake = _fake_pyaudio_module()
        with mock.patch.dict(sys.modules, {"pyaudiowpatch": fake}):
            dev = DeviceInfo(-14, "ASUS MG278", LOOPBACK_HOSTAPI, loopback_index=14)
            audio_in = AudioInput(target_sr=16000, device=dev)
            audio_in.start()
            pa = fake.FakePyAudio.instances[-1]
            stream = pa.streams[-1]
            self.assertTrue(stream.started)
            self.assertEqual(stream.kwargs["input_device_index"], 14)
            self.assertEqual(stream.kwargs["channels"], 2)
            # 模拟回调：48k 立体声 1024 帧 -> 16k 单声道块进入队列
            tone = np.ones((1024, 2), dtype=np.float32) * 0.5
            callback = stream.kwargs["stream_callback"]
            self.assertEqual(callback(tone.tobytes(), 1024, None, 0), (None, fake.paContinue))
            block = audio_in.queue.get_nowait()
            self.assertEqual(block.size, 341)
            # 重采样首尾有平滑边缘，看均值即可
            self.assertAlmostEqual(float(block.mean()), 0.5, delta=0.01)
            audio_in.stop()
            self.assertTrue(stream.stopped and stream.closed and pa.terminated)


class EchoReferenceTest(unittest.TestCase):
    def test_append_and_slice_with_time_axis(self) -> None:
        ref = EchoReference(sample_rate=1000, max_seconds=2.0)
        ref.append(np.zeros(10, dtype=np.float32), now=0.0)  # 占位测试更早切片
        self.assertTrue(np.array_equal(ref.slice(-1.0, 10), np.zeros(10, dtype=np.float32)))
        a = np.ones(100, dtype=np.float32)
        ref.append(a, now=10.0)
        # 两次播报之间按真实时间自动补零
        b = np.full(50, 2.0, dtype=np.float32)
        ref.append(b, now=10.5)
        self.assertTrue(np.array_equal(ref.slice(10.0, 100), a))
        self.assertTrue(np.array_equal(ref.slice(10.1, 400), np.zeros(400, dtype=np.float32)))
        self.assertTrue(np.array_equal(ref.slice(10.5, 50), b))
        # 过渡段切片：前一半补零、后一半是播报开头
        got = ref.slice(9.9, 120)
        self.assertTrue(np.array_equal(got[:100], np.zeros(100, dtype=np.float32)))
        self.assertTrue(np.array_equal(got[100:], a[:20]))

    def test_slice_before_first_append_is_zeros(self) -> None:
        ref = EchoReference(sample_rate=1000)
        self.assertTrue(np.array_equal(ref.slice(5.0, 20), np.zeros(20, dtype=np.float32)))

    def test_ring_wraps_and_old_samples_dropped(self) -> None:
        ref = EchoReference(sample_rate=100, max_seconds=1.0)  # 只保留最近 100 个样本
        ref.append(np.arange(1, 81, dtype=np.float32), now=0.0)
        ref.append(np.arange(101, 181, dtype=np.float32), now=1.0)
        self.assertTrue(np.array_equal(ref.slice(0.0, 20), np.zeros(20, dtype=np.float32)))
        self.assertTrue(np.array_equal(ref.slice(0.8, 20), np.zeros(20, dtype=np.float32)))
        self.assertTrue(np.array_equal(ref.slice(1.0, 80), np.arange(101, 181, dtype=np.float32)))


class EchoCancellerTest(unittest.TestCase):
    SR = 16000
    BLOCK = 1024

    def _run(self, *, ref_sr: int = 16000, gate: bool = True, tts_seconds: float = 1.0):
        """模拟回环采集：视频声 + 本程序播报（延迟 0.05s、增益 0.6），看抵消后的输出。"""
        rng = np.random.default_rng(7)
        n_tts = int(self.SR * tts_seconds)
        tts = (rng.standard_normal(n_tts) * 0.2).astype(np.float32)
        gen_ref = EchoReference(sample_rate=16000)
        cancel_ref = gen_ref if ref_sr == 16000 else EchoReference(sample_rate=ref_sr)
        canceller = EchoCanceller(cancel_ref, self.SR, gate_when_uncertain=gate)
        lag = 0.05
        gain = 0.6
        d = self.BLOCK / self.SR
        outputs: list[np.ndarray] = []
        inputs: list[np.ndarray] = []
        videos: list[np.ndarray] = []
        times: list[float] = []
        now = 99.5  # 采集先跑，播报稍后才开始
        gen_ref.append(tts, now=100.0)
        if cancel_ref is not gen_ref:
            cancel_ref.append(tts, now=100.0)
        end = 100.0 + tts_seconds + 0.3
        while now < end:
            now += d
            echo = gen_ref.slice(now - d - lag, self.BLOCK) * gain
            video = (rng.standard_normal(self.BLOCK) * 0.05).astype(np.float32)
            capture = (echo + video).astype(np.float32)
            out = canceller.process(capture, now=now)
            inputs.append(capture)
            videos.append(video)
            outputs.append(out)
            times.append(now)
        return times, inputs, outputs, videos

    def test_blocks_before_playback_pass_through(self) -> None:
        _times, inputs, outputs, _videos = self._run()
        pre = [i for i in range(len(inputs)) if 99.5 + (i + 1) / (self.SR / self.BLOCK) <= 100.0]
        self.assertTrue(pre)
        for i in pre:
            self.assertTrue(np.array_equal(outputs[i], inputs[i]))

    def test_cancels_own_tts_and_keeps_video(self) -> None:
        times, _inputs, outputs, videos = self._run()
        # 播报开始 0.5s 后（已对齐）：输出应约等于视频声，TTS 被减掉
        idx = [i for i, t in enumerate(times) if t >= 100.5]
        self.assertTrue(idx)
        for i in idx:
            out, video = outputs[i], videos[i]
            if float(np.max(np.abs(out))) == 0.0:
                continue  # 预热阶段可能置零几块
            self.assertLess(float(np.sqrt(np.mean((out - video) ** 2))), 0.01)
            # 抵消后不应残留明显的 TTS 回声（原始回声 rms 约 0.12）
            self.assertLess(float(np.sqrt(np.mean(out**2))), 0.08)

    def test_rate_mismatch_gates_during_playback(self) -> None:
        times, inputs, outputs, _videos = self._run(ref_sr=48000)
        during = [i for i, t in enumerate(times) if 100.15 <= t <= 100.75]
        self.assertTrue(during)
        for i in during:
            # 播报期间采集块被置零（视频声也一起丢，但不回环）
            self.assertEqual(float(np.max(np.abs(outputs[i]))), 0.0)
        # 播报很久以前 / 结束很久以后，原样通过
        for i, t in enumerate(times):
            if t <= 99.0 or t >= 101.0:
                self.assertTrue(np.array_equal(outputs[i], inputs[i]))

    def test_rate_mismatch_without_gate_passes_through(self) -> None:
        _times, inputs, outputs, _videos = self._run(ref_sr=48000, gate=False)
        for inp, out in zip(inputs, outputs):
            self.assertTrue(np.array_equal(inp, out))

    def test_same_endpoint_matching(self) -> None:
        self.assertTrue(same_output_endpoint("ASUS MG278 (2- NVIDIA High Definition Audio)", "ASUS MG278 (2- NVIDIA High Definition Audio)"))
        # MME 名字截断到 31 字符
        self.assertTrue(same_output_endpoint("ASUS MG278 (2- NVIDIA High Defi", "ASUS MG278 (2- NVIDIA High Definition Audio)"))
        self.assertFalse(same_output_endpoint("ASUS MG278", "Realtek Digital Output"))
        self.assertFalse(same_output_endpoint("", "ASUS MG278"))


if __name__ == "__main__":
    unittest.main()
