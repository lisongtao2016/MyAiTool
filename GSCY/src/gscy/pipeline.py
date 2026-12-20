"""翻译管线：音频采集 -> VAD 断句 -> ASR -> 机器翻译 -> TTS 播报。"""

from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .asr_capswriter import CapsWriterASR
from .asr_sensevoice import SenseVoiceASR
from .audio import AudioInput, AudioPlayer, pick_input_device
from .config import AppConfig
from .translate import JA_TO_ZH, ZH_TO_JA, Translator, build_translator
from .tts import TTS
from .vad import VadSegmenter

logger = logging.getLogger(__name__)

DIR_ZH = "zh"  # 中文说话人 -> 日语
DIR_JA = "ja"  # 日语说话人 -> 中文

# 方向 -> (翻译源语言, 输出语言)
_DIR_LANG = {
    DIR_ZH: (ZH_TO_JA, "ja"),
    DIR_JA: (JA_TO_ZH, "zh"),
}


@dataclass(frozen=True)
class Event:
    """传给界面的识别/翻译/错误事件。"""

    kind: str  # asr | mt | error | info
    direction: str  # zh | ja
    text: str


EventHandler = Callable[[Event], None]


class Interpreter:
    """双路同声传译：每路 采集线程 -> 识别/翻译线程，互不阻塞。"""

    def __init__(self, cfg: AppConfig, on_event: EventHandler | None = None):
        self.cfg = cfg
        self._on_event = on_event or (lambda e: None)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

        self._player: AudioPlayer | None = None
        self._tts: TTS | None = None
        self._translator: Translator | None = None
        self._capswriter: CapsWriterASR | None = None
        self._sensevoice: SenseVoiceASR | None = None
        self._inputs: list[AudioInput] = []
        self._segment_queues: dict[str, queue.Queue] = {DIR_ZH: queue.Queue(), DIR_JA: queue.Queue()}

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        """加载模型、启动线程；模型或依赖缺失时抛异常。"""
        cfg = self.cfg
        self._stop.clear()
        self._emit("info", DIR_ZH, "正在加载翻译引擎…")
        self._translator = build_translator(cfg.mt)
        check = getattr(self._translator, "check", None)
        if check:
            check()
        # 预热：首次调用 Ollama 需要把模型载入显存（可能 1~2 分钟），提前做掉
        if cfg.mt.engine.lower() == "ollama":
            self._emit("info", DIR_ZH, "正在预热翻译模型（首次约 1~2 分钟）…")
            try:
                self._translator.translate("你好", ZH_TO_JA)
            except Exception as exc:
                logger.warning("翻译模型预热失败: %s", exc)

        self._capswriter = CapsWriterASR(cfg.capswriter)
        self._sensevoice = SenseVoiceASR(cfg.sensevoice, cfg.resolve(cfg.sensevoice.model_dir))

        if cfg.tts.engine.lower() == "kokoro":
            self._tts = TTS(
                cfg.tts,
                cfg.resolve(cfg.tts.zh_model_dir),
                cfg.resolve(cfg.tts.ja_model_dir),
            )
        elif cfg.tts.engine.lower() != "none":
            raise ValueError(f"未知 TTS 引擎: {cfg.tts.engine}（可选 kokoro / none）")

        if cfg.tts.playback:
            self._player = AudioPlayer(cfg.audio.output)
            self._player.start()

        vad_model = cfg.resolve(cfg.vad.model)
        zh_dev = pick_input_device(cfg.audio.zh_input)
        ja_dev = pick_input_device(cfg.audio.ja_input)
        self._threads = []
        if zh_dev.index == ja_dev.index:
            # 两路指向同一个输入设备：只开一条采集流，分发给两个方向的 VAD
            # （WDM-KS 等驱动不允许同一设备同时打开两条输入流）
            logger.info("两路共用输入设备: %s", zh_dev.label)
            shared = AudioInput(cfg.audio.zh_input, target_sr=cfg.sample_rate, device=zh_dev)
            self._inputs = [shared]
            shared.start()
            self._threads.append(
                threading.Thread(
                    target=self._capture_loop,
                    args=([(DIR_ZH, vad_model), (DIR_JA, vad_model)], shared),
                    name="capture-shared",
                    daemon=True,
                )
            )
        else:
            zh_input = AudioInput(cfg.audio.zh_input, target_sr=cfg.sample_rate, device=zh_dev)
            ja_input = AudioInput(cfg.audio.ja_input, target_sr=cfg.sample_rate, device=ja_dev)
            self._inputs = [zh_input, ja_input]
            for item in self._inputs:
                item.start()
            self._threads.append(
                threading.Thread(
                    target=self._capture_loop,
                    args=([(DIR_ZH, vad_model)], zh_input),
                    name="capture-zh",
                    daemon=True,
                )
            )
            self._threads.append(
                threading.Thread(
                    target=self._capture_loop,
                    args=([(DIR_JA, vad_model)], ja_input),
                    name="capture-ja",
                    daemon=True,
                )
            )
        self._threads += [
            threading.Thread(target=self._work_loop, args=(DIR_ZH,), name="work-zh", daemon=True),
            threading.Thread(target=self._work_loop, args=(DIR_JA,), name="work-ja", daemon=True),
        ]
        for t in self._threads:
            t.start()
        self._emit("info", DIR_ZH, "已开始监听，直接说话即可")

    def stop(self) -> None:
        self._stop.set()
        for item in self._inputs:
            item.stop()
        for q in self._segment_queues.values():
            q.put(None)
        for t in self._threads:
            t.join(timeout=3.0)
        self._threads = []
        if self._player is not None:
            self._player.stop()
            self._player = None
        if self._tts is not None:
            self._tts.close()
            self._tts = None
        close = getattr(self._translator, "close", None)
        if close:
            close()
        self._translator = None

    @property
    def running(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    def set_playback(self, enabled: bool) -> None:
        if self._player is not None:
            self._player.enabled = enabled
            if not enabled:
                self._player.clear()

    # ------------------------------------------------------------------ 内部逻辑
    def _emit(self, kind: str, direction: str, text: str) -> None:
        try:
            self._on_event(Event(kind, direction, text))
        except Exception as exc:  # pragma: no cover - 界面回调异常不影响管线
            logger.warning("事件回调异常: %s", exc)

    def _capture_loop(self, targets: list[tuple[str, object]], audio_input: AudioInput) -> None:
        """读取采集队列 -> VAD 断句 -> 把整句放入各方向的识别队列。

        targets 为 [(方向, VAD 模型路径), ...]，通常只有一个；两路共用设备时有两个。
        """
        segmenters: list[tuple[str, VadSegmenter, queue.Queue]] = []
        for direction, vad_model in targets:
            try:
                segmenter = VadSegmenter(self.cfg.vad, vad_model, sample_rate=self.cfg.sample_rate)
            except Exception as exc:
                logger.exception("VAD 初始化失败")
                self._emit("error", direction, f"VAD 初始化失败: {exc}")
                continue
            segmenters.append((direction, segmenter, self._segment_queues[direction]))
        if not segmenters:
            return
        while not self._stop.is_set():
            try:
                block = audio_input.queue.get(timeout=0.3)
            except queue.Empty:
                continue
            for direction, segmenter, out_q in segmenters:
                try:
                    for segment in segmenter.accept(block):
                        out_q.put(segment)
                except Exception as exc:  # pragma: no cover
                    logger.exception("VAD 处理失败")
                    self._emit("error", direction, f"VAD 处理失败: {exc}")
                    segmenter.reset()
        for _direction, segmenter, out_q in segmenters:
            try:
                for segment in segmenter.flush():
                    out_q.put(segment)
            except Exception:  # pragma: no cover
                pass

    def _work_loop(self, direction: str) -> None:
        in_q = self._segment_queues[direction]
        while not self._stop.is_set():
            try:
                segment = in_q.get(timeout=0.3)
            except queue.Empty:
                continue
            if segment is None:
                continue
            self._process_segment(direction, segment)

    def _process_segment(self, direction: str, segment: np.ndarray) -> None:
        source_lang, target_lang = _DIR_LANG[direction]
        try:
            text = self._transcribe(direction, segment)
        except Exception as exc:
            logger.exception("ASR 失败")
            self._emit("error", direction, f"识别失败: {exc}")
            return
        text = " ".join(text.split())
        if not text:
            return
        self._emit("asr", direction, text)

        try:
            translated = self._translator.translate(text, source_lang) if self._translator else ""
        except Exception as exc:
            logger.exception("翻译失败")
            self._emit("error", direction, f"翻译失败: {exc}")
            return
        translated = " ".join(translated.split())
        if not translated:
            return
        self._emit("mt", direction, translated)

        if self._tts is None or self._player is None or not self._player.enabled:
            return
        try:
            samples, sr = self._tts.synthesize(translated, target_lang)
            self._player.enqueue(samples, sr)
        except Exception as exc:
            logger.exception("TTS 失败")
            self._emit("error", direction, f"语音合成失败: {exc}")

    def _transcribe(self, direction: str, segment: np.ndarray) -> str:
        if direction == DIR_ZH:
            assert self._capswriter is not None
            return self._capswriter.transcribe(segment, self.cfg.sample_rate)
        assert self._sensevoice is not None
        return self._sensevoice.transcribe(segment, self.cfg.sample_rate)
