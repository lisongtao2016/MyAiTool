"""命令行入口：devices / selftest / run。"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
from pathlib import Path

from .audio import list_input_devices, list_output_devices
from .capswriter_server import CapsWriterServerLauncher
from .config import AppConfig, load_config
from .pipeline import DIR_JA, DIR_ZH, Event, Interpreter

logger = logging.getLogger("gscy")

_DIR_LABEL = {DIR_ZH: "中→日", DIR_JA: "日→中"}


def setup_logging(log_dir: Path, verbose: bool = False) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.FileHandler(log_dir / "gscy.log", encoding="utf-8"),
        logging.StreamHandler(sys.stderr),
    ]
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def cmd_devices(_: argparse.Namespace) -> int:
    print("输入设备（可填到 audio.zh_input / audio.ja_input）:")
    for d in list_input_devices():
        print("  ", d.label)
    print("输出设备（可填到 audio.output）:")
    for d in list_output_devices():
        print("  ", d.label)
    print("\n提示：系统声音采集可在 Windows 声音设置中启用“立体声混音”后选择对应输入设备。")
    return 0


def cmd_selftest(args: argparse.Namespace) -> int:
    cfg: AppConfig = load_config(args.config)
    ok = True

    def report(name: str, good: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and good
        print(f"[{'通过' if good else '失败'}] {name}{': ' + detail if detail else ''}")

    from .translate import build_translator

    try:
        tr = build_translator(cfg.mt)
        check = getattr(tr, "check", None)
        if check:
            check()
        report("翻译引擎", True, cfg.mt.engine)
        close = getattr(tr, "close", None)
        if close:
            close()
    except Exception as exc:
        report("翻译引擎", False, str(exc))

    from .asr_sensevoice import find_model_files
    from .tts import _find_first

    try:
        model, _tokens = find_model_files(cfg.resolve(cfg.sensevoice.model_dir))
        report("日语 ASR 模型", True, model.name)
    except Exception as exc:
        report("日语 ASR 模型", False, str(exc))

    vad = cfg.resolve(cfg.vad.model)
    report("VAD 模型", vad.exists(), str(vad))

    if cfg.tts.engine.lower() == "kokoro":
        try:
            zh_dir = cfg.resolve(cfg.tts.zh_model_dir)
            model = _find_first(zh_dir, ("model.int8.onnx", "model.onnx", "model.fp16.onnx"))
            _find_first(zh_dir, ("voices.bin",))
            report("中文 TTS 模型", True, model.name)
        except Exception as exc:
            report("中文 TTS 模型", False, str(exc))
        try:
            ja_dir = cfg.resolve(cfg.tts.ja_model_dir)
            model = _find_first(ja_dir, ("text_encoder.int8.onnx", "text_encoder.onnx"))
            _find_first(ja_dir, ("tts.json",))
            _find_first(ja_dir, ("voice.bin", "voice_style.bin"))
            report("日语 TTS 模型", True, model.name)
        except Exception as exc:
            report("日语 TTS 模型", False, str(exc))

    launcher = CapsWriterServerLauncher(cfg.capswriter, cfg.resolve(cfg.log_dir))
    if launcher.is_running():
        report("CapsWriter 服务端", True, cfg.capswriter.url)
    else:
        from .capswriter_server import find_server_entry

        entry = find_server_entry(launcher.server_dir)
        report("CapsWriter 服务端", False, f"未运行；入口: {entry or '未找到'}")

    try:
        from .audio import pick_input_device, pick_output_device

        report("中文输入设备", True, pick_input_device(cfg.audio.zh_input).label)
        report("日文输入设备", True, pick_input_device(cfg.audio.ja_input).label)
        report("播报输出设备", True, pick_output_device(cfg.audio.output).label)
    except Exception as exc:
        report("音频设备", False, str(exc))
    return 0 if ok else 1


def cmd_run(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    setup_logging(cfg.resolve(cfg.log_dir), verbose=args.verbose)
    if args.no_playback:
        cfg.tts.playback = False
    if args.no_tts:
        cfg.tts.engine = "none"
        cfg.tts.playback = False

    launcher = CapsWriterServerLauncher(cfg.capswriter, cfg.resolve(cfg.log_dir))
    try:
        launcher.ensure_running()
    except Exception as exc:
        print(f"启动失败: {exc}", file=sys.stderr)
        return 1

    def on_event(ev: Event) -> None:
        label = _DIR_LABEL.get(ev.direction, ev.direction)
        if ev.kind == "asr":
            print(f"[{label}] 原文: {ev.text}", flush=True)
        elif ev.kind == "mt":
            print(f"[{label}] 译文: {ev.text}", flush=True)
        elif ev.kind == "error":
            print(f"[{label}] 错误: {ev.text}", file=sys.stderr, flush=True)
        else:
            print(f"[{label}] {ev.text}", flush=True)

    interpreter = Interpreter(cfg, on_event=on_event)
    try:
        interpreter.start()
    except Exception as exc:
        logger.exception("管线启动失败")
        print(f"启动失败: {exc}", file=sys.stderr)
        launcher.stop_if_started()
        return 1

    print("同声传译运行中，按 Ctrl+C 退出。", flush=True)
    try:
        while interpreter.running:
            time.sleep(0.3)
        print("管线线程已全部退出，请检查上方错误。", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n正在退出…", flush=True)
    finally:
        interpreter.stop()
        launcher.stop_if_started()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gscy", description="中文↔日语离线同声传译")
    parser.add_argument("--config", help="配置文件路径（默认项目根目录 config.toml）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("devices", help="列出音频设备").set_defaults(func=cmd_devices)
    sub.add_parser("selftest", help="检查模型/引擎/设备是否就绪").set_defaults(func=cmd_selftest)

    p_run = sub.add_parser("run", help="开始同声传译")
    p_run.add_argument("--no-tts", action="store_true", help="只做识别+翻译，不合成语音")
    p_run.add_argument("--no-playback", action="store_true", help="合成但不播放")
    p_run.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    p_run.set_defaults(func=cmd_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
