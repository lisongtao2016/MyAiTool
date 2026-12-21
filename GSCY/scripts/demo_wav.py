"""用模型自带的示例 wav 走一遍完整链路（不需要麦克风/说话）：

    中文 zh.wav -> CapsWriter ASR -> 翻译(日) -> Supertonic TTS
    日语 ja.wav -> SenseVoice ASR -> 翻译(中) -> Kokoro TTS

用法：
    python -X utf8 scripts\\demo_wav.py            # 只打印文字和时长
    python -X utf8 scripts\\demo_wav.py --play     # 同时通过系统默认输出设备播报
    python -X utf8 scripts\\demo_wav.py --no-tts   # 跳过语音合成
"""

from __future__ import annotations

import argparse
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from gscy.asr_capswriter import CapsWriterASR  # noqa: E402
from gscy.asr_sensevoice import SenseVoiceASR  # noqa: E402
from gscy.audio import resample_audio  # noqa: E402
from gscy.config import load_config  # noqa: E402
from gscy.translate import JA_TO_ZH, ZH_TO_JA, build_translator  # noqa: E402
from gscy.tts import TTS  # noqa: E402


def read_wav(path: Path, target_sr: int) -> np.ndarray:
    """读 16-bit PCM wav -> 单声道 float32 @ target_sr。"""
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        channels = w.getnchannels()
        raw = w.readframes(w.getnframes())
    data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return resample_audio(data, sr, target_sr)


def play(samples: np.ndarray, sr: int, label: str) -> None:
    import sounddevice as sd

    print(f"   ▶ 播报（{samples.size / sr:.2f}s @ {sr}Hz）…")
    sd.play(samples, sr)
    sd.wait()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--play", action="store_true", help="播放合成语音（系统默认输出设备）")
    parser.add_argument("--no-tts", action="store_true", help="跳过 TTS")
    args = parser.parse_args()

    cfg = load_config()
    wav_dir = cfg.resolve(cfg.sensevoice.model_dir) / "test_wavs"
    translator = build_translator(cfg.mt)
    tts = None
    if not args.no_tts and cfg.tts.engine.lower() != "none":
        tts = TTS(cfg.tts, cfg.resolve(cfg.tts.zh_model_dir), cfg.resolve(cfg.tts.ja_model_dir))

    cases = [
        ("zh", "中文 → 日语", wav_dir / "zh.wav"),
        ("ja", "日语 → 中文", wav_dir / "ja.wav"),
    ]
    asr = {
        "zh": CapsWriterASR(cfg.capswriter),
        "ja": SenseVoiceASR(cfg.sensevoice, cfg.resolve(cfg.sensevoice.model_dir)),
    }
    src_lang = {"zh": ZH_TO_JA, "ja": JA_TO_ZH}
    dst_lang = {"zh": "ja", "ja": "zh"}

    try:
        for direction, title, wav in cases:
            if not wav.exists():
                print(f"[跳过] {title}: 找不到 {wav}")
                continue
            print(f"\n=== {title} ({wav.name}) ===")
            samples = read_wav(wav, cfg.sample_rate)
            t0 = time.perf_counter()
            text = asr[direction].transcribe(samples, cfg.sample_rate)
            t1 = time.perf_counter()
            print(f"   ASR : {text}    ({t1 - t0:.2f}s)")
            translated = translator.translate(text, src_lang[direction])
            t2 = time.perf_counter()
            print(f"   翻译: {translated}    ({t2 - t1:.2f}s)")
            if tts is not None and translated.strip():
                audio, sr = tts.synthesize(translated, dst_lang[direction])
                t3 = time.perf_counter()
                print(f"   TTS : {audio.size} samples @ {sr}Hz, {audio.size / sr:.2f}s    ({t3 - t2:.2f}s)")
                if args.play:
                    play(audio, sr, title)
        return 0
    finally:
        close = getattr(translator, "close", None)
        if close:
            close()
        if tts is not None:
            tts.close()


if __name__ == "__main__":
    raise SystemExit(main())
