"""验证 CapsWriter 服务端配置里 model_type 的读取与切换、端口/进程识别与引擎切换重启。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gscy.capswriter_server import (
    CapsWriterServerLauncher,
    ensure_server_model,
    ensure_server_utf8_stdio,
    parse_listening_pid,
    parse_tasklist_image,
    read_server_model,
)
from gscy.config import CapsWriterConfig

SAMPLE = """\
class ServerConfig:
    addr = '0.0.0.0'
    port = '6016'
    model_type = 'sensevoice'
    format_num = True
"""

CORE_INIT_SAMPLE = """\
# coding: utf-8

from .logger import get_logger, setup_logger

import colorama
colorama.init()
"""

NETSTAT_SAMPLE = """\
Active Connections

  Proto  Local Address          Foreign Address        State           PID
  TCP    0.0.0.0:6016           0.0.0.0:0              LISTENING       1234
  TCP    127.0.0.1:6017         0.0.0.0:0              LISTENING       999
  TCP    127.0.0.1:60160        0.0.0.0:0              LISTENING       888
  TCP    127.0.0.1:6016         127.0.0.1:52111        ESTABLISHED     777
"""


class ServerModelTest(unittest.TestCase):
    def test_read_and_switch_model_type(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server_dir = Path(tmp)
            cfg_file = server_dir / "config_server.py"
            cfg_file.write_text(SAMPLE, encoding="utf-8")
            self.assertEqual(read_server_model(server_dir), "sensevoice")

            self.assertTrue(ensure_server_model(server_dir, "qwen_asr"))
            self.assertEqual(read_server_model(server_dir), "qwen_asr")
            # 已经是指定引擎时不重复写文件
            self.assertFalse(ensure_server_model(server_dir, "qwen_asr"))
            # 其余内容保持不变
            text = cfg_file.read_text(encoding="utf-8")
            self.assertIn("port = '6016'", text)
            self.assertIn("format_num = True", text)

            self.assertTrue(ensure_server_model(server_dir, "fun_asr_nano"))
            self.assertEqual(read_server_model(server_dir), "fun_asr_nano")

    def test_missing_file_or_field(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server_dir = Path(tmp)
            self.assertIsNone(read_server_model(server_dir))
            self.assertFalse(ensure_server_model(server_dir, "sensevoice"))

            (server_dir / "config_server.py").write_text("port = '6016'\n", encoding="utf-8")
            self.assertIsNone(read_server_model(server_dir))
            self.assertFalse(ensure_server_model(server_dir, "sensevoice"))


class Utf8StdioPatchTest(unittest.TestCase):
    """标准输出被重定向时，非中文代码页（如日文 cp932）下服务端打印中文会立即退出，需打 UTF-8 补丁。"""

    def _make_server_dir(self, tmp: str, content: str | None) -> Path:
        core_dir = Path(tmp) / "core"
        core_dir.mkdir()
        if content is not None:
            (core_dir / "__init__.py").write_text(content, encoding="utf-8")
        return Path(tmp)

    def test_patch_inserted_before_colorama_init(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server_dir = self._make_server_dir(tmp, CORE_INIT_SAMPLE)
            self.assertTrue(ensure_server_utf8_stdio(server_dir))

            text = (server_dir / "core" / "__init__.py").read_text(encoding="utf-8")
            self.assertIn("_ensure_utf8_stdio()", text)
            self.assertIn('reconfigure(encoding="utf-8", errors="replace")', text)
            # 必须在 import colorama / colorama.init() 之前（colorama.init() 会接管 sys.stdout，之后没有 reconfigure）
            self.assertLess(text.index("def _ensure_utf8_stdio"), text.index("import colorama"))
            self.assertTrue(text.rstrip().endswith("import colorama\ncolorama.init()"))
            # 原内容保持不变
            self.assertTrue(text.startswith("# coding: utf-8"))
            self.assertIn("from .logger import get_logger, setup_logger", text)
            # 幂等：重复调用不再写文件
            self.assertFalse(ensure_server_utf8_stdio(server_dir))

    def test_missing_file_or_unknown_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server_dir = self._make_server_dir(tmp, None)
            self.assertFalse(ensure_server_utf8_stdio(server_dir))
            self.assertFalse((server_dir / "core" / "__init__.py").exists())

        with tempfile.TemporaryDirectory() as tmp:
            # 上游若改了写法（没有 import colorama / colorama.init()），补丁追加到文件末尾
            server_dir = self._make_server_dir(tmp, "# coding: utf-8\n\nprint('hello')\n")
            self.assertTrue(ensure_server_utf8_stdio(server_dir))
            text = (server_dir / "core" / "__init__.py").read_text(encoding="utf-8")
            self.assertIn("print('hello')", text)
            self.assertIn("_ensure_utf8_stdio()", text)
            self.assertFalse(ensure_server_utf8_stdio(server_dir))


class ProcessDetectTest(unittest.TestCase):
    def test_parse_listening_pid(self) -> None:
        self.assertEqual(parse_listening_pid(NETSTAT_SAMPLE, 6016), 1234)
        self.assertEqual(parse_listening_pid(NETSTAT_SAMPLE, 6017), 999)
        # 端口号必须完整匹配（60160 不能被当成 6016）
        self.assertIsNone(parse_listening_pid(NETSTAT_SAMPLE, 16))
        self.assertIsNone(parse_listening_pid(NETSTAT_SAMPLE, 9999))

    def test_parse_tasklist_image(self) -> None:
        line = '"start_server.exe","1234","Console","1","12,345 K"\r\n'
        self.assertEqual(parse_tasklist_image(line), "start_server.exe")
        self.assertEqual(
            parse_tasklist_image('"python.exe","4321","Console","1","100 K"'), "python.exe"
        )
        self.assertIsNone(parse_tasklist_image(""))
        self.assertIsNone(parse_tasklist_image("INFO: No tasks are running.\r\n"))


class EnsureRunningTest(unittest.TestCase):
    """引擎不一致（切换性能档位）时：先关旧服务端，再按新引擎启动。"""

    def _launcher(self, tmp: str, model_type: str) -> CapsWriterServerLauncher:
        (Path(tmp) / "config_server.py").write_text(SAMPLE, encoding="utf-8")
        cfg = CapsWriterConfig(
            url="ws://127.0.0.1:6016",
            autostart=True,
            server_dir=tmp,
            start_timeout=1.0,
            model_type=model_type,
        )
        return CapsWriterServerLauncher(cfg, Path(tmp) / "logs")

    def test_restart_when_engine_differs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 服务端文件里是 sensevoice，配置要求 qwen_asr（或反过来）才算引擎不一致
            launcher = self._launcher(tmp, "qwen_asr")
            with mock.patch.object(CapsWriterServerLauncher, "is_running", return_value=True), \
                 mock.patch("gscy.capswriter_server.stop_capswriter_server", return_value=True) as stop, \
                 mock.patch("gscy.capswriter_server.find_server_entry", return_value=None):
                with self.assertRaises(RuntimeError):
                    launcher.ensure_running()
            stop.assert_called_once_with(6016)

    def test_keep_running_when_stop_not_possible(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            launcher = self._launcher(tmp, "qwen_asr")
            with mock.patch.object(CapsWriterServerLauncher, "is_running", return_value=True), \
                 mock.patch("gscy.capswriter_server.stop_capswriter_server", return_value=False) as stop:
                launcher.ensure_running()  # 关不掉旧服务端时只警告，不抛异常
            stop.assert_called_once_with(6016)

    def test_no_restart_when_engine_matches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            launcher = self._launcher(tmp, "sensevoice")
            with mock.patch.object(CapsWriterServerLauncher, "is_running", return_value=True), \
                 mock.patch("gscy.capswriter_server.stop_capswriter_server") as stop:
                launcher.ensure_running()
            stop.assert_not_called()


if __name__ == "__main__":
    unittest.main()
