import unittest

import numpy as np

from gscy.audio import DeviceInfo, _match_device, device_spec, resample_audio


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


if __name__ == "__main__":
    unittest.main()
