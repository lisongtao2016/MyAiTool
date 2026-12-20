import tempfile
import unittest
from pathlib import Path

from gscy.config import AppConfig, load_config


class ConfigTest(unittest.TestCase):
    def test_defaults_when_file_missing(self) -> None:
        cfg = load_config(Path(tempfile.gettempdir()) / "gscy-not-exists.toml")
        self.assertIsInstance(cfg, AppConfig)
        self.assertEqual(cfg.mt.engine, "ollama")
        self.assertEqual(cfg.tts.ja_voice, 0)
        self.assertIn("supertonic", cfg.tts.ja_model_dir)
        self.assertIn("kokoro", cfg.tts.zh_model_dir)

    def test_repo_config_toml_loads(self) -> None:
        # 仓库自带的 config.toml 必须与 config.py 字段完全一致
        cfg = load_config()
        self.assertEqual(cfg.tts.engine, "kokoro")
        self.assertEqual(cfg.sensevoice.language, "ja")

    def test_toml_overrides_and_unknown_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                '[audio]\nzh_input = "麦克风"\n\n[mt.ollama]\nmodel = "qwen3:32b"\n',
                encoding="utf-8",
            )
            cfg = load_config(path)
            self.assertEqual(cfg.audio.zh_input, "麦克风")
            self.assertEqual(cfg.mt.ollama.model, "qwen3:32b")
            # 未覆盖的字段保留默认
            self.assertEqual(cfg.audio.ja_input, "")
            self.assertEqual(cfg.mt.ollama.host, "http://127.0.0.1:11434")

            path.write_text("[audio]\nnot_a_field = 1\n", encoding="utf-8")
            with self.assertRaises(KeyError):
                load_config(path)

            path.write_text("[unknown]\nx = 1\n", encoding="utf-8")
            with self.assertRaises(KeyError):
                load_config(path)

    def test_resolve_relative_path(self) -> None:
        cfg = AppConfig()
        resolved = cfg.resolve("models/vad/silero_vad.onnx")
        self.assertTrue(resolved.is_absolute())
        self.assertTrue(str(resolved).replace("\\", "/").endswith("models/vad/silero_vad.onnx"))
        absolute = Path("C:/abs/x.bin")
        self.assertEqual(cfg.resolve(str(absolute)), absolute)


if __name__ == "__main__":
    unittest.main()
