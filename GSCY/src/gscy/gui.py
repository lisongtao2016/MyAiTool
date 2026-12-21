"""Tkinter 图形界面：选择麦克风 / 音源 / 播报设备，一键开始同声传译。"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable, Iterable

from .audio import (
    DeviceInfo,
    device_spec,
    list_input_devices,
    list_output_devices,
)
from .capswriter_server import CapsWriterServerLauncher
from .config import (
    DIRECTION_MODES,
    PROFILE_LEVELS,
    PROFILES,
    ROOT,
    AppConfig,
    apply_profile,
    load_config,
    save_config_settings,
    save_general_settings,
    save_audio_settings,
)
from .pipeline import (
    DIR_JA,
    DIR_ZH,
    PHASE_ASR,
    PHASE_LISTENING,
    PHASE_MT,
    PHASE_PLAY,
    PHASE_TTS,
    Event,
    Interpreter,
    active_directions,
)
from .session import (
    SESSIONS_DIR,
    SUBTITLE_FILE,
    ReplayPlayer,
    Session,
    SessionInfo,
    cues_at,
    format_clock,
    list_sessions,
    load_session,
    save_session,
)
from .subtitles import Cue, SubtitleTrack
from .translate import ollama_model_ready, ollama_models, pull_ollama_model

logger = logging.getLogger(__name__)

DEFAULT_LABEL = "（系统默认）"
_DIR_LABEL = {DIR_ZH: "中→日", DIR_JA: "日→中"}
_MODE_LABELS = {
    "zh2ja": "中→日（我说中文 → 播报日语）",
    "ja2zh": "日→中（输入日语 → 播报中文）",
    "both": "双向（中↔日同时）",
}

_GENDER_LABELS = {"female": "女声", "male": "男声"}
# 历史录音窗口里显示的方向简称
_SESSION_DIR_LABELS = {"zh2ja": "中→日", "ja2zh": "日→中", "both": "双向（中↔日）"}
# 性能档位下拉框显示顺序：高配 / 中配 / 低配（见 config.PROFILES）
_PROFILE_LABELS = {level: PROFILES[level].label for level in PROFILE_LEVELS}
_PROFILE_BY_LABEL = {label: level for level, label in _PROFILE_LABELS.items()}
# 翻译模型下拉框中“跟随性能档位”的选项
_AUTO_MODEL_LABEL = "跟随档位（自动）"


def _fmt_model_size(size: int) -> str:
    """把字节数格式化成下拉框里的提示（如 1.1 GB / 850 MB）；未知返回空串。"""
    if size <= 0:
        return ""
    if size >= 1024**3:
        return f"{size / 1024**3:.1f} GB"
    return f"{size / 1024**2:.0f} MB"


def _model_short_name(name: str) -> str:
    """去掉 Ollama 默认的 :latest 后缀，便于界面显示与写回配置。"""
    return name[: -len(":latest")] if name.endswith(":latest") else name

_FONT = ("Microsoft YaHei UI", 10)
_FONT_BOLD = ("Microsoft YaHei UI", 10, "bold")
_FONT_STATE = ("Microsoft YaHei UI", 11, "bold")

# 实时阶段 -> (显示文字, 主窗口文字颜色, 是否闪烁)；阶段名见 pipeline.PHASE_*
_PHASE_IDLE = "idle"
_PHASE_STARTING = "starting"
_PHASE_STOPPING = "stopping"
_PHASE_MAIN = {
    _PHASE_IDLE: ("○ 未启动", "#888888", False),
    _PHASE_STARTING: ("◌ 正在启动…", "#b8860b", True),
    _PHASE_STOPPING: ("◌ 正在停止…", "#b8860b", True),
    PHASE_LISTENING: ("● 监听中（等待说话）", "#0a8f3c", False),
    PHASE_ASR: ("● AI 识别中…", "#1565c0", True),
    PHASE_MT: ("● AI 翻译中…", "#7b1fa2", True),
    PHASE_TTS: ("● 语音合成中…", "#e65100", True),
    PHASE_PLAY: ("♪ 正在播报声音…", "#c2185b", True),
}
_PHASE_MAIN_DIM = "#c8c8c8"
# 悬浮字幕窗是深色背景，用更亮的颜色
_PHASE_SUB = {
    _PHASE_IDLE: ("○ 未启动", "#8a8a8a"),
    _PHASE_STARTING: ("◌ 正在启动…", "#ffd54f"),
    _PHASE_STOPPING: ("◌ 正在停止…", "#ffd54f"),
    PHASE_LISTENING: ("● 监听中", "#69f0ae"),
    PHASE_ASR: ("● AI 识别中…", "#40c4ff"),
    PHASE_MT: ("● AI 翻译中…", "#ce93d8"),
    PHASE_TTS: ("● 语音合成中…", "#ffb74d"),
    PHASE_PLAY: ("♪ 正在播报声音…", "#ff80ab"),
}
_PHASE_SUB_DIM = "#4a4a4a"
_BLINK_MS = 400

# 实时状态旁的动态小图标：收到语音 -> 喇叭 + 声波；播报语音 -> 头像张嘴说话 + 声波
_ANIM_MS = 140
_ICON_W = 46
_ICON_H = 30


def _icon_mode_for_phase(phase: str) -> str:
    if phase == PHASE_PLAY:
        return "speak"
    if phase in (PHASE_ASR, PHASE_MT, PHASE_TTS):
        return "receive"
    return "off"


class ActivityIcon(tk.Canvas):
    """跟着实时阶段动的小图标。

    - ``receive``：喇叭 + 一圈圈声波（收到 / 正在处理语音）
    - ``speak``：头像嘴巴一张一合 + 声波（正在播报译文）
    - ``off``：清空不显示
    """

    def __init__(self, master: tk.Misc, bg: str = "#f0f0f0") -> None:
        super().__init__(
            master, width=_ICON_W, height=_ICON_H, bg=bg, highlightthickness=0, bd=0
        )
        self._mode = "off"
        self._color = "#1565c0"
        self._frame = 0
        self._timer: str | None = None

    def set_mode(self, mode: str, color: str | None = None) -> None:
        color = color or self._color
        if mode == self._mode and color == self._color:
            return
        self._mode = mode
        self._color = color
        self._frame = 0
        self._redraw()
        if mode == "off":
            self._cancel()
        elif self._timer is None:
            self._schedule()

    def destroy(self) -> None:
        self._cancel()
        super().destroy()

    def _cancel(self) -> None:
        if self._timer is not None:
            try:
                self.after_cancel(self._timer)
            except tk.TclError:
                pass
            self._timer = None

    def _schedule(self) -> None:
        try:
            self._timer = self.after(_ANIM_MS, self._tick)
        except tk.TclError:
            self._timer = None

    def _tick(self) -> None:
        self._timer = None
        if self._mode == "off":
            return
        self._frame += 1
        self._redraw()
        self._schedule()

    def _redraw(self) -> None:
        try:
            self.delete("all")
        except tk.TclError:
            self._cancel()
            return
        if self._mode == "speak":
            self._draw_face()
        elif self._mode == "receive":
            self._draw_horn()

    def _draw_waves(self, x0: int, phase: int) -> None:
        """在 x0 右侧画 3 道弧线，按 phase 轮流加粗（像声波一圈圈扩散）。"""
        cy = _ICON_H // 2
        lit = phase % 4
        for i in range(3):
            radius = 5 + i * 4
            self.create_arc(
                x0 - radius, cy - radius, x0 + radius, cy + radius,
                start=-48, extent=96, style="arc",
                outline=self._color, width=3 if lit == i else 1,
            )

    def _draw_horn(self) -> None:
        c = self._color
        self.create_polygon(
            2, 11, 8, 11, 15, 5, 15, 25, 8, 19, 2, 19, fill=c, outline=c
        )
        self._draw_waves(17, self._frame)

    def _draw_face(self) -> None:
        c = self._color
        self.create_oval(1, 2, 23, 24, outline=c, width=2)
        self.create_oval(7, 9, 10, 12, fill=c, outline=c)
        self.create_oval(14, 9, 17, 12, fill=c, outline=c)
        mouth = self._frame % 4
        if mouth == 0:
            self.create_line(7, 17, 17, 17, fill=c, width=2)
        elif mouth == 2:
            self.create_oval(8, 15, 16, 21, fill=c, outline=c)
        else:
            self.create_oval(8, 15, 16, 19, outline=c, width=2)
        self._draw_waves(23, self._frame)


class MainWindow:
    """主窗口。Tk 控件只在主线程操作，后台线程通过队列（_events）投递消息。"""

    def __init__(
        self,
        root: tk.Tk,
        cfg_path: str | Path | None = None,
        no_tts: bool = False,
        no_playback: bool = False,
        direction: str | None = None,
        profile: str | None = None,
    ) -> None:
        self.root = root
        self.cfg_path = Path(cfg_path) if cfg_path else ROOT / "config.toml"
        self.cfg: AppConfig = load_config(self.cfg_path)

        self._devices_in: list[DeviceInfo] = []
        self._devices_out: list[DeviceInfo] = []
        self._interp: Interpreter | None = None
        self._launcher: CapsWriterServerLauncher | None = None
        self._busy = False
        self._want_stop = False
        self._events: queue.Queue[tuple] = queue.Queue()
        self._track: SubtitleTrack | None = None
        self._sub_win: SubtitleWindow | None = None
        # 当前会话：录音开启时录制到 logs/sessions/<时间戳>/，停止后写入 session.json / transcript.txt
        self._session_dir: Path | None = None
        self._session_meta: dict | None = None
        self._pending_sub_path: Path | None = None
        self._last_cues: dict[str, Cue] = {}
        # “边说边出字”的草稿原文（还没定稿，不写日志/SRT）
        self._interim: dict[str, str] = {}
        self._phase: dict[str, str] = {DIR_ZH: _PHASE_IDLE, DIR_JA: _PHASE_IDLE}
        self._phase_labels: dict[str, ttk.Label] = {}
        self._activity: dict[str, ActivityIcon] = {}
        self._blink_on = True

        root.title("GSCY 同声传译（中↔日）")
        root.geometry("820x600")
        root.minsize(720, 520)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        default_tts = not no_tts and self.cfg.tts.engine.lower() != "none"
        default_play = default_tts and self.cfg.tts.playback and not no_playback
        self._tts_var = tk.BooleanVar(value=default_tts)
        # 是否播放翻译后的译文语音：两个复选框分别控制中文（日→中）和日语（中→日）
        self._play_zh_var = tk.BooleanVar(value=default_play and self.cfg.tts.play_zh)
        self._play_ja_var = tk.BooleanVar(value=default_play and self.cfg.tts.play_ja)
        self._status_var = tk.StringVar(value="未启动")
        self._zh_var = tk.StringVar(value=DEFAULT_LABEL)
        self._ja_var = tk.StringVar(value=DEFAULT_LABEL)
        self._out_var = tk.StringVar(value=DEFAULT_LABEL)
        self._sub_var = tk.BooleanVar(value=True)
        # 每次运行是否录音并保存到 logs/sessions/（录音 WAV + 翻译文字）
        self._rec_var = tk.BooleanVar(value=True)
        initial_mode = direction if direction in DIRECTION_MODES else self.cfg.direction
        self._mode_var = tk.StringVar(value=initial_mode)
        initial_gender = (
            self.cfg.tts.ja_gender if initial_mode in ("zh2ja", "both") else self.cfg.tts.zh_gender
        )
        self._voice_var = tk.StringVar(
            value=_GENDER_LABELS.get(initial_gender, _GENDER_LABELS["female"])
        )
        initial_profile = profile if profile in PROFILE_LEVELS else self.cfg.profile
        if initial_profile not in PROFILE_LEVELS:
            initial_profile = "high"
        self._profile_var = tk.StringVar(value=_PROFILE_LABELS[initial_profile])
        self._profile_hint_var = tk.StringVar(value="")
        # 翻译模型下拉框：显示文本 -> Ollama 模型名；_ollama_models 缓存已安装模型 (名称, 字节数)
        self._model_var = tk.StringVar(value=_AUTO_MODEL_LABEL)
        self._model_labels: dict[str, str] = {}
        self._ollama_models: list[tuple[str, int]] | None = None

        self._build_ui()
        self._refresh_devices(initial=True)
        self._apply_mode()
        self._on_profile_change()
        self._toggle_subtitle()
        self.root.after(100, self._poll_events)
        self.root.after(_BLINK_MS, self._blink_tick)

    # ------------------------------------------------------------------ 界面
    def _build_ui(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.configure(".", font=_FONT)
        except tk.TclError:  # pragma: no cover - 主题不支持时忽略
            pass

        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)

        # ---- 设备区 ----
        dev_box = ttk.LabelFrame(outer, text="翻译方向 / 音频设备", padding=10)
        dev_box.pack(fill="x")
        dev_box.columnconfigure(1, weight=1)

        # ---- 翻译方向（单选）----
        mode_row = ttk.Frame(dev_box)
        mode_row.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        ttk.Label(mode_row, text="翻译方向:").pack(side="left", padx=(0, 8))
        self._mode_buttons: list[ttk.Radiobutton] = []
        for mode in DIRECTION_MODES:
            rb = ttk.Radiobutton(
                mode_row, text=_MODE_LABELS[mode], value=mode,
                variable=self._mode_var, command=self._on_mode_change,
            )
            rb.pack(side="left", padx=(0, 12))
            self._mode_buttons.append(rb)

        def add_combo(row: int, label: str, var: tk.StringVar) -> tuple[ttk.Label, ttk.Combobox]:
            lbl = ttk.Label(dev_box, text=label)
            lbl.grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
            combo = ttk.Combobox(dev_box, textvariable=var, state="readonly", font=_FONT)
            combo.grid(row=row, column=1, sticky="ew", pady=4)
            return lbl, combo

        self.zh_label, self.zh_combo = add_combo(1, "中文说话人麦克风:", self._zh_var)
        self.ja_label, self.ja_combo = add_combo(2, "日语说话人麦克风:", self._ja_var)
        _, self.out_combo = add_combo(3, "播报输出（扬声器）:", self._out_var)

        # ---- 性能档位（高配 / 中配 / 低配）----
        profile_row = ttk.Frame(dev_box)
        profile_row.grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Label(profile_row, text="性能档位:").pack(side="left", padx=(0, 8))
        self.profile_combo = ttk.Combobox(
            profile_row,
            textvariable=self._profile_var,
            values=tuple(_PROFILE_LABELS[level] for level in PROFILE_LEVELS),
            state="readonly",
            width=6,
            font=_FONT,
        )
        self.profile_combo.pack(side="left")
        self.profile_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_profile_change())
        ttk.Label(profile_row, text="翻译模型:").pack(side="left", padx=(16, 6))
        self.model_combo = ttk.Combobox(
            profile_row,
            textvariable=self._model_var,
            values=(_AUTO_MODEL_LABEL,),
            state="readonly",
            width=34,
            font=_FONT,
        )
        self.model_combo.pack(side="left")
        self.model_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_model_change())
        self.model_refresh_btn = ttk.Button(
            profile_row, text="刷新模型", command=lambda: self._refresh_models()
        )
        self.model_refresh_btn.pack(side="left", padx=(6, 0))
        ttk.Label(
            dev_box, textvariable=self._profile_hint_var, foreground="#666666"
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(4, 0))

        # 音源：系统声音采集选带"[系统声音回环]"的项（WASAPI loopback），或"立体声混音"
        ttk.Label(
            dev_box,
            text="提示：若要听“电脑播放的声音”（如网页日语视频），在“日语输入设备”里选择带\n"
            "“[系统声音回环]”的项（直接录系统正在播放的声音）；也可启用/选择“立体声混音”。",
            foreground="#666666",
            justify="left",
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=(6, 0))

        self.buttons_row = ttk.Frame(outer)
        self.buttons_row.pack(fill="x", pady=(10, 6))

        self.tts_check = ttk.Checkbutton(
            self.buttons_row, text="合成语音 (TTS)", variable=self._tts_var, command=self._on_tts_toggle
        )
        self.tts_check.pack(side="left")
        self.play_zh_check = ttk.Checkbutton(
            self.buttons_row, text="播报中文", variable=self._play_zh_var, command=self._on_playback_toggle
        )
        self.play_zh_check.pack(side="left", padx=(12, 0))
        self.play_ja_check = ttk.Checkbutton(
            self.buttons_row, text="播报日语", variable=self._play_ja_var, command=self._on_playback_toggle
        )
        self.play_ja_check.pack(side="left", padx=(8, 0))
        ttk.Label(self.buttons_row, text="播报音色:", font=_FONT).pack(side="left", padx=(12, 4))
        self.voice_combo = ttk.Combobox(
            self.buttons_row,
            textvariable=self._voice_var,
            values=tuple(_GENDER_LABELS.values()),
            state="readonly",
            width=5,
            font=_FONT,
        )
        self.voice_combo.pack(side="left")
        self.sub_check = ttk.Checkbutton(
            self.buttons_row, text="桌面字幕", variable=self._sub_var, command=self._toggle_subtitle
        )
        self.sub_check.pack(side="left", padx=(12, 0))

        self.save_btn = ttk.Button(self.buttons_row, text="保存为默认", command=self._on_save)
        self.save_btn.pack(side="right")
        self.refresh_btn = ttk.Button(self.buttons_row, text="刷新设备", command=self._refresh_devices)
        self.refresh_btn.pack(side="right", padx=(0, 6))
        self.open_btn = ttk.Button(self.buttons_row, text="打开录音…", command=self._on_open_recordings)
        self.open_btn.pack(side="right", padx=(0, 6))

        # ---- 开始/停止 ----
        ctrl_row = ttk.Frame(outer)
        ctrl_row.pack(fill="x", pady=(0, 6))
        self.start_btn = ttk.Button(ctrl_row, text="▶ 开始", command=self._on_start)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(ctrl_row, text="■ 停止", command=self._on_stop, state="disabled")
        self.stop_btn.pack(side="left", padx=(8, 0))
        self.record_check = ttk.Checkbutton(ctrl_row, text="录音并保存", variable=self._rec_var)
        self.record_check.pack(side="left", padx=(16, 0))
        ttk.Label(
            ctrl_row, textvariable=self._status_var, foreground="#0a5", font=_FONT_STATE
        ).pack(side="left", padx=(16, 0))

        # ---- 实时状态指示（识别 / 翻译 / 合成 / 播报）----
        phase_box = ttk.LabelFrame(outer, text="实时状态", padding=(10, 4))
        phase_box.pack(fill="x", pady=(0, 6))
        try:
            phase_bg = style.lookup("TFrame", "background") or "#f0f0f0"
        except tk.TclError:  # pragma: no cover - 主题不支持时用默认色
            phase_bg = "#f0f0f0"
        for direction in (DIR_ZH, DIR_JA):
            icon = ActivityIcon(phase_box, bg=phase_bg)
            icon.pack(side="left", padx=(0, 2))
            lbl = ttk.Label(phase_box, text="", font=_FONT_STATE, foreground="#888888")
            lbl.pack(side="left", padx=(0, 24))
            self._phase_labels[direction] = lbl
            self._activity[direction] = icon

        # ---- 输出记录 ----
        log_box = ttk.LabelFrame(outer, text="实时记录（原文 / 译文 / 错误）", padding=6)
        log_box.pack(fill="both", expand=True)
        self.text = tk.Text(
            log_box, wrap="word", font=_FONT, state="disabled", relief="flat",
            background="#fbfbfb", foreground="#222222",
        )
        scroll = ttk.Scrollbar(log_box, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        self.text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        self.text.tag_configure("time", foreground="#999999")
        self.text.tag_configure("zh", foreground="#0b5cad")
        self.text.tag_configure("ja", foreground="#8a4b08")
        self.text.tag_configure("asr", foreground="#333333")
        self.text.tag_configure("mt", foreground="#111111", font=_FONT_BOLD)
        self.text.tag_configure("error", foreground="#c00000")
        self.text.tag_configure("info", foreground="#666666")

    # ------------------------------------------------------------------ 设备列表
    def _refresh_devices(self, initial: bool = False) -> None:
        try:
            self._devices_in = list_input_devices()
            self._devices_out = list_output_devices()
        except Exception as exc:  # pragma: no cover - 驱动异常时提示
            messagebox.showerror("设备枚举失败", str(exc))
            return

        in_values = [DEFAULT_LABEL] + [d.label for d in self._devices_in]
        out_values = [DEFAULT_LABEL] + [d.label for d in self._devices_out]
        self.zh_combo["values"] = in_values
        self.ja_combo["values"] = in_values
        self.out_combo["values"] = out_values

        if initial:
            self._select_spec(self.zh_combo, self._zh_var, self.cfg.audio.zh_input, self._devices_in)
            self._select_spec(self.ja_combo, self._ja_var, self.cfg.audio.ja_input, self._devices_in)
            self._select_spec(self.out_combo, self._out_var, self.cfg.audio.output, self._devices_out)
        else:
            for combo, var in (
                (self.zh_combo, self._zh_var),
                (self.ja_combo, self._ja_var),
                (self.out_combo, self._out_var),
            ):
                if var.get() not in combo["values"]:
                    var.set(DEFAULT_LABEL)
        # 顺便刷新“翻译模型”下拉框（Ollama 里新下载的模型会出现在这里）
        self._refresh_models(initial=initial)

    @staticmethod
    def _select_spec(combo: ttk.Combobox, var: tk.StringVar, spec: str, devices: list[DeviceInfo]) -> None:
        """按配置里的 spec 在下拉框中选中对应设备；找不到时用系统默认。"""
        values = list(combo["values"])
        if not spec:
            var.set(DEFAULT_LABEL)
            return
        for i, dev in enumerate(devices):
            value = values[i + 1]
            if device_spec(dev).casefold() == spec.casefold() or value.casefold() == spec.casefold():
                var.set(value)
                return
        # 兼容只写了名称子串的旧配置
        needle = spec.partition("@")[0].strip().casefold()
        for i, dev in enumerate(devices):
            if needle and needle in dev.name.casefold():
                var.set(values[i + 1])
                return
        var.set(DEFAULT_LABEL)

    @staticmethod
    def _spec_of(combo: ttk.Combobox, devices: list[DeviceInfo], label: str) -> str:
        """下拉框当前文本 -> 配置 spec（空串表示系统默认）。"""
        if label == DEFAULT_LABEL:
            return ""
        values = list(combo["values"])
        try:
            idx = values.index(label)
        except ValueError:
            return ""
        if 0 < idx <= len(devices):
            return device_spec(devices[idx - 1])
        return ""

    def _selected_specs(self) -> tuple[str, str, str]:
        return (
            self._spec_of(self.zh_combo, self._devices_in, self._zh_var.get()),
            self._spec_of(self.ja_combo, self._devices_in, self._ja_var.get()),
            self._spec_of(self.out_combo, self._devices_out, self._out_var.get()),
        )

    # ------------------------------------------------------------------ 方向模式
    def _active_directions(self) -> tuple[str, ...]:
        return active_directions(self._mode_var.get())

    def _on_mode_change(self) -> None:
        self._apply_mode()

    def _apply_mode(self) -> None:
        """方向切换：改标签、启用/禁用对应设备框，并同步字幕窗显示的方向。"""
        mode = self._mode_var.get()
        if mode == "zh2ja":
            self.zh_label.configure(text="中文麦克风（我说中文）:")
            self.ja_label.configure(text="日语输入设备（本模式不使用）:")
        elif mode == "ja2zh":
            self.zh_label.configure(text="中文麦克风（本模式不使用）:")
            self.ja_label.configure(text="日语输入设备（对方声音/视频音频）:")
        else:
            self.zh_label.configure(text="中文说话人麦克风:")
            self.ja_label.configure(text="日语输入设备（说话人/网页视频）:")
        self._apply_controls(running=self._interp is not None)
        active = self._active_directions()
        for direction in list(self._last_cues):
            if direction not in active:
                self._last_cues.pop(direction)
        for direction in list(self._interim):
            if direction not in active:
                self._interim.pop(direction)
        if self._sub_win is not None:
            self._sub_win.set_directions(active)
        for direction in (DIR_ZH, DIR_JA):
            self._phase_labels[direction].pack_forget()
            self._activity[direction].pack_forget()
        for direction in (DIR_ZH, DIR_JA):
            if direction in active:
                self._activity[direction].pack(side="left", padx=(0, 2))
                self._phase_labels[direction].pack(side="left", padx=(0, 24))
                self._render_phase(direction)
            else:
                self._phase[direction] = _PHASE_IDLE
                self._activity[direction].set_mode("off")

    # ------------------------------------------------------------------ 实时状态标记
    def _set_phase(self, direction: str, phase: str) -> None:
        """更新某方向的实时阶段（监听 / AI 识别 / 翻译 / 合成 / 播报），并同步到字幕窗。"""
        if direction not in self._phase_labels:
            return
        self._phase[direction] = phase
        self._render_phase(direction)
        if self._sub_win is not None:
            self._sub_win.set_phase(direction, phase, bright=self._blink_on)

    def _set_active_phase(self, phase: str) -> None:
        for direction in self._active_directions():
            self._set_phase(direction, phase)

    def _render_phase(self, direction: str) -> None:
        phase = self._phase.get(direction, _PHASE_IDLE)
        text, color, blink = _PHASE_MAIN.get(phase, _PHASE_MAIN[_PHASE_IDLE])
        activity = self._activity.get(direction)
        if activity is not None:
            activity.set_mode(_icon_mode_for_phase(phase), color)
        if blink and not self._blink_on:
            color = _PHASE_MAIN_DIM
        self._phase_labels[direction].configure(
            text=f"{_DIR_LABEL[direction]}：{text}", foreground=color
        )

    def _blink_tick(self) -> None:
        """进行中的阶段（启动/识别/翻译/合成/播报）文字颜色错动闪烁，提醒用户当前在忙。"""
        self._blink_on = not self._blink_on
        for direction in (DIR_ZH, DIR_JA):
            phase = self._phase.get(direction, _PHASE_IDLE)
            text, _color, blink = _PHASE_MAIN.get(phase, _PHASE_MAIN[_PHASE_IDLE])
            if not blink:
                continue
            self._render_phase(direction)
            if self._sub_win is not None:
                self._sub_win.set_phase(direction, phase, bright=self._blink_on)
        self.root.after(_BLINK_MS, self._blink_tick)

    # ------------------------------------------------------------------ 控件状态
    def _apply_controls(self, running: bool) -> None:
        idle = not running and not self._busy
        dirs = self._active_directions()
        self.zh_combo.configure(state="readonly" if idle and DIR_ZH in dirs else "disabled")
        self.ja_combo.configure(state="readonly" if idle and DIR_JA in dirs else "disabled")
        self.out_combo.configure(state="readonly" if idle else "disabled")
        for rb in self._mode_buttons:
            rb.configure(state="normal" if idle else "disabled")
        for widget in (self.refresh_btn, self.save_btn, self.open_btn):
            widget.configure(state="normal" if idle else "disabled")
        # 三个语音复选框运行中也可随时切换（实时生效），只在启动/停止过程中禁用
        editable = not self._busy
        self.tts_check.configure(state="normal" if editable else "disabled")
        # “播报中文”只对“日→中”方向有意义，“播报日语”只对“中→日”方向有意义；TTS 关掉时都禁用
        tts_on = editable and self._tts_var.get()
        self.play_zh_check.configure(state="normal" if tts_on and DIR_JA in dirs else "disabled")
        self.play_ja_check.configure(state="normal" if tts_on and DIR_ZH in dirs else "disabled")
        # “录音并保存”只决定下一次点“开始”时是否建会话目录，随时都可以勾选/取消
        self.record_check.configure(state="normal")
        self.voice_combo.configure(
            state="readonly" if idle and self._tts_var.get() else "disabled"
        )
        self.profile_combo.configure(state="readonly" if idle else "disabled")
        self.model_combo.configure(state="readonly" if idle else "disabled")
        self.model_refresh_btn.configure(state="normal" if idle else "disabled")
        self.start_btn.configure(state="normal" if idle else "disabled")
        self.stop_btn.configure(state="normal" if running and not self._busy else "disabled")

    def _on_tts_toggle(self) -> None:
        self.voice_combo.configure(
            state="readonly" if self._tts_var.get() and self._interp is None else "disabled"
        )
        if self._interp is not None:
            enabled = bool(self._tts_var.get())
            try:
                self._interp.set_tts_enabled(enabled)
            except Exception as exc:
                logger.exception("切换 TTS 失败")
                self._tts_var.set(not enabled)
                messagebox.showerror("切换语音失败", str(exc))
            else:
                self.append_log(f"语音播报已{'开启' if enabled else '关闭'}", "info")
        self._apply_controls(running=self._interp is not None)

    def _on_playback_toggle(self) -> None:
        if self._interp is not None:
            self._interp.set_direction_playback(
                zh=bool(self._play_zh_var.get()), ja=bool(self._play_ja_var.get())
            )
            self.append_log(
                f"播报已切换：中文 {'开' if self._play_zh_var.get() else '关'}，"
                f"日语 {'开' if self._play_ja_var.get() else '关'}",
                "info",
            )
        self._apply_controls(running=self._interp is not None)

    # ------------------------------------------------------------------ 性能档位
    def _selected_profile(self) -> str:
        return _PROFILE_BY_LABEL.get(self._profile_var.get(), "high")

    def _on_profile_change(self) -> None:
        self._sync_model_values()
        self._update_profile_hint()

    def _update_profile_hint(self) -> None:
        preset = PROFILES[self._selected_profile()]
        model = self._effective_model()
        size = self._model_size_text(model) or (
            preset.ollama_model_size if model == preset.ollama_model else ""
        )
        size_text = f"（约 {size}）" if size else ""
        self._profile_hint_var.set(
            f"{preset.hint}；中文识别 {preset.capswriter_model_type}，"
            f"翻译 {model}{size_text}，"
            f"逐字草稿 {'开' if preset.interim else '关'}"
        )

    # ------------------------------------------------------------------ 翻译模型
    def _refresh_models(self, initial: bool = False) -> None:
        """重新向 Ollama 查询已安装模型，并刷新“翻译模型”下拉框。"""
        models = ollama_models(self.cfg.mt.ollama)
        self._ollama_models = models
        if models is None and initial:
            self.append_log(
                "未能连接 Ollama（127.0.0.1:11434），翻译模型下拉框只显示档位默认模型",
                "error",
            )
        labels = self._sync_model_values()
        if self._model_var.get() not in labels:
            override = self.cfg.mt_model.strip()
            self._model_var.set(
                self._label_for_model(labels, override) if override else _AUTO_MODEL_LABEL
            )
        self._update_profile_hint()

    def _sync_model_values(self) -> list[str]:
        """按“跟随档位 + 已安装模型（按体积升序）+ 当前所选模型”重建下拉框选项。"""
        values: list[str] = [_AUTO_MODEL_LABEL]
        labels: dict[str, str] = {}
        current_override = self._selected_model_override()
        for name, size in self._ollama_models or []:
            short = _model_short_name(name)
            if short in labels.values():
                continue
            size_text = _fmt_model_size(size)
            label = f"{short}（{size_text}）" if size_text else short
            labels[label] = short
            values.append(label)
        # 正在使用的模型即使尚未下载也列出来，方便用户看清当前选的是什么
        for model in (current_override, self._effective_model()):
            if not model:
                continue
            if model not in labels.values():
                label = f"{model}（未下载）"
                labels[label] = model
                values.append(label)
        self._model_labels = labels
        self.model_combo["values"] = values
        return values

    @staticmethod
    def _label_for_model(labels: list[str] | dict[str, str], model: str) -> str:
        items = labels.items() if isinstance(labels, dict) else []
        for label, name in items:
            if name == model:
                return label
        for label in (labels if isinstance(labels, list) else []):
            if label.startswith(model + "（"):
                return label
        return _AUTO_MODEL_LABEL

    def _selected_model_override(self) -> str:
        """下拉框选中的模型名；选“跟随档位（自动）”时返回空串。"""
        label = self._model_var.get()
        if label == _AUTO_MODEL_LABEL:
            return ""
        return self._model_labels.get(label, "")

    def _effective_model(self) -> str:
        """当前实际会使用的翻译模型：手动选择优先，否则用性能档位预设。"""
        return self._selected_model_override() or PROFILES[self._selected_profile()].ollama_model

    def _model_size_text(self, model: str) -> str:
        for name, size in self._ollama_models or []:
            if _model_short_name(name) == model:
                return _fmt_model_size(size)
        return ""

    def _on_model_change(self) -> None:
        self._sync_model_values()
        self._update_profile_hint()

    def _selected_gender(self) -> str:
        label = self._voice_var.get()
        for value, text in _GENDER_LABELS.items():
            if text == label:
                return value
        return "female"

    # ------------------------------------------------------------------ 记录区
    def append_log(self, text: str, tag: str = "info") -> None:
        self.text.configure(state="normal")
        self.text.insert("end", time.strftime("[%H:%M:%S] "), ("time",))
        self.text.insert("end", text + "\n", (tag,))
        self.text.see("end")
        self.text.configure(state="disabled")

    def _push(self, item: tuple) -> None:
        self._events.put(item)

    def _poll_events(self) -> None:
        try:
            while True:
                item = self._events.get_nowait()
                kind = item[0]
                if kind == "event":
                    self._show_event(item[1])
                elif kind == "log":
                    self.append_log(item[1], item[2])
                elif kind == "status":
                    self._status_var.set(item[1])
                elif kind == "started":
                    self._busy = False
                    self._begin_session()
                    self._apply_controls(running=True)
                    self._set_active_phase(PHASE_LISTENING)
                elif kind in ("stopped", "dead"):
                    self._finish_track()
                    self._interp = None
                    self._launcher = None
                    self._busy = False
                    self._want_stop = False
                    self._set_active_phase(_PHASE_IDLE)
                    if kind == "dead":
                        self._status_var.set("已中断")
                        self.append_log("管线线程已全部退出，请检查上方错误。", "error")
                    else:
                        self._status_var.set("未启动")
                    self._apply_controls(running=False)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_events)

    def _show_event(self, ev: Event) -> None:
        if ev.kind == "state":
            self._set_phase(ev.direction, ev.text)
            return
        if ev.kind == "interim":
            self._show_interim(ev)
            return
        label = _DIR_LABEL.get(ev.direction, ev.direction)
        tag = "zh" if ev.direction == DIR_ZH else "ja"
        if ev.kind == "asr":
            self._interim.pop(ev.direction, None)
            self.append_log(f"[{label}] 原文: {ev.text}", "asr")
        elif ev.kind == "mt":
            self._interim.pop(ev.direction, None)
            self.append_log(f"[{label}] 译文: {ev.text}", "mt")
        elif ev.kind == "error":
            self.append_log(f"[{label}] 错误: {ev.text}", "error")
        else:
            self.append_log(f"[{label}] {ev.text}", tag)
        self._update_subtitle(ev)

    def _show_interim(self, ev: Event) -> None:
        """像豆包语音输入那样边说边出字：临时原文用灰字显示在字幕窗（不进记录区/SRT）。"""
        direction = ev.direction
        text = ev.text.strip()
        if text:
            self._interim[direction] = text
        else:
            self._interim.pop(direction, None)
        sub = self._sub_win
        if sub is None:
            return
        if text:
            sub.show(direction, text, "", partial=True)
        else:
            cue = self._last_cues.get(direction)
            if cue is not None:
                sub.show(direction, cue.original, cue.translation)
            else:
                sub.show(direction, "", "")

    # ------------------------------------------------------------------ 字幕
    def _toggle_subtitle(self) -> None:
        if self._sub_win is not None and self._sub_win.closed:
            self._sub_win = None
        if self._sub_var.get():
            if self._sub_win is None:
                active = self._active_directions()
                self._sub_win = SubtitleWindow(
                    self.root, on_close=self._on_subtitle_closed, directions=active
                )
                for direction, cue in self._last_cues.items():
                    if direction in active:
                        self._sub_win.show(direction, cue.original, cue.translation)
                for direction, draft in self._interim.items():
                    if direction in active:
                        self._sub_win.show(direction, draft, "", partial=True)
                for direction in active:
                    self._sub_win.set_phase(
                        direction, self._phase.get(direction, _PHASE_IDLE), bright=self._blink_on
                    )
            self._sub_win.lift()
        elif self._sub_win is not None:
            self._sub_win.close()
            self._sub_win = None

    def _on_subtitle_closed(self) -> None:
        """用户在字幕窗右键“关闭字幕窗”时同步取消勾选。"""
        self._sub_win = None
        try:
            self._sub_var.set(False)
        except tk.TclError:  # pragma: no cover - 主窗口已销毁
            pass

    def _update_subtitle(self, ev: Event) -> None:
        track = self._track
        cue: Cue | None = None
        if track is not None:
            if ev.kind == "asr":
                track.on_asr(ev.direction, ev.text)
                cue = track.current(ev.direction)
            elif ev.kind == "mt":
                cue = track.on_mt(ev.direction, ev.text)
            elif ev.kind == "error":
                track.on_error(ev.direction)
                return
        elif ev.kind in ("asr", "mt"):
            # 字幕文件不可用（没开 track）时仍要更新字幕窗显示
            prev = self._last_cues.get(ev.direction)
            if ev.kind == "asr":
                cue = Cue(original=ev.text.strip(), direction=ev.direction)
            else:
                cue = Cue(
                    original=prev.original if prev is not None else "",
                    translation=ev.text.strip(),
                    direction=ev.direction,
                )
        if cue is not None:
            self._last_cues[ev.direction] = cue
            if self._sub_win is not None:
                self._sub_win.show(ev.direction, cue.original, cue.translation)

    def _begin_session(self) -> None:
        """管线已启动：新建 SubtitleTrack（时间轴与录音 WAV 对齐）。"""
        self._last_cues.clear()
        self._interim.clear()
        if self._sub_win is not None:
            self._sub_win.clear()
        path = self._pending_sub_path
        self._pending_sub_path = None
        if path is None:
            return
        interp = self._interp
        t0 = interp.session_t0 if interp is not None else None
        try:
            self._track = SubtitleTrack(path, t0=t0)
            if self._session_dir is not None:
                self.append_log(f"会话目录: {self._session_dir}", "info")
            else:
                self.append_log(f"字幕文件: {path}", "info")
        except Exception as exc:
            logger.exception("创建字幕文件失败")
            self._track = None
            self.append_log(f"字幕文件创建失败（不影响同传）: {exc}", "error")

    def _finish_track(self) -> None:
        track, self._track = self._track, None
        if track is not None:
            try:
                track.close()
            except Exception:  # pragma: no cover
                logger.exception("字幕文件收尾失败")
        self._save_session(track)

    def _save_session(self, track: SubtitleTrack | None) -> None:
        """录音开启时：把 session.json / transcript.txt 写到会话目录（WAV 已由管线写入）。"""
        session_dir, self._session_dir = self._session_dir, None
        meta, self._session_meta = self._session_meta, None
        if session_dir is None:
            return
        interp = self._interp
        if interp is not None:
            try:
                # 正常停止时已收尾过；管线线程异常退出的 "dead" 分支在这里补一次关闭，确保 WAV 写完
                interp.stop()
            except Exception:  # pragma: no cover - 收尾失败不影响保存文字
                logger.exception("收尾录音失败")
        cues = list(track.cues) if track is not None else []
        audio_files = list(interp.recorded_files) if interp is not None else []
        duration = interp.recording_duration if interp is not None else 0.0
        try:
            save_session(
                session_dir,
                created=(meta or {}).get("created"),
                direction=(meta or {}).get("direction", ""),
                profile=(meta or {}).get("profile", ""),
                sample_rate=(meta or {}).get("sample_rate", 16000),
                duration=duration,
                audio_files=audio_files,
                cues=cues,
            )
        except Exception as exc:  # pragma: no cover - 保存失败只提示
            logger.exception("保存会话失败")
            self.append_log(f"保存会话信息失败: {exc}", "error")
            return
        self.append_log(
            f"已保存会话: {session_dir}（{len(cues)} 条字幕，录音 {duration:.1f} 秒）", "info"
        )

    # ------------------------------------------------------------------ 动作
    def _on_save(self) -> None:
        zh, ja, out = self._selected_specs()
        mode = self._mode_var.get()
        gender = self._selected_gender()
        profile = self._selected_profile()
        model_override = self._selected_model_override()
        try:
            save_audio_settings(self.cfg_path, {"zh_input": zh, "ja_input": ja, "output": out})
            save_general_settings(
                self.cfg_path,
                {"direction": mode, "profile": profile, "mt_model": model_override},
            )
            save_config_settings(
                self.cfg_path,
                "tts",
                {
                    "zh_gender": gender,
                    "ja_gender": gender,
                    "play_zh": bool(self._play_zh_var.get()),
                    "play_ja": bool(self._play_ja_var.get()),
                },
            )
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))
            return
        self.cfg.audio.zh_input, self.cfg.audio.ja_input, self.cfg.audio.output = zh, ja, out
        self.cfg.direction = mode
        self.cfg.mt_model = model_override
        self.cfg.tts.zh_gender = gender
        self.cfg.tts.ja_gender = gender
        self.cfg.tts.play_zh = bool(self._play_zh_var.get())
        self.cfg.tts.play_ja = bool(self._play_ja_var.get())
        apply_profile(self.cfg, profile)
        model_text = model_override or f"{PROFILES[profile].ollama_model}（跟随档位）"
        self.append_log(
            f"已保存（方向: {_MODE_LABELS.get(mode, mode)}，性能档位: {PROFILES[profile].label}，"
            f"翻译模型: {model_text}，设备设置，播报音色: {_GENDER_LABELS.get(gender, gender)}，"
            f"播报中文: {'开' if self._play_zh_var.get() else '关'}，"
            f"播报日语: {'开' if self._play_ja_var.get() else '关'}）"
            f"到 {self.cfg_path.name}",
            "info",
        )

    def _on_start(self) -> None:
        if self._interp is not None or self._busy:
            return
        try:
            cfg = load_config(self.cfg_path)
        except Exception as exc:
            messagebox.showerror("配置错误", str(exc))
            return
        profile = self._selected_profile()
        cfg.mt_model = self._selected_model_override()
        apply_profile(cfg, profile)
        zh, ja, out = self._selected_specs()
        cfg.audio.zh_input, cfg.audio.ja_input, cfg.audio.output = zh, ja, out
        cfg.direction = self._mode_var.get()
        gender = self._selected_gender()
        cfg.tts.zh_gender = gender
        cfg.tts.ja_gender = gender
        cfg.tts.play_zh = bool(self._play_zh_var.get())
        cfg.tts.play_ja = bool(self._play_ja_var.get())
        if not self._tts_var.get():
            # 保留 engine（kokoro）以便运行中勾回“合成语音”时就地加载；这里只是不启动播报
            cfg.tts.playback = False
        else:
            # 总播放开关：当前方向里两个播报开关都关时，连 TTS/播放器都不用启动
            active = active_directions(cfg.direction)
            play_zh = cfg.tts.play_zh if DIR_JA in active else False
            play_ja = cfg.tts.play_ja if DIR_ZH in active else False
            cfg.tts.play_zh = play_zh
            cfg.tts.play_ja = play_ja
            # 运行中可能重新勾上“播报中文/日语”：只要“合成语音”开着就先加载好 TTS 和播放器
            cfg.tts.playback = True

        # 当前选择的 Ollama 翻译模型还没装：先问一下，同意后由后台线程自动下载
        auto_pull = False
        if cfg.mt.engine.strip().lower() == "ollama" and ollama_model_ready(cfg.mt.ollama) is False:
            preset = PROFILES[profile]
            size = self._model_size_text(cfg.mt.ollama.model) or (
                preset.ollama_model_size if cfg.mt.ollama.model == preset.ollama_model else ""
            )
            size_text = f"（约 {size}）" if size else ""
            source = "手动选择的" if cfg.mt_model else f"性能档位“{preset.label}”需要的"
            chosen = messagebox.askyesno(
                "缺少翻译模型",
                f"{source} Ollama 模型 {cfg.mt.ollama.model}{size_text}，"
                "本机尚未安装。\n\n是否现在自动下载？（下载期间会在下方记录区显示进度）",
            )
            if not chosen:
                self.append_log(
                    f"已取消启动：缺少 Ollama 翻译模型 {cfg.mt.ollama.model}", "error"
                )
                return
            auto_pull = True

        self._busy = True
        self._want_stop = False
        self._apply_controls(running=False)
        self._status_var.set("正在启动…")
        self._set_active_phase(_PHASE_STARTING)
        self.append_log(
            f"—— 开始启动（方向: {_MODE_LABELS.get(cfg.direction, cfg.direction)}，"
            f"性能档位: {PROFILES[profile].label}，"
            f"翻译模型: {cfg.mt.ollama.model}；"
            "首次需预热翻译模型，可能要 1~2 分钟）——",
            "info",
        )

        # 每次运行新建一个会话目录（录音开启时：录音 WAV + 字幕 + 翻译文字都放进去）；
        # 关闭“录音并保存”时退回旧行为：只写 logs/subtitles/subtitle_<时间>.srt
        self._finish_track()
        log_dir = cfg.resolve(cfg.log_dir)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        session_dir: Path | None = None
        if self._rec_var.get():
            try:
                session_dir = log_dir / SESSIONS_DIR / stamp
                session_dir.mkdir(parents=True, exist_ok=True)
            except Exception as exc:
                logger.exception("创建会话目录失败")
                self.append_log(f"创建会话目录失败（改为只存字幕，不录音）: {exc}", "error")
                session_dir = None
        if session_dir is not None:
            sub_path = session_dir / SUBTITLE_FILE
        else:
            sub_path = log_dir / "subtitles" / f"subtitle_{stamp}.srt"
        self._pending_sub_path = sub_path
        self._session_dir = session_dir
        self._session_meta = {
            "created": time.time(),
            "direction": cfg.direction,
            "profile": cfg.profile,
            "sample_rate": cfg.sample_rate,
        }

        threading.Thread(
            target=self._start_worker, args=(cfg, auto_pull, session_dir), daemon=True
        ).start()

    def _start_worker(
        self, cfg: AppConfig, auto_pull: bool = False, record_dir: Path | None = None
    ) -> None:
        if auto_pull and cfg.mt.engine.strip().lower() == "ollama":
            self._push(("log", f"未检测到模型 {cfg.mt.ollama.model}，开始下载（ollama pull）…", "info"))
            try:
                pull_ollama_model(
                    cfg.mt.ollama,
                    on_progress=lambda text: self._push(("log", text, "info")),
                )
            except Exception as exc:
                logger.exception("下载 Ollama 模型失败")
                self._push(("log", f"下载模型失败: {exc}", "error"))
                self._push(("stopped",))
                return

        # 只有中文方向（CapsWriter）才需要 CapsWriter 服务端；ja2zh 模式直接跳过
        launcher: CapsWriterServerLauncher | None = None
        if DIR_ZH in active_directions(cfg.direction):
            launcher = CapsWriterServerLauncher(cfg.capswriter, cfg.resolve(cfg.log_dir))
            try:
                self._push(("status", "启动 CapsWriter 服务端…"))
                launcher.ensure_running()
            except Exception as exc:
                logger.exception("CapsWriter 服务端启动失败")
                self._push(("log", f"CapsWriter 服务端启动失败: {exc}", "error"))
                self._push(("stopped",))
                return

        interp = Interpreter(
            cfg, on_event=lambda ev: self._push(("event", ev)), record_dir=record_dir
        )
        try:
            interp.start()
        except Exception as exc:
            logger.exception("管线启动失败")
            self._push(("log", f"启动失败: {exc}", "error"))
            if launcher is not None:
                launcher.stop_if_started()
            self._push(("stopped",))
            return

        self._interp = interp
        self._launcher = launcher
        self._push(("status", "运行中"))
        self._push(("started",))
        threading.Thread(target=self._watch_worker, args=(interp,), daemon=True).start()

    def _watch_worker(self, interp: Interpreter) -> None:
        while interp.running:
            time.sleep(0.3)
        # 正常停止时 _poll_events 可能已处理过 "stopped"（清空 _interp 并复位 _want_stop），
        # 这里再确认一次仍是当前管线，避免正常停止被误报成“已中断”
        if not self._want_stop and self._interp is interp:
            self._push(("dead",))

    def _on_stop(self) -> None:
        interp = self._interp
        if interp is None or self._busy:
            return
        self._busy = True
        self._want_stop = True
        self._apply_controls(running=True)
        self._status_var.set("正在停止…")
        self._set_active_phase(_PHASE_STOPPING)
        threading.Thread(target=self._stop_worker, args=(interp, self._launcher), daemon=True).start()

    def _stop_worker(self, interp: Interpreter, launcher: CapsWriterServerLauncher | None) -> None:
        try:
            interp.stop()
        except Exception:  # pragma: no cover - 退出阶段异常只记录
            logger.exception("停止管线失败")
        finally:
            if launcher is not None:
                try:
                    launcher.stop_if_started()
                except Exception:  # pragma: no cover
                    logger.exception("停止 CapsWriter 失败")
            self._push(("log", "—— 已停止 ——", "info"))
            self._push(("stopped",))

    def _on_open_recordings(self) -> None:
        """打开历史录音窗口：列出 logs/sessions/ 下保存的录音与翻译文字，可重新播放。"""
        if self._interp is not None or self._busy:
            return
        try:
            log_dir = self.cfg.resolve(self.cfg.log_dir)
        except Exception:
            log_dir = ROOT / "logs"
        SessionBrowserWindow(self.root, log_dir, output_spec=self._selected_specs()[2])

    def _on_close(self) -> None:
        if self._sub_win is not None:
            self._sub_win.close()
            self._sub_win = None
        interp = self._interp
        if interp is not None and not self._busy:
            self._want_stop = True
            try:
                interp.stop()
            except Exception:  # pragma: no cover
                logger.exception("关闭时停止管线失败")
            if self._launcher is not None:
                try:
                    self._launcher.stop_if_started()
                except Exception:  # pragma: no cover
                    logger.exception("关闭时停止 CapsWriter 失败")
        # 管线停止后录音文件已写完，此时收尾字幕并保存会话（session.json / transcript.txt）
        self._finish_track()
        for icon in self._activity.values():
            icon.set_mode("off")
        if self._sub_win is not None:
            self._sub_win.stop_animation()
        self.root.destroy()


class SubtitleWindow:
    """桌面悬浮字幕：置顶、半透明、无边框；左键拖动，右键菜单，滚轮调字号。"""

    BG = "#141414"
    FG_ORIG = "#ffffff"
    FG_MT = "#ffe08a"
    FG_TAG = "#6fc3ff"
    FG_PARTIAL = "#9aa0a6"  # “边说边出字”草稿的灰字颜色

    def __init__(
        self,
        master: tk.Misc,
        font_size: int = 22,
        on_close: Callable[[], None] | None = None,
        directions: Iterable[str] | None = None,
    ) -> None:
        self._font_size = font_size
        self._on_close = on_close
        self._closed = False
        self._placed = False
        self._drag_off: tuple[int, int] | None = None
        wanted = set(directions) if directions is not None else {DIR_ZH, DIR_JA}
        self._visible: tuple[str, ...] = tuple(d for d in (DIR_ZH, DIR_JA) if d in wanted)
        if not self._visible:
            self._visible = (DIR_ZH,)

        top = tk.Toplevel(master)
        self._top = top
        top.withdraw()  # 先布局再显示，避免出现瞬间跳动
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.attributes("-alpha", 0.85)
        top.configure(bg=self.BG)

        self._frame = tk.Frame(top, bg=self.BG)
        self._frame.pack(fill="both", expand=True)
        self._frame.pack_propagate(False)
        self._frame.grid_propagate(False)
        self._frame.columnconfigure(0, weight=1)

        self._font_tag = tkfont.Font(family="Microsoft YaHei UI", size=10)
        self._font_orig = tkfont.Font(family="Microsoft YaHei UI", size=font_size)
        self._font_mt = tkfont.Font(family="Microsoft YaHei UI", size=font_size, weight="bold")

        self._orig: dict[str, tk.Label] = {}
        self._mt: dict[str, tk.Label] = {}
        self._phase_labels: dict[str, tk.Label] = {}
        self._activity: dict[str, ActivityIcon] = {}
        self._rows: dict[str, tuple[tk.Frame, tk.Label, tk.Label]] = {}
        widgets: list[tk.Misc] = [top, self._frame]
        for direction in (DIR_ZH, DIR_JA):
            head = tk.Frame(self._frame, bg=self.BG)
            tag = tk.Label(
                head, text=_DIR_LABEL[direction], bg=self.BG, fg=self.FG_TAG,
                font=self._font_tag, anchor="w",
            )
            tag.pack(side="left")
            icon = ActivityIcon(head, bg=self.BG)
            icon.pack(side="left", padx=(10, 0))
            phase = tk.Label(
                head, text="", bg=self.BG, fg=self.FG_TAG,
                font=self._font_tag, anchor="w",
            )
            phase.pack(side="left", padx=(4, 0))
            orig = tk.Label(
                self._frame, text="", bg=self.BG, fg=self.FG_ORIG,
                font=self._font_orig, anchor="w", justify="left",
            )
            mt = tk.Label(
                self._frame, text="", bg=self.BG, fg=self.FG_MT,
                font=self._font_mt, anchor="w", justify="left",
            )
            self._orig[direction] = orig
            self._mt[direction] = mt
            self._phase_labels[direction] = phase
            self._activity[direction] = icon
            self._rows[direction] = (head, orig, mt)
            widgets += [head, tag, icon, phase, orig, mt]
        self._arrange()

        for w in widgets:
            w.bind("<Button-1>", self._on_press)
            w.bind("<B1-Motion>", self._on_drag)
            w.bind("<ButtonRelease-1>", self._on_release)
            w.bind("<Button-3>", self._on_menu)
            w.bind("<MouseWheel>", self._on_wheel)

        self._menu = self._build_menu()
        self._layout()
        top.deiconify()
        self._placed = True

    @property
    def closed(self) -> bool:
        return self._closed

    # ------------------------------------------------------------------ 布局/外观
    def _arrange(self) -> None:
        """只摆放当前可见方向；隐藏方向的控件用 grid_remove。"""
        row = 0
        for direction in (DIR_ZH, DIR_JA):
            head, orig, mt = self._rows[direction]
            if direction not in self._visible:
                for w in (head, orig, mt):
                    w.grid_remove()
                continue
            head.grid(row=row, column=0, sticky="w", padx=14, pady=(4, 0))
            orig.grid(row=row + 1, column=0, sticky="ew", padx=14)
            mt.grid(row=row + 2, column=0, sticky="ew", padx=14)
            row += 3

    def set_directions(self, directions: Iterable[str]) -> None:
        """切换显示的方向（单个方向时只显示该方向的 原文上 / 译文下）。"""
        if self._closed:
            return
        wanted = set(directions)
        visible = tuple(d for d in (DIR_ZH, DIR_JA) if d in wanted) or (DIR_ZH,)
        if visible == self._visible:
            return
        self._visible = visible
        self._arrange()
        if self._placed:
            self._layout(self._top.winfo_x(), self._top.winfo_y())
        else:
            self._layout()

    def _layout(self, x: int | None = None, y: int | None = None) -> None:
        sw = self._top.winfo_screenwidth()
        sh = self._top.winfo_screenheight()
        width = max(480, int(sw * 0.9))
        blocks = max(1, len(self._visible))
        height = int(self._font_size * 4.3 * blocks + 58)
        if x is None or y is None:
            x = (sw - width) // 2
            y = sh - height - 80
        self._frame.configure(width=width, height=height)
        for lbl in (*self._orig.values(), *self._mt.values()):
            lbl.configure(wraplength=width - 40)
        self._top.geometry(f"{width}x{height}+{x}+{y}")

    def _build_menu(self) -> tk.Menu:
        menu = tk.Menu(self._top, tearoff=0)
        menu.add_command(label="字号 + （滚轮上）", command=lambda: self.set_font_size(self._font_size + 2))
        menu.add_command(label="字号 − （滚轮下）", command=lambda: self.set_font_size(self._font_size - 2))
        trans = tk.Menu(menu, tearoff=0)
        for alpha in (0.5, 0.7, 0.85, 1.0):
            trans.add_command(
                label=f"{int(alpha * 100)}%",
                command=lambda a=alpha: self._top.attributes("-alpha", a),
            )
        menu.add_cascade(label="透明度", menu=trans)
        menu.add_separator()
        menu.add_command(label="关闭字幕窗", command=self.close)
        return menu

    def set_font_size(self, size: int) -> None:
        size = max(12, min(48, size))
        if size == self._font_size or self._closed:
            return
        self._font_size = size
        self._font_orig.configure(size=size)
        self._font_mt.configure(size=size)
        self._layout(self._top.winfo_x(), self._top.winfo_y())

    # ------------------------------------------------------------------ 鼠标事件
    def _on_press(self, event: tk.Event) -> None:
        self._drag_off = (event.x_root - self._top.winfo_x(), event.y_root - self._top.winfo_y())

    def _on_drag(self, event: tk.Event) -> None:
        if self._drag_off is None:
            return
        dx, dy = self._drag_off
        self._top.geometry(f"+{event.x_root - dx}+{event.y_root - dy}")

    def _on_release(self, _event: tk.Event) -> None:
        self._drag_off = None

    def _on_menu(self, event: tk.Event) -> None:
        try:
            self._menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._menu.grab_release()

    def _on_wheel(self, event: tk.Event) -> None:
        if event.delta:
            self.set_font_size(self._font_size + (2 if event.delta > 0 else -2))

    # ------------------------------------------------------------------ 对外接口
    def show(
        self, direction: str, original: str, translation: str = "", partial: bool = False
    ) -> None:
        """显示一条字幕；partial=True 表示“边说边出字”的草稿（原文灰字）。"""
        if self._closed or direction not in self._orig:
            return
        self._orig[direction].configure(
            text=original, fg=self.FG_PARTIAL if partial else self.FG_ORIG
        )
        self._mt[direction].configure(text=translation)

    def clear(self) -> None:
        if self._closed:
            return
        for direction, lbl in self._orig.items():
            lbl.configure(text="", fg=self.FG_ORIG)
        for lbl in self._mt.values():
            lbl.configure(text="")

    def set_phase(self, direction: str, phase: str, bright: bool = True) -> None:
        """在方向标签旁显示实时阶段标记（监听 / AI 识别 / 翻译 / 合成 / 播报）和动态图标。"""
        if self._closed or direction not in self._phase_labels:
            return
        text, color = _PHASE_SUB.get(phase, _PHASE_SUB[_PHASE_IDLE])
        icon = self._activity.get(direction)
        if icon is not None:
            icon.set_mode(_icon_mode_for_phase(phase), color)
        if not bright:
            color = _PHASE_SUB_DIM
        self._phase_labels[direction].configure(text=text, fg=color)

    def lift(self) -> None:
        if not self._closed:
            self._top.lift()

    def stop_animation(self) -> None:
        """停掉图标动画（销毁前调用，避免残留 after 回调）。"""
        for icon in self._activity.values():
            icon.set_mode("off")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.stop_animation()
        try:
            self._top.destroy()
        except tk.TclError:
            pass
        if self._on_close is not None:
            self._on_close()


class SessionBrowserWindow:
    """历史录音：列出 logs/sessions/ 下的会话，播放录音并同步高亮翻译文字。"""

    def __init__(self, master: tk.Misc, log_dir: Path, output_spec: str = "") -> None:
        self.log_dir = Path(log_dir)
        self.output_spec = output_spec
        self._sessions: list[SessionInfo] = []
        self._loaded: Session | None = None
        self._cue_lines: list[tuple[int, int]] = []
        self._player: ReplayPlayer | None = None
        self._hl_key: tuple[int, ...] | None = None
        self._closed = False
        self._job: str | None = None

        top = tk.Toplevel(master)
        self._top = top
        top.title("历史录音（录音 + 翻译文字）")
        top.geometry("780x580")
        top.minsize(660, 480)
        top.protocol("WM_DELETE_WINDOW", self.close)
        top.bind("<Destroy>", self._on_destroy)

        outer = ttk.Frame(top, padding=10)
        outer.pack(fill="both", expand=True)

        list_box = ttk.LabelFrame(outer, text="会话列表（logs/sessions/，新的在上）", padding=6)
        list_box.pack(fill="x")
        columns = ("time", "direction", "cues", "duration", "audio")
        self.tree = ttk.Treeview(
            list_box, columns=columns, show="headings", height=6, selectmode="browse"
        )
        heads = {
            "time": ("时间", 150),
            "direction": ("方向", 110),
            "cues": ("字幕条数", 70),
            "duration": ("录音时长", 80),
            "audio": ("录音文件", 220),
        }
        for key in columns:
            title, width = heads[key]
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor="w", stretch=(key == "audio"))
        self.tree.pack(side="left", fill="x", expand=True)
        scroll = ttk.Scrollbar(list_box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._on_select())

        btns = ttk.Frame(outer)
        btns.pack(fill="x", pady=(6, 6))
        self.play_btn = ttk.Button(btns, text="▶ 播放", command=self._on_play, state="disabled")
        self.play_btn.pack(side="left")
        self.stop_btn = ttk.Button(btns, text="■ 停止", command=self._on_stop, state="disabled")
        self.stop_btn.pack(side="left", padx=(8, 0))
        try:
            btns_bg = ttk.Style(self._top).lookup("TFrame", "background") or "#f0f0f0"
        except tk.TclError:  # pragma: no cover - 主题不支持时用默认色
            btns_bg = "#f0f0f0"
        # 播放录音时显示“头像张嘴说话”的动画
        self.activity = ActivityIcon(btns, bg=btns_bg)
        self.activity.pack(side="left", padx=(12, 0))
        ttk.Label(btns, text="录音文件:").pack(side="left", padx=(16, 4))
        self.audio_var = tk.StringVar(value="")
        self.audio_combo = ttk.Combobox(
            btns, textvariable=self.audio_var, state="disabled", width=18, font=_FONT
        )
        self.audio_combo.pack(side="left")
        self.refresh_btn = ttk.Button(btns, text="刷新", command=self._reload)
        self.refresh_btn.pack(side="right")
        self.folder_btn = ttk.Button(btns, text="打开文件夹", command=self._on_open_folder)
        self.folder_btn.pack(side="right", padx=(0, 6))

        self.status_var = tk.StringVar(value="选择一个会话后点“播放”")
        ttk.Label(outer, textvariable=self.status_var, foreground="#555555").pack(
            anchor="w", pady=(0, 4)
        )

        text_box = ttk.LabelFrame(outer, text="翻译文字（播放时高亮当前句）", padding=6)
        text_box.pack(fill="both", expand=True)
        self.text = tk.Text(
            text_box, wrap="word", font=_FONT, state="disabled", relief="flat",
            background="#fbfbfb", foreground="#222222",
        )
        tscroll = ttk.Scrollbar(text_box, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=tscroll.set)
        self.text.pack(side="left", fill="both", expand=True)
        tscroll.pack(side="right", fill="y")
        self.text.tag_configure("time", foreground="#999999")
        self.text.tag_configure("zh", foreground="#0b5cad")
        self.text.tag_configure("ja", foreground="#8a4b08")
        self.text.tag_configure("orig", foreground="#333333")
        self.text.tag_configure("mt", foreground="#111111", font=_FONT_BOLD)
        self.text.tag_configure("cur", background="#fff3b0")

        self._reload()
        self._job = top.after(100, self._poll)


    # ------------------------------------------------------------------ 会话列表
    def _reload(self) -> None:
        self._on_stop()
        try:
            self._sessions = list_sessions(self.log_dir)
        except Exception:
            logger.exception("读取会话列表失败")
            self._sessions = []
        self.tree.delete(*self.tree.get_children())
        for i, info in enumerate(self._sessions):
            self.tree.insert(
                "",
                "end",
                iid=str(i),
                values=(
                    datetime.fromtimestamp(info.created).strftime("%Y-%m-%d %H:%M:%S"),
                    _SESSION_DIR_LABELS.get(info.direction, info.direction or "-"),
                    info.cue_count,
                    format_clock(info.duration),
                    "、".join(info.audio_files) if info.audio_files else "（无录音）",
                ),
            )
        if self._sessions:
            self.tree.selection_set("0")
            self._on_select()
        else:
            self._loaded = None
            self._render_cues(None)
            self.play_btn.configure(state="disabled")
            self.status_var.set(
                f"{self.log_dir / SESSIONS_DIR} 下还没有会话（勾选“录音并保存”并开始运行后生成）"
            )

    def _selected_info(self) -> SessionInfo | None:
        sel = self.tree.selection()
        if not sel:
            return None
        try:
            return self._sessions[int(sel[0])]
        except (ValueError, IndexError):
            return None

    def _on_select(self) -> None:
        info = self._selected_info()
        if info is None:
            return
        self._on_stop()
        try:
            session = load_session(info.directory)
        except Exception as exc:
            logger.exception("读取会话失败")
            self.status_var.set(f"读取会话失败: {exc}")
            return
        self._loaded = session
        self._hl_key = None
        files = list(session.info.audio_files)
        self.audio_combo["values"] = files
        if files:
            self.audio_var.set(files[0])
            self.audio_combo.configure(state="readonly" if len(files) > 1 else "disabled")
            self.play_btn.configure(state="normal")
        else:
            self.audio_var.set("")
            self.audio_combo.configure(state="disabled")
            self.play_btn.configure(state="disabled")
        self._render_cues(session)
        self.status_var.set(
            f"{len(session.cues)} 条字幕；录音文件: {'、'.join(files) if files else '无'}"
        )

    def _render_cues(self, session: Session | None) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self._cue_lines = []
        if session is None:
            self.text.configure(state="disabled")
            return
        for cue in session.cues:
            first = int(self.text.index("end-1c").split(".")[0])
            span = f"{format_clock(cue.start)} - {format_clock(cue.end)}"
            if cue.direction:
                span += f"  {_DIR_LABEL.get(cue.direction, cue.direction)}"
            self.text.insert("end", f"[{span}]\n", ("time",))
            if cue.original:
                self.text.insert("end", f"原文: {cue.original}\n", ("orig",))
            if cue.translation:
                tag = "zh" if cue.direction == DIR_ZH else "ja"
                self.text.insert("end", f"译文: {cue.translation}\n", ("mt", tag))
            self.text.insert("end", "\n")
            last = int(self.text.index("end-1c").split(".")[0])
            self._cue_lines.append((first, last))
        if not session.cues:
            self.text.insert("end", "（这个会话没有字幕文字）\n", ("time",))
        self.text.configure(state="disabled")


    # ------------------------------------------------------------------ 回放
    def _highlight(self, t: float) -> None:
        session = self._loaded
        if session is None:
            return
        current = cues_at(session.cues, t)
        key = tuple(current)
        if key == self._hl_key:
            return
        self._hl_key = key
        self.text.tag_remove("cur", "1.0", "end")
        seen = False
        for i in current:
            if 0 <= i < len(self._cue_lines):
                start, end = self._cue_lines[i]
                self.text.tag_add("cur", f"{start}.0", f"{end}.0")
                if not seen:
                    self.text.see(f"{start}.0")
                    seen = True

    def _on_play(self) -> None:
        session = self._loaded
        if session is None:
            return
        name = self.audio_var.get().strip()
        if not name:
            return
        path = session.info.directory / name
        if not path.exists():
            messagebox.showerror("找不到录音文件", str(path))
            return
        self._on_stop()
        player = ReplayPlayer(path, device_spec=self.output_spec)
        try:
            player.load()
        except Exception as exc:
            logger.exception("读取录音失败")
            messagebox.showerror("读取录音失败", f"{path}\n{exc}")
            return
        if player.duration <= 0:
            messagebox.showinfo("录音为空", f"{path.name} 里没有音频。")
            return
        self._player = player
        self._hl_key = None
        player.start()
        self.activity.set_mode("speak", "#c2185b")
        self.play_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.audio_combo.configure(state="disabled")
        self.status_var.set(f"播放中 00:00 / {format_clock(player.duration)}")

    def _on_stop(self) -> None:
        player, self._player = self._player, None
        if player is not None:
            player.stop()
        self.activity.set_mode("off")
        session = self._loaded
        files = list(session.info.audio_files) if session is not None else []
        self.play_btn.configure(state="normal" if files else "disabled")
        self.stop_btn.configure(state="disabled")
        self.audio_combo.configure(state="readonly" if len(files) > 1 else "disabled")

    def _poll(self) -> None:
        if self._closed:
            return
        player = self._player
        if player is not None:
            pos = player.position
            if player.playing:
                self._highlight(pos)
                self.status_var.set(
                    f"播放中 {format_clock(pos)} / {format_clock(player.duration)}"
                )
            else:
                self._highlight(player.duration)
                self._player = None
                self._on_stop()
                self.status_var.set(f"播放结束（{format_clock(player.duration)}）")
                self.text.tag_remove("cur", "1.0", "end")
        self._job = self._top.after(100, self._poll)

    def _on_open_folder(self) -> None:
        info = self._selected_info()
        target = info.directory if info is not None else self.log_dir / SESSIONS_DIR
        try:
            if not target.exists():
                self.log_dir.mkdir(parents=True, exist_ok=True)
                target = self.log_dir
            os.startfile(str(target))  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror("打开文件夹失败", str(exc))

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self._top:
            self._closed = True
            self.activity.set_mode("off")
            player, self._player = self._player, None
            if player is not None:
                player.stop()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.activity.set_mode("off")
        if self._job is not None:
            try:
                self._top.after_cancel(self._job)
            except tk.TclError:  # pragma: no cover
                pass
            self._job = None
        player, self._player = self._player, None
        if player is not None:
            player.stop()
        try:
            self._top.destroy()
        except tk.TclError:  # pragma: no cover
            pass


def run_gui(
    cfg_path: str | Path | None = None,
    no_tts: bool = False,
    no_playback: bool = False,
    direction: str | None = None,
    profile: str | None = None,
) -> int:
    root = tk.Tk()
    MainWindow(
        root, cfg_path=cfg_path, no_tts=no_tts, no_playback=no_playback,
        direction=direction, profile=profile,
    )
    root.mainloop()
    return 0

