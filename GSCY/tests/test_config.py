import tempfile
import unittest
from pathlib import Path

from gscy.config import (
    CAPSWRITER_MODEL_TYPES,
    PROFILE_LEVELS,
    PROFILES,
    AppConfig,
    apply_profile,
    load_config,
    save_audio_settings,
    save_config_settings,
    save_general_settings,
)


class ConfigTest(unittest.TestCase):
    def test_defaults_when_file_missing(self) -> None:
        cfg = load_config(Path(tempfile.gettempdir()) / "gscy-not-exists.toml")
        self.assertIsInstance(cfg, AppConfig)
        self.assertEqual(cfg.mt.engine, "ollama")
        self.assertEqual(cfg.tts.zh_gender, "female")
        self.assertEqual(cfg.tts.ja_gender, "female")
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
                '[audio]\nzh_input = "麦克风"\n\n[mt.ollama]\nnum_predict = 512\n',
                encoding="utf-8",
            )
            cfg = load_config(path)
            self.assertEqual(cfg.audio.zh_input, "麦克风")
            self.assertEqual(cfg.mt.ollama.num_predict, 512)
            # 未覆盖的字段保留默认
            self.assertEqual(cfg.audio.ja_input, "")
            self.assertEqual(cfg.mt.ollama.host, "http://127.0.0.1:11434")

            path.write_text("[audio]\nnot_a_field = 1\n", encoding="utf-8")
            with self.assertRaises(KeyError):
                load_config(path)

            path.write_text("[unknown]\nx = 1\n", encoding="utf-8")
            with self.assertRaises(KeyError):
                load_config(path)

    def test_save_audio_settings_preserves_other_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                "# 注释保留\n"
                "[audio]\n"
                'zh_input = ""\n'
                'ja_input = ""\n'
                'output = ""\n'
                "\n"
                "[tts]\n"
                "engine = \"kokoro\"\n",
                encoding="utf-8",
            )
            save_audio_settings(
                path,
                {
                    "zh_input": "麦克风 (Realtek USB Audio)@Windows WDM-KS",
                    "ja_input": '带"引号"的设备',
                    "output": "",
                },
            )
            text = path.read_text(encoding="utf-8")
            self.assertIn("# 注释保留", text)
            self.assertIn('[tts]\nengine = "kokoro"', text)
            cfg = load_config(path)
            self.assertEqual(cfg.audio.zh_input, "麦克风 (Realtek USB Audio)@Windows WDM-KS")
            self.assertEqual(cfg.audio.ja_input, '带"引号"的设备')
            self.assertEqual(cfg.audio.output, "")

    def test_save_audio_settings_creates_section(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text("[general]\nsample_rate = 16000\n", encoding="utf-8")
            save_audio_settings(path, {"zh_input": "麦克风@MME", "ja_input": "", "output": "扬声器@MME"})
            cfg = load_config(path)
            self.assertEqual(cfg.audio.zh_input, "麦克风@MME")
            self.assertEqual(cfg.audio.output, "扬声器@MME")
            self.assertEqual(cfg.sample_rate, 16000)

            new_path = Path(tmp) / "new.toml"
            save_audio_settings(new_path, {"zh_input": "#3"})
            self.assertEqual(load_config(new_path).audio.zh_input, "#3")

    def test_tts_play_flags_default_and_bool_save(self) -> None:
        cfg = AppConfig()
        self.assertTrue(cfg.tts.play_zh)
        self.assertTrue(cfg.tts.play_ja)
        repo = load_config()
        self.assertTrue(repo.tts.play_zh)
        self.assertTrue(repo.tts.play_ja)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                '[tts]\nengine = "kokoro"\nplay_zh = true\nplay_ja = true\n',
                encoding="utf-8",
            )
            save_config_settings(path, "tts", {"play_zh": False, "zh_gender": "male"})
            text = path.read_text(encoding="utf-8")
            self.assertIn("play_zh = false", text)
            self.assertNotIn('play_zh = "false"', text)
            cfg = load_config(path)
            self.assertFalse(cfg.tts.play_zh)
            self.assertTrue(cfg.tts.play_ja)
            self.assertEqual(cfg.tts.zh_gender, "male")

    def test_direction_mode(self) -> None:
        self.assertEqual(AppConfig().direction, "zh2ja")
        self.assertEqual(load_config().direction, "zh2ja")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text('[general]\ndirection = "ja2zh"\n', encoding="utf-8")
            self.assertEqual(load_config(path).direction, "ja2zh")
            path.write_text('[general]\ndirection = "sideways"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(path)

    def test_save_general_settings_writes_direction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                "# 注释保留\n[general]\nsample_rate = 16000\ndirection = \"zh2ja\"\n\n[tts]\nengine = \"none\"\n",
                encoding="utf-8",
            )
            save_general_settings(path, {"direction": "ja2zh"})
            text = path.read_text(encoding="utf-8")
            self.assertIn("# 注释保留", text)
            self.assertIn('[tts]\nengine = "none"', text)
            self.assertEqual(load_config(path).direction, "ja2zh")

            missing = Path(tmp) / "new.toml"
            save_general_settings(missing, {"direction": "both"})
            self.assertEqual(load_config(missing).direction, "both")

    def test_capswriter_model_type_and_interim(self) -> None:
        self.assertEqual(AppConfig().capswriter.model_type, "sensevoice")
        self.assertTrue(AppConfig().sensevoice.interim)
        # 仓库自带配置可选任一合法引擎（当前是高配 qwen_asr）
        self.assertIn(load_config().capswriter.model_type, CAPSWRITER_MODEL_TYPES)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text('[sensevoice]\ninterim_interval = 0.5\n', encoding="utf-8")
            cfg = load_config(path)
            self.assertEqual(cfg.sensevoice.interim_interval, 0.5)
            # 默认高配：逐字草稿开
            self.assertTrue(cfg.sensevoice.interim)

            path.write_text('[capswriter]\nmodel_type = "whisper"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(path)

    def test_profile_presets(self) -> None:
        self.assertEqual(PROFILE_LEVELS, ("high", "mid", "low"))
        for level, preset in PROFILES.items():
            self.assertEqual(preset.level, level)
            self.assertIn(preset.capswriter_model_type, CAPSWRITER_MODEL_TYPES)
            self.assertIn(preset.label, ("高配", "中配", "低配"))

        # 缺省配置走 high 档
        missing = load_config(Path(tempfile.gettempdir()) / "gscy-no-such.toml")
        self.assertEqual(missing.profile, "high")
        # 仓库配置当前是高配：qwen_asr + HY-MT1.5-1.8B（快） + 草稿开
        repo = load_config()
        self.assertEqual(repo.profile, "high")
        self.assertEqual(repo.capswriter.model_type, "qwen_asr")
        self.assertEqual(repo.mt.ollama.model, "demonbyron/HY-MT1.5-1.8B")
        self.assertTrue(repo.sensevoice.interim)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                '[general]\nprofile = "LOW"\n\n[mt.ollama]\nmodel = "gemma4:12b"\n\n'
                '[sensevoice]\ninterim = true\n\n[capswriter]\nmodel_type = "qwen_asr"\n',
                encoding="utf-8",
            )
            cfg = load_config(path)
            self.assertEqual(cfg.profile, "low")
            self.assertEqual(cfg.capswriter.model_type, "sensevoice")
            self.assertEqual(cfg.mt.ollama.model, "demonbyron/HY-MT1.5-1.8B")
            self.assertFalse(cfg.sensevoice.interim)

            # mid：SenseVoice + qwen3:4b + 草稿开
            apply_profile(cfg, "mid")
            self.assertEqual(cfg.profile, "mid")
            self.assertEqual(cfg.capswriter.model_type, "sensevoice")
            self.assertEqual(cfg.mt.ollama.model, "qwen3:4b-instruct-2507-q4_K_M")
            self.assertTrue(cfg.sensevoice.interim)
            # 切回 high
            apply_profile(cfg, "high")
            self.assertEqual(cfg.capswriter.model_type, "qwen_asr")
            self.assertEqual(cfg.mt.ollama.model, "demonbyron/HY-MT1.5-1.8B")
            self.assertTrue(cfg.sensevoice.interim)

            # 非 ollama 翻译引擎时不改 ollama 模型名
            apply_profile(cfg, "low")
            cfg.mt.engine = "openai"
            apply_profile(cfg, "high")
            self.assertEqual(cfg.mt.ollama.model, "demonbyron/HY-MT1.5-1.8B")

            path.write_text('[general]\nprofile = "ultra"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(path)
            with self.assertRaises(ValueError):
                apply_profile(cfg, "ultra")

            # 保存 profile 写回 [general]，其余内容保留
            path.write_text(
                '# 注释保留\n[general]\ndirection = "zh2ja"\n\n[tts]\nengine = "kokoro"\n',
                encoding="utf-8",
            )
            save_general_settings(path, {"profile": "low", "direction": "both"})
            saved = load_config(path)
            self.assertEqual(saved.profile, "low")
            self.assertEqual(saved.direction, "both")
            self.assertEqual(saved.mt.ollama.model, "demonbyron/HY-MT1.5-1.8B")
            self.assertFalse(saved.sensevoice.interim)
            self.assertIn("# 注释保留", path.read_text(encoding="utf-8"))

    def test_mt_model_override(self) -> None:
        """界面“翻译模型”下拉框写入 [general] mt_model，优先于性能档位预设。"""
        self.assertEqual(AppConfig().mt_model, "")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                '[general]\nprofile = "low"\nmt_model = "qwen3:4b-instruct-2507-q4_K_M"\n',
                encoding="utf-8",
            )
            cfg = load_config(path)
            self.assertEqual(cfg.profile, "low")
            self.assertEqual(cfg.mt_model, "qwen3:4b-instruct-2507-q4_K_M")
            self.assertEqual(cfg.mt.ollama.model, "qwen3:4b-instruct-2507-q4_K_M")
            # 切档位时仍用手动指定的模型
            apply_profile(cfg, "high")
            self.assertEqual(cfg.mt.ollama.model, "qwen3:4b-instruct-2507-q4_K_M")
            # 清空 mt_model 后回到档位预设
            cfg.mt_model = ""
            apply_profile(cfg, "high")
            self.assertEqual(cfg.mt.ollama.model, "demonbyron/HY-MT1.5-1.8B")
            # 保存写回 [general]，且空串表示跟随档位
            save_general_settings(path, {"mt_model": ""})
            self.assertEqual(load_config(path).mt_model, "")
            save_general_settings(path, {"mt_model": "demonbyron/HY-MT1.5-1.8B"})
            self.assertEqual(load_config(path).mt.ollama.model, "demonbyron/HY-MT1.5-1.8B")

    def test_tts_gender(self) -> None:
        self.assertEqual(AppConfig().tts.zh_gender, "female")
        self.assertEqual(AppConfig().tts.ja_gender, "female")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                '[tts]\nzh_gender = "male"\nja_gender = "FEMALE"\n', encoding="utf-8"
            )
            cfg = load_config(path)
            self.assertEqual(cfg.tts.zh_gender, "male")
            self.assertEqual(cfg.tts.ja_gender, "female")

            # 旧配置的 zh_voice / ja_voice（音色 ID）仍可加载，只是被忽略
            path.write_text(
                '[tts]\nzh_voice = 47\nja_voice = 0\nzh_gender = "male"\n', encoding="utf-8"
            )
            self.assertEqual(load_config(path).tts.zh_gender, "male")

            # 保存 gender 写回 [tts] 段，其余内容不变
            save_config_settings(path, "tts", {"zh_gender": "female", "ja_gender": "male"})
            cfg = load_config(path)
            self.assertEqual(cfg.tts.zh_gender, "female")
            self.assertEqual(cfg.tts.ja_gender, "male")

            path.write_text('[tts]\nzh_gender = "robot"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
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
