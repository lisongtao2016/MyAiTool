"""翻译管线：音频采集 -> VAD 断句 -> ASR -> 机器翻译 -> TTS 播报。"""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

import numpy as np

from .asr_capswriter import CapsWriterASR
from .asr_sensevoice import SenseVoiceASR
from .audio import AudioInput, AudioPlayer, DeviceInfo, pick_input_device, same_output_endpoint
from .config import AppConfig
from .session import SessionRecorder
from .translate import JA_TO_ZH, ZH_TO_JA, Translator, build_translator
from .tts import TTS
from .vad import VadSegmenter

logger = logging.getLogger(__name__)

DIR_ZH = "zh"  # 中文说话人 -> 日语
DIR_JA = "ja"  # 日语说话人 -> 中文

# 实时状态阶段（Event.kind == "state"，Event.text 为下面之一），供界面打标记
PHASE_LISTENING = "listening"  # 等待说话
PHASE_ASR = "asr"  # AI 识别中
PHASE_MT = "mt"  # 翻译中
PHASE_TTS = "tts"  # 语音合成中
PHASE_PLAY = "play"  # 正在播报声音

# 方向 -> (翻译源语言, 输出语言)
_DIR_LANG = {
    DIR_ZH: (ZH_TO_JA, "ja"),
    DIR_JA: (JA_TO_ZH, "zh"),
}


def active_directions(mode: str) -> tuple[str, ...]:
    """翻译方向模式 -> 实际需要运行的翻译方向（见 config.DIRECTION_MODES）。"""
    if mode == "zh2ja":
        return (DIR_ZH,)
    if mode == "ja2zh":
        return (DIR_JA,)
    if mode == "both":
        return (DIR_ZH, DIR_JA)
    raise ValueError(f"未知翻译方向模式: {mode!r}")


@dataclass(frozen=True)
class Event:
    """传给界面的识别/翻译/错误事件。"""

    kind: str  # asr | mt | interim | error | info | state（state 的 text 是 PHASE_* 之一）
    direction: str  # zh | ja
    text: str


EventHandler = Callable[[Event], None]


class Interpreter:
    """双路同声传译：每路 采集线程 -> 识别/翻译线程，互不阻塞。"""

    def __init__(
        self,
        cfg: AppConfig,
        on_event: EventHandler | None = None,
        record_dir: str | Path | None = None,
    ):
        self.cfg = cfg
        self._on_event = on_event or (lambda e: None)
        # 录音目录：给了就把采集到的音频写成 WAV 存到该目录（见 session.SessionRecorder）
        self.record_dir: Path | None = Path(record_dir) if record_dir else None
        self._recorder: SessionRecorder | None = None
        self._record_warned = False
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

        self._player: AudioPlayer | None = None
        self._tts: TTS | None = None
        self._translator: Translator | None = None
        self._capswriter: CapsWriterASR | None = None
        self._sensevoice: SenseVoiceASR | None = None
        # 中文“边说边出字”草稿识别（本地 SenseVoice，language=zh）
        self._interim_asr: SenseVoiceASR | None = None
        self._inputs: list[AudioInput] = []
        self._segment_queues: dict[str, queue.Queue] = {DIR_ZH: queue.Queue(), DIR_JA: queue.Queue()}
        # 正在播报（已入队但还没播完）的方向
        self._playing: set[str] = set()

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        """加载模型、启动线程；模型或依赖缺失时抛异常。"""
        cfg = self.cfg
        active = active_directions(cfg.direction)
        main_dir = active[0]
        self._stop.clear()
        self._recorder = None
        self._record_warned = False
        self._emit("info", main_dir, "正在加载翻译引擎…")
        self._translator = build_translator(cfg.mt)
        check = getattr(self._translator, "check", None)
        if check:
            check()
        # 预热：首次调用 Ollama 需要把模型载入显存（可能 1~2 分钟），提前做掉
        if cfg.mt.engine.lower() == "ollama":
            self._emit("info", main_dir, "正在预热翻译模型（首次约 1~2 分钟）…")
            try:
                self._translator.translate("你好", ZH_TO_JA)
            except Exception as exc:
                logger.warning("翻译模型预热失败: %s", exc)

        # 只加载当前方向需要的 ASR：zh2ja 用 CapsWriter，ja2zh 用 SenseVoice
        if DIR_ZH in active:
            self._capswriter = CapsWriterASR(cfg.capswriter)
        if DIR_JA in active:
            self._sensevoice = SenseVoiceASR(cfg.sensevoice, cfg.resolve(cfg.sensevoice.model_dir))
        # 中文草稿识别：CapsWriter 要整句断句后才出结果，说话过程中先用本地 SenseVoice（约 60ms/句）
        # 刷出临时原文，像豆包语音输入一样“边说边出字”；只用于界面预览，不写 SRT。
        if DIR_ZH in active and cfg.sensevoice.interim:
            self._interim_asr = SenseVoiceASR(
                replace(cfg.sensevoice, language="zh"),
                cfg.resolve(cfg.sensevoice.model_dir),
            )

        if cfg.tts.engine.lower() == "kokoro" and cfg.tts.playback:
            self._tts = TTS(
                cfg.tts,
                cfg.resolve(cfg.tts.zh_model_dir),
                cfg.resolve(cfg.tts.ja_model_dir),
            )
        elif cfg.tts.engine.lower() not in ("kokoro", "none"):
            raise ValueError(f"未知 TTS 引擎: {cfg.tts.engine}（可选 kokoro / none）")

        if self._tts is not None:
            # 启动时预加载 TTS 引擎（按当前方向与播报开关），避免第一句临时加载卡顿（中文约 2~5s）
            want_langs: list[str] = []
            for direction in active:
                target = _DIR_LANG[direction][1]
                flag = cfg.tts.play_zh if target == "zh" else cfg.tts.play_ja
                if flag and target not in want_langs:
                    want_langs.append(target)
            if want_langs:
                self._emit("info", main_dir, "正在加载语音合成模型…")
                try:
                    self._tts.warmup(tuple(want_langs))
                except Exception as exc:
                    logger.exception("语音合成模型预加载失败")
                    self._emit("error", main_dir, f"语音合成模型加载失败: {exc}")
                    self._tts.close()
                    self._tts = None

        if cfg.tts.playback:
            self._player = AudioPlayer(cfg.audio.output)
            self._player.start()

        vad_model = cfg.resolve(cfg.vad.model)
        spec_of = {DIR_ZH: cfg.audio.zh_input, DIR_JA: cfg.audio.ja_input}
        devices: dict[int, DeviceInfo] = {}
        spec_by_index: dict[int, str] = {}
        dirs_by_index: dict[int, list[str]] = {}
        for direction in active:
            spec = spec_of[direction]
            dev = pick_input_device(spec)
            logger.info("方向 %s 输入设备: %s", direction, dev.label)
            dirs_by_index.setdefault(dev.index, []).append(direction)
            devices[dev.index] = dev
            spec_by_index[dev.index] = spec

        # 录音：每条采集流写一个 WAV（一路 -> audio.wav，两路 -> audio_zh.wav / audio_ja.wav）
        stream_names = ["shared" if len(dirs) > 1 else dirs[0] for dirs in dirs_by_index.values()]
        if self.record_dir is not None:
            try:
                self._recorder = SessionRecorder(self.record_dir, cfg.sample_rate, stream_names)
            except Exception as exc:
                logger.exception("初始化录音失败")
                self._emit("error", main_dir, f"录音初始化失败（不影响同传）: {exc}")
                self._recorder = None

        self._threads = []
        self._inputs = []
        for index, dirs in dirs_by_index.items():
            dev = devices[index]
            if len(dirs) > 1:
                # 两路指向同一个输入设备：只开一条采集流，分发给两个方向的 VAD
                # （WDM-KS 等驱动不允许同一设备同时打开两条输入流）
                logger.info("两路共用输入设备: %s", dev.label)
            # 回环输入且播报输出是同一个播放端点：本程序播报的 TTS 会被回环录到，
            # 若不止住就会「播报 -> 录到 -> 识别 -> 翻译 -> 再播报」自激循环。
            echo_ref = None
            if dev.loopback_index is not None and self._player is not None:
                player_dev = self._player.device
                ref = self._player.echo_reference
                if player_dev is not None and ref is not None and same_output_endpoint(player_dev.name, dev.name):
                    echo_ref = ref
                    logger.info("回环输入启用播报回声抵消: %s", dev.label)
            audio_in = AudioInput(
                spec_by_index[index],
                target_sr=cfg.sample_rate,
                device=dev,
                echo_reference=echo_ref,
            )
            self._inputs.append(audio_in)
            audio_in.start()
            stream_name = "shared" if len(dirs) > 1 else dirs[0]
            name = "capture-shared" if len(dirs) > 1 else f"capture-{dirs[0]}"
            self._threads.append(
                threading.Thread(
                    target=self._capture_loop,
                    args=([(d, vad_model) for d in dirs], audio_in, stream_name),
                    name=name,
                    daemon=True,
                )
            )
        self._threads += [
            threading.Thread(target=self._work_loop, args=(d,), name=f"work-{d}", daemon=True)
            for d in active
        ]
        self._threads.append(threading.Thread(target=self._state_loop, name="state-loop", daemon=True))
        for t in self._threads:
            t.start()
        self._emit("info", main_dir, "已开始监听，直接说话即可")
        for direction in active:
            self._state(direction, PHASE_LISTENING)

    def stop(self) -> None:
        self._stop.set()
        self._playing.clear()
        for item in self._inputs:
            item.stop()
        for q in self._segment_queues.values():
            q.put(None)
        for t in self._threads:
            t.join(timeout=3.0)
        self._threads = []
        if self._recorder is not None:
            self._recorder.close()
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
        self._capswriter = None
        self._sensevoice = None
        self._interim_asr = None

    @property
    def running(self) -> bool:
        return any(t.is_alive() for t in self._threads)

    @property
    def session_t0(self) -> float | None:
        """录音时间轴 0 点（monotonic 秒）；没开录音时为 None。"""
        return self._recorder.started_at if self._recorder is not None else None

    @property
    def recorded_files(self) -> list[str]:
        """本次录音写出的文件名（相对 record_dir，如 audio.wav）。"""
        return self._recorder.audio_files if self._recorder is not None else []

    @property
    def recording_duration(self) -> float:
        """已录制的音频时长（秒）。"""
        return self._recorder.duration if self._recorder is not None else 0.0

    def set_playback(self, enabled: bool) -> None:
        if self._player is not None:
            self._player.enabled = enabled
            if not enabled:
                self._player.clear()

    def set_tts_enabled(self, enabled: bool) -> None:
        """运行中开关“合成语音 (TTS)”：关 = 立即停止播报；开 = 按需加载 TTS 与播放器。"""
        self.cfg.tts.playback = enabled
        if not enabled:
            self.set_playback(False)
            return
        if self._tts is None and self.cfg.tts.engine.lower() == "kokoro":
            self._tts = TTS(
                self.cfg.tts,
                self.cfg.resolve(self.cfg.tts.zh_model_dir),
                self.cfg.resolve(self.cfg.tts.ja_model_dir),
            )
        if self._player is None:
            self._player = AudioPlayer(self.cfg.audio.output)
            self._player.start()
        self._player.enabled = True

    def set_direction_playback(
        self, zh: bool | None = None, ja: bool | None = None
    ) -> None:
        """运行中切换“播报中文 / 播报日语”，下一句立即按新开关生效。"""
        if zh is not None:
            self.cfg.tts.play_zh = bool(zh)
        if ja is not None:
            self.cfg.tts.play_ja = bool(ja)

    # ------------------------------------------------------------------ 内部逻辑
    def _emit(self, kind: str, direction: str, text: str) -> None:
        try:
            self._on_event(Event(kind, direction, text))
        except Exception as exc:  # pragma: no cover - 界面回调异常不影响管线
            logger.warning("事件回调异常: %s", exc)

    def _state(self, direction: str, phase: str) -> None:
        self._emit("state", direction, phase)

    def _state_loop(self) -> None:
        """播报队列排空后，把该方向的状态从“播报中”切回“监听中”。"""
        while not self._stop.is_set():
            if self._playing:
                player = self._player
                if player is None or not player.busy:
                    for direction in list(self._playing):
                        self._playing.discard(direction)
                        self._state(direction, PHASE_LISTENING)
            time.sleep(0.1)

    def _capture_loop(
        self, targets: list[tuple[str, object]], audio_input: AudioInput, stream_name: str = ""
    ) -> None:
        """读取采集队列 -> 写入录音（若开启）-> VAD 断句 -> 把整句放入各方向的识别队列。

        targets 为 [(方向, VAD 模型路径), ...]，通常只有一个；两路共用设备时有两个。
        stream_name 是录音里这条采集流的名字（zh / ja / shared）。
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
        interval = max(0.0, float(self.cfg.sensevoice.interim_interval))
        max_tail = int(self.cfg.sample_rate * 8)
        last_interim = {direction: float("-inf") for direction, _, _ in segmenters}
        while not self._stop.is_set():
            try:
                block = audio_input.queue.get(timeout=0.3)
            except queue.Empty:
                continue
            if self._recorder is not None and stream_name:
                try:
                    self._recorder.write(stream_name, block)
                except Exception as exc:  # 录音失败不影响同传
                    if not self._record_warned:
                        self._record_warned = True
                        logger.exception("写入录音文件失败: %s", exc)
            for direction, segmenter, out_q in segmenters:
                try:
                    segments = segmenter.accept(block)
                except Exception as exc:  # pragma: no cover
                    logger.exception("VAD 处理失败")
                    self._emit("error", direction, f"VAD 处理失败: {exc}")
                    segmenter.reset()
                    continue
                for segment in segments:
                    out_q.put(segment)
                    if self._interim_asr is not None and direction == DIR_ZH:
                        # 这句已断句定稿：先清掉“边说边出字”的草稿，等正式识别结果
                        last_interim[direction] = time.monotonic()
                        self._emit("interim", direction, "")
                self._emit_interim(direction, segmenter, last_interim, interval, max_tail)
        for _direction, segmenter, out_q in segmenters:
            try:
                for segment in segmenter.flush():
                    out_q.put(segment)
            except Exception:  # pragma: no cover
                pass

    def _emit_interim(
        self,
        direction: str,
        segmenter: VadSegmenter,
        last_interim: dict[str, float],
        interval: float,
        max_tail: int,
    ) -> None:
        """说话过程中周期性识别“正在说的话”，发 interim 事件给界面先灰字显示。"""
        asr = self._interim_asr
        if asr is None or direction != DIR_ZH:
            return
        now = time.monotonic()
        if now - last_interim[direction] < interval:
            return
        getter = getattr(segmenter, "current_speech", None)
        speech = getter() if getter is not None else None
        if speech is None or speech.size < int(0.3 * self.cfg.sample_rate):
            return
        last_interim[direction] = now
        if speech.size > max_tail:
            speech = speech[-max_tail:]
        try:
            text = " ".join(asr.transcribe(speech, self.cfg.sample_rate).split())
        except Exception as exc:  # pragma: no cover - 草稿失败不影响正式识别
            logger.debug("草稿识别失败: %s", exc)
            return
        if text:
            self._emit("interim", direction, text)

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
        self._state(direction, PHASE_ASR)
        t_asr = time.perf_counter()
        try:
            text = self._transcribe(direction, segment)
        except Exception as exc:
            logger.exception("ASR 失败")
            self._emit("error", direction, f"识别失败: {exc}")
            self._state(direction, PHASE_LISTENING)
            return
        asr_s = time.perf_counter() - t_asr
        text = " ".join(text.split())
        if not text:
            self._state(direction, PHASE_LISTENING)
            return
        self._emit("asr", direction, text)

        self._state(direction, PHASE_MT)
        t_mt = time.perf_counter()
        try:
            translated = self._translator.translate(text, source_lang) if self._translator else ""
        except Exception as exc:
            logger.exception("翻译失败")
            self._emit("error", direction, f"翻译失败: {exc}")
            self._state(direction, PHASE_LISTENING)
            return
        mt_s = time.perf_counter() - t_mt
        translated = " ".join(translated.split())
        if not translated:
            self._state(direction, PHASE_LISTENING)
            return
        self._emit("mt", direction, translated)

        if self._tts is None or self._player is None or not self._player.enabled:
            self._log_timing(direction, asr_s, mt_s, 0.0, text, translated)
            self._state(direction, PHASE_LISTENING)
            return
        # 分方向播报开关：关掉某方向的播报后，该方向只显示字幕（不合成也不播报）
        if not (self.cfg.tts.play_zh if target_lang == "zh" else self.cfg.tts.play_ja):
            self._log_timing(direction, asr_s, mt_s, 0.0, text, translated)
            self._state(direction, PHASE_LISTENING)
            return
        self._state(direction, PHASE_TTS)
        t_tts = time.perf_counter()
        try:
            samples, sr = self._tts.synthesize(translated, target_lang)
            tts_s = time.perf_counter() - t_tts
            self._playing.add(direction)
            self._player.enqueue(samples, sr)
        except Exception as exc:
            logger.exception("TTS 失败")
            self._playing.discard(direction)
            self._emit("error", direction, f"语音合成失败: {exc}")
            self._state(direction, PHASE_LISTENING)
            return
        self._log_timing(direction, asr_s, mt_s, tts_s, text, translated)
        self._state(direction, PHASE_PLAY)

    @staticmethod
    def _log_timing(
        direction: str, asr_s: float, mt_s: float, tts_s: float, text: str, translated: str
    ) -> None:
        logger.info(
            "句级耗时 [%s]: ASR %.2fs  MT %.2fs  TTS %.2fs | %s -> %s",
            direction, asr_s, mt_s, tts_s, text, translated,
        )

    def _transcribe(self, direction: str, segment: np.ndarray) -> str:
        if direction == DIR_ZH:
            assert self._capswriter is not None
            return self._capswriter.transcribe(segment, self.cfg.sample_rate)
        assert self._sensevoice is not None
        return self._sensevoice.transcribe(segment, self.cfg.sample_rate)
