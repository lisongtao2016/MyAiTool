# GSCY — 中文 ↔ 日语离线同声传译

在 Windows 桌面离线运行的双向同声传译：**中文说话 → 日语语音播报**，**日语说话 → 中文语音播报**。
全部模型本地推理，不依赖任何在线接口（可选 OpenAI 兼容翻译引擎）。

## 处理流程

```
中文麦克风 ──> Silero VAD 断句 ──> CapsWriter 服务端 (Qwen3-ASR / SenseVoice) ──┐
  └─(说话中)─> 本地 SenseVoice 草稿识别 ──> 字幕窗灰字“边说边出字”               ├─> Ollama 翻译 ──> TTS ──> 播报
日语麦克风 ──> Silero VAD 断句 ──> sherpa-onnx SenseVoice (language=ja) ────────┘
```

- **VAD**：sherpa-onnx 内置 Silero VAD，实时把连续音频切成一句一句。
- **中文 ASR**：CapsWriter-Offline v2.6 服务端（WebSocket `ws://127.0.0.1:6016`，JSON+base64 float32 16k 音频协议）。
  引擎由 `[capswriter].model_type` 选择：`qwen_asr`（Qwen3-ASR-1.7B，大模型 ASR，准确率最高，类豆包；本机 5080 实测每句约 0.2s，占显存约 1.6GB）、
  `sensevoice`（SenseVoice-Small，最快但准确率一般）、`fun_asr_nano`（折中）。识别结果若含繁体字会自动转成简体。
- **中文“边说边出字”**：说话过程中（VAD 还没断句）用本地 SenseVoice 每隔 `sensevoice.interim_interval` 秒识别一次当前这句话，
  把临时原文以**灰字**实时刷在字幕窗原文位置（“菜发。”→“菜放时间。”→“开饭时间早上9点至下午5点。”），
  VAD 断句后先清空草稿，再由 CapsWriter 正式结果替换为白字原文；草稿不写日志、不写 SRT。`[sensevoice].interim = false` 可关闭。
- **日语 ASR**：sherpa-onnx `OfflineRecognizer.from_sense_voice`，模型 `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17`（**通用多语言版**；2025-09-09 是粤语微调版，日语不可用）。
- **翻译**：Ollama 本地模型，默认 `demonbyron/HY-MT1.5-1.8B`（腾讯混元翻译 1.8B，1.1 GB，实测单句约 0.05~0.1 s；界面“翻译模型”下拉框可随时换 `gemma4:12b`、`qwen3:4b` 等已装模型）。
- **TTS**：中文用 sherpa-onnx Kokoro `kokoro-int8-multi-lang-v1_1`（仅支持中/英，女声 zf_083 / 男声 zm_009）；日语用 sherpa-onnx **Supertonic 3** `sherpa-onnx-supertonic-3-tts-int8-2026-05-11`（31 种语言含日语，10 个音色 F1~F5 / M1~M5，44100Hz；Kokoro 不支持日语）。播报**男女声可选**：界面“播报音色”下拉框（女声/男声）或 `config.toml` 的 `tts.zh_gender` / `tts.ja_gender`。

## 目录结构

```
config.toml              运行配置
requirements.txt
src/gscy/
  app.py                 命令行入口：devices / selftest / run / gui
  gui.py                 Tkinter 图形界面（下拉选择麦克风/音源/播报设备）
  config.py              TOML -> 强类型配置
  audio.py               录音采集(重采样到16k)、系统声音回环(WASAPI loopback)、播放队列、设备选择
  vad.py                 Silero VAD 断句
  asr_capswriter.py      CapsWriter WebSocket 协议与客户端
  capswriter_server.py   CapsWriter 服务端探测 / 配置修正 / 自动启动
  asr_sensevoice.py      SenseVoice 识别（日语正式识别 + 中文草稿预览）
  translate.py           Ollama / OpenAI 兼容 / echo 翻译引擎
  tts.py                 离线 TTS（中文 Kokoro / 日语 Supertonic 3）
  subtitles.py           实时字幕配对 + SRT 文件输出
  session.py             会话录制（WAV）+ 翻译文字（session.json / transcript.txt）+ 历史会话读取与回放
  pipeline.py            双路管线（采集->断句->识别->翻译->播报）
scripts/
  setup_env.ps1          创建 .venv 并安装依赖
  download_models.ps1    下载全部模型（分片并行+断点续传+自动解压）
  setup_models.ps1       整理 vendor 目录、修正 CapsWriter 配置
  start_capswriter.ps1   单独启动 CapsWriter 服务端
  run.ps1                启动同声传译（终端模式）
  run_gui.ps1            打开图形界面
  run_gui.bat            双击启动图形界面（等价 启动GSCY.bat）
  pack.ps1               收集 Ollama 模型到 ollama-models/，或打包整包到其它电脑
  install_ollama_models.ps1  把 ollama-models/ 装入本机 Ollama（换机离线用）
tests/                   unittest 测试（python -m unittest discover -s tests）
vendor/CapsWriter-Offline  CapsWriter 发行版（含 SenseVoice-Small；可选 Qwen3-ASR-1.7B）
models/                  vad / asr / tts 模型
ollama-models/           Ollama 翻译模型（blobs + manifests，换机整包复制用，不进 git）
```

## 安装

前置条件：Windows 10/11 64 位 + PowerShell 7、Python 3.11+（`uv` 或系统 Python）、Ollama。
翻译模型按 **性能档位** 任选一个先 `ollama pull`（或安装后运行 `pwsh -File scripts\pull_models.ps1 -Profile low`）：高配/低配 `demonbyron/HY-MT1.5-1.8B`（腾讯混元翻译 1.8B，1.1 GB，**单句约 0.05~0.1 s，又快又准，8 GB 内存无独显也能跑**）、中配 `qwen3:4b-instruct-2507-q4_K_M`（2.5 GB，16 GB 内存或 6~8 GB 独显）。装好多个模型后，界面“翻译模型”下拉框可以随时切换（见“图形界面”）；大模型（如 `gemma4:12b`）请先用 `ollama stop` 释放其他模型再单独用，否则容易反复换入换出变慢。详见下方“机器配置要求”。

```powershell
pwsh -File scripts\setup_env.ps1        # 创建 .venv 并安装依赖
pwsh -File scripts\download_models.ps1  # 下载模型（约 1.5GB，自动走镜像+断点续传）
pwsh -File scripts\setup_models.ps1     # 整理 vendor、补全 config_server.py 的 model_type
# 高配才需要：准确率最高的大模型 ASR（类豆包），独显推荐 q5_k（约 1.8GB），集显用 q4_k（约 1.3GB）
pwsh -File scripts\download_models.ps1 -Only qwen3-asr-q5
pwsh -File scripts\setup_models.ps1     # 把模型整理进 vendor\CapsWriter-Offline\models\Qwen3-ASR\Qwen3-ASR-1.7B
```

下载脚本会按 `hk.gh-proxy.com` → `gh-proxy.org` → `gh-proxy.com` → GitHub 直连 的顺序重试；中断后重新执行即可续传。
只重下某一条目：`pwsh -File scripts\download_models.ps1 -Only kokoro-v1_1`（可用 Id：`silero_vad` `sense-voice` `kokoro-v1_1` `supertonic-3` `capswriter` `capswriter-model`；可选引擎 `qwen3-asr-q5` `qwen3-asr-q4` `fun-asr-nano` 只有显式 `-Only` 时才会下载）。
本仓库当前 `config.toml` 为高配（`profile = "high"`，已装好 qwen_asr 的 q5_k 模型与快速翻译模型 `demonbyron/HY-MT1.5-1.8B`）；换到别的电脑直接在界面“性能档位”里选 **低配** 或 **中配** 即可（缺翻译模型时界面会询问并自动下载）。

**拷贝到另一台电脑**：项目目录里已用 `pwsh -File scripts\pack.ps1` 收集好三档 Ollama 模型（`ollama-models\`），整个 `GSCY` 文件夹（约 14 GB）就是完整安装包，直接拷走即可；到新电脑运行 `pwsh -File scripts\install_ollama_models.ps1` 即可把模型装入本机 Ollama。想要只带某一档的精简包用 `pwsh -File scripts\pack.ps1 -Dest E:\GSCY -Profile low`；完整步骤与排错见 [`换机安装说明.md`](换机安装说明.md)。

### 机器配置要求

程序内置 **高配 / 中配 / 低配** 三个性能档位（`config.toml` 的 `[general] profile`，界面“性能档位”下拉框随时可切，命令行用 `--profile low|mid|high`）：

| 档位 | 中文识别 | 翻译模型（Ollama） | 运行占用 | 逐字草稿 | 适合的电脑 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **高配** `high`（默认） | `qwen_asr`（Qwen3-ASR-1.7B，最准） | `demonbyron/HY-MT1.5-1.8B`（混元翻译 1.8B，1.1 GB 文件，约 0.1 s/句） | 显存约 1.6 + 1.3 = 2.9 GB | 开 | 独显（Vulkan）≥4 GB 显存、内存 ≥16 GB |
| **中配** `mid` | `sensevoice`（最快，准确率一般） | `qwen3:4b-instruct-2507-q4_K_M`（2.5 GB 文件） | 显存或内存约 2.9 GB | 开 | 内存 16 GB（纯 CPU）或独显 6~8 GB |
| **低配** `low` | `sensevoice` | `demonbyron/HY-MT1.5-1.8B`（混元翻译 1.8B，1.1 GB 文件） | 显存或内存约 1.3 GB | 关 | **8 GB 内存、无独显**的电脑 |

档位只覆盖 `[capswriter].model_type`、`[mt.ollama].model`（仅 `mt.engine = "ollama"` 时）和 `[sensevoice].interim` 三项，其余配置（设备、TTS、线程数等）仍以 `config.toml` 为准。
界面“翻译模型”下拉框可以手动指定任意已安装的 Ollama 模型（“跟随档位（自动）”= 用档位预设），手动选择优先于档位预设并写入 `[general] mt_model`；下拉框列出本机已装模型及体积（按从小到大排序），右侧“刷新模型”可在新 `ollama pull` 后刷新列表。
切换档位导致中文识别引擎变化时，启动时如果旧引擎的 CapsWriter 服务端还在运行，程序会自动结束 `start_server.exe` 再按新引擎启动（不会动其他进程）。

中/低配用到的 Ollama 模型首次需要下载：界面选好档位点“开始”时若缺模型会弹窗询问并自动下载（记录区显示每 10% 进度）；也可提前执行
`pwsh -File scripts\pull_models.ps1 -Profile low`（默认按 `config.toml` 的档位；`-Profile all` 下载全部三档）。

各档位的内存构成（本机实测；有独显时 Ollama 模型占显存，无独显时占同等大小内存）：

| 项目 | 实测内存 | 说明 |
| :--- | :--- | :--- |
| Python + sherpa-onnx 基线 | ~30 MB | |
| SenseVoice-Small（日语识别） | ~300 MB | 低配也必需；中/低配的中文识别由 CapsWriter 服务端负责 |
| 逐字草稿（第二份 SenseVoice，zh） | ~270 MB | 仅高/中配开启（低配 `interim = false` 不加载） |
| 中文 TTS（Kokoro） | ~420 MB | 第一次合成中文时惰性加载 |
| 日语 TTS（Supertonic） | ~210 MB | 第一次合成日语时惰性加载 |
| Ollama 翻译模型 | 1.3 GB（low/high）/ 2.9 GB（mid）；手动选 `gemma4:12b` 约 8.1 GB | `ollama ps` 实测（含上下文缓存） |

**8 GB 内存机器跑低配的预算**：Windows 约 2.5~3 GB + 本程序约 1.0 GB（SenseVoice 300 MB + TTS 630 MB + Python 基线）+ `demonbyron/HY-MT1.5-1.8B` 约 1.3~1.8 GB + Ollama 服务本身约 0.3 GB ≈ **5.3~6.3 GB**，可运行。若仍吃紧：界面取消勾选“合成语音”（或 `[tts] engine = "none"`）再省约 0.6 GB；翻译引擎改 `openai` 走云端 API 则完全不占本地内存（需要联网）。

| 项目 | 低配（能用） | 高配（当前默认，推荐） | 说明 |
| :--- | :--- | :--- | :--- |
| 系统 | Windows 10/11 64 位 | 同左 | CapsWriter 仅保证 Windows；需 VC++ 运行库、PowerShell 7、Python 3.11+（`tomllib` 要求）；`uv` 可选 |
| CPU | 4 核 x86-64（支持 AVX2） | 8 核及以上 | VAD、SenseVoice、TTS 合成都在 CPU 上跑；低配纯 CPU 翻译 1.8B 模型也很快（本机 GPU 实测平均 0.08 s/句） |
| 内存 | 8 GB | 32 GB（16 GB 可跑中配） | 见上方各档位内存构成 |
| 显卡 | 集成显卡即可（低配 = SenseVoice + `demonbyron/HY-MT1.5-1.8B` 纯 CPU） | 独显（Vulkan）≥4 GB 显存 | 高配 `qwen_asr` 约占 1.6 GB 显存（Vulkan）+ Ollama `demonbyron/HY-MT1.5-1.8B` 约 1.3 GB；若手动切到 `gemma4:12b` 需再预留约 8.1 GB 显存（≥12 GB 显存更稳，且不要与其他 Ollama 模型长期同时常驻） |
| 磁盘 | 约 4 GB（不装 Qwen3-ASR） | 约 11 GB（含三档打包模型） | 程序与模型：`models/` 0.56 GB（VAD/SenseVoice/Kokoro/Supertonic）+ `vendor/` 2.76 GB（其中 `Qwen3-ASR` 2.0 GB、`SenseVoice-Small` 0.45 GB）；Ollama 默认模型 `demonbyron/HY-MT1.5-1.8B` 1.1 GB（中配 2.5 GB / 可选 `gemma4:12b` 7.6 GB）；下载缓存预留 ~2 GB |
| 音频 | 一个麦克风 + 一个扬声器/耳机 | 同左；听电脑播放声可直接用输入设备里的 `[系统声音回环]`（WASAPI loopback，无需声卡支持） | 设备名子串写在 `config.toml [audio]`；界面里也可下拉选择 |
| 网络 | 运行时**完全离线** | 同左 | 仅首次下载模型 / `ollama pull` 需要联网 |

参考性能（本机 RTX 5080 16 GB + Ryzen 9 9950X3D + 94 GB 内存）：CapsWriter `qwen_asr` 服务端冷启动 ~6.6 s、冷启动首次识别 ~6 s、之后每句 ~200 ms；整条“中文识别(Qwen3-ASR) + `demonbyron/HY-MT1.5-1.8B` 翻译”耗时 ~0.35 s（ASR ~0.2 s + MT ~0.1 s）；边说边出字草稿每次 ~60 ms；TTS 合成日语 Supertonic ~0.3 s、中文 Kokoro ~2.7 s（实测调大 `tts.num_threads`（2→8）无明显变化，瓶颈不在线程数）；端到端“说完→听到译文”约 1~3 s。翻译单句实测（干净的单模型常驻）：`demonbyron/HY-MT1.5-1.8B` 约 0.05~0.1 s（默认，全档位适用，又快又准）、`qwen3:4b-instruct-2507-q4_K_M` 约 0.09 s（中配）、`gemma4:12b` 干净时约 0.3 s；但显存吃紧或 Ollama 同时常驻多个模型时（`ollama ps` 会列出多个模型），大模型会反复换入换出，本机实测 `gemma4:12b` 单句变成 **10~20 s**（日志会打“Ollama 翻译较慢”警告），因此默认高配也改用 HY-MT 小模型；`qwen3:1.7b` 约 0.07 s 但偶有漏译/残留中文、`qwen3.5:2b` 约 0.13 s 但质量不稳（不推荐）。日志里每句都会打印 `句级耗时 [方向]: ASR x.xxs  MT x.xxs  TTS x.xxs`，可直接定位卡在哪一步。CapsWriter 官方参考（20 s 音频）：Qwen3-ASR-1.7B 在 CPU (U9-285H) 约 4.0 s、RTX5050 约 1.0 s；SenseVoice-Small CPU 约 0.6 s、RTX5050 约 0.15 s。

**降低配置的几种做法**（优先用界面“性能档位”）：

- **没有独显 / 显存 < 8 GB / 只有 8 GB 内存**：界面“性能档位”选 **低配**（或中配）；等价于 `[capswriter] model_type = "sensevoice"` + 小翻译模型 + 关闭逐字草稿。也可改 `[mt] engine = "openai"` 走云端 API（需要联网）。
- **完全不用 TTS**：界面取消勾选“合成语音”，或 `config.toml` 设 `[tts] engine = "none"`（此时不加载、不合成，省约 0.6 GB 内存和 CPU）；如果压根不下载 TTS 模型（Kokoro 205 MB + Supertonic 139 MB），还能省约 0.35 GB 磁盘。
- **纯 CPU 也能跑**：高配的 Qwen3-ASR 会退回 CPU 推理（速度约为 GPU 的 1/4），实时同传建议至少一块支持 Vulkan 的独显（NVIDIA/AMD 均可，AMD 集显可能需按 `vendor/CapsWriter-Offline/docs/显卡加速的若干问题.md` 打开兼容开关）；纯 CPU 机器直接用中/低配（SenseVoice + `qwen3:4b` / `demonbyron/HY-MT1.5-1.8B`）即可，也可用界面“翻译模型”下拉框在已装模型里挑一个更小的。

## 使用

```powershell
# 查看音频设备，把名称子串填到 config.toml 的 [audio]
$env:PYTHONPATH='src'; .venv\Scripts\python.exe -m gscy devices

# 检查 Ollama / 模型 / CapsWriter / 设备是否就绪（不会启动服务端）
$env:PYTHONPATH='src'; .venv\Scripts\python.exe -m gscy selftest

# 启动同声传译（自动拉起 CapsWriter 服务端；Ctrl+C 退出）
pwsh -File scripts\run.ps1
pwsh -File scripts\run.ps1 --profile low      # 用低配档位（8G 内存 / 无独显），不写回配置
pwsh -File scripts\run.ps1 --no-tts       # 只识别+翻译
pwsh -File scripts\run.ps1 --no-playback  # 合成不播放
pwsh -File scripts\run.ps1 --direction ja2zh   # 只跑 日→中（不启动 CapsWriter）
pwsh -File scripts\run.ps1 --direction zh2ja   # 只跑 中→日
pwsh -File scripts\run.ps1 --direction both    # 双向同时（默认读 config.toml）

# 图形界面：下拉选择麦克风 / 音源 / 播报设备，点“开始”
pwsh -File scripts\run_gui.ps1
# 或者直接双击 启动GSCY.bat（根目录） / scripts\run_gui.bat 启动图形界面
```

启动时会预热 Ollama 模型（首次约 1~2 分钟，之后秒回）。

### 图形界面（推荐）

`pwsh -File scripts\run_gui.ps1`（或 `python -m gscy gui`）会打开一个表单窗口：

- **翻译方向（单选）**：
  - **中→日（我说中文 → 播报日语）**：只跑“中文识别 → 日语翻译 → 日语 TTS”，只启用“中文麦克风”，不播放中文、不加载日语 ASR、不启动 CapsWriter 以外的多余组件；字幕显示 `中→日` 一块：中文在上（原文）、日文在下（译文）。
  - **日→中（输入日语 → 播报中文）**：只跑“日语识别 → 中文翻译 → 中文 TTS”，只启用“日语输入设备”（对方说话 / 视频音频 / 立体声混音），不播放日语、不启动 CapsWriter 服务端；字幕显示 `日→中` 一块：日文在上（原文）、中文在下（译文）。
  - **双向（中↔日同时）**：两路同时运行（适合两个物理输入设备 / 轮流说话），字幕两块上下排列。
  - **常见用法：我说中文、对方说日语（对方声音从喇叭/会议里来）**：选 **双向（中↔日同时）**，中文麦克风选你的麦克风，日语输入设备选带 `[系统声音回环]` 的输出设备，取消勾选 **播报中文**（“日→中”只显示中文字幕、不播中文声音）。“中→日”那块字幕是中文在上、日文在下并播报日语；“日→中”那块是日文在上、中文在下；本程序播出的日语不会经回环被再次识别（自动回声抵消，见“音频设备说明”）。
- **中文麦克风 / 日语输入设备**：按方向自动启用其中一个（另一个置灰），第一项是“（系统默认）”；双向时两个都启用，选同一个设备时管线自动共用一路采集。要让程序听“网页里播放的日语视频”，在“日语输入设备”里选带 `[系统声音回环]` 的项（WASAPI loopback，直接录系统输出；依赖 `pyaudiowpatch`，`requirements.txt` 已包含）。
- **播报输出（扬声器）**：译文播报的输出设备。
- **性能档位**：`高配` / `中配` / `低配` 下拉框，下方灰字说明当前档位用的中文识别引擎、翻译模型和是否开逐字草稿（详见“机器配置要求”）。点“开始”时按所选档位生效，运行中不可切换；点“保存为默认”会写回 `[general] profile`。若所选档位的 Ollama 翻译模型还没下载，点“开始”会弹窗询问，选“是”后在后台自动下载（记录区显示进度），下载完自动继续启动。
- **翻译模型**：紧挨“性能档位”的下拉框，列出本机 Ollama 已安装的模型和体积（按体积从小到大排序，例如 `demonbyron/HY-MT1.5-1.8B（1.1 GB）`），第一项 `跟随档位（自动）` = 用档位预设；选了具体模型后以它为准（手动选择优先于档位预设），点“保存为默认”写入 `[general] mt_model`（选“跟随档位”则清空该键）。选中尚未下载的模型会标“（未下载）”，点“开始”时同样弹窗询问并自动下载；右侧 **刷新模型** 按钮可在 `ollama pull` 新模型后刷新列表（运行中禁用）。
- **合成语音 (TTS) / 播报中文 / 播报日语**：`合成语音 (TTS)` 是总开关（相当于 `--no-tts`）；`播报中文` 控制“日→中”是否播放翻译后的中文语音，`播报日语` 控制“中→日”是否播放翻译后的日语语音。取消勾选某一项 = 该方向只显示字幕，不合成也不播报译文（例如只勾 `播报日语`、取消 `播报中文`：我说中文播日语，对方日语只翻成中文字幕显示、不播中文声音）。两个复选框只在对应方向启用且 TTS 开着时可勾选；**运行中这三个复选框也可随时勾选/取消，下一句即时生效**（无需停止重开）。对应的配置键是 `[tts] play_zh` / `play_ja`，总开关 `tts.playback`（取消“合成语音”时不加载 TTS；运行中勾回会按需加载）。
- **播报音色**：`女声` / `男声` 下拉框（像豆包那样的男女声切换），点“保存为默认”会写入 `[tts] zh_gender` / `ja_gender`；运行中不可切换，停止后再改即可。
- **保存为默认**：把当前方向、性能档位和翻译模型选择写回 `config.toml` 的 `[general].direction` / `[general].profile` / `[general].mt_model`，把播报音色和“播报中文 / 播报日语”写回 `[tts]`（`zh_gender` / `ja_gender` / `play_zh` / `play_ja`），把三个设备下拉框的选择写回 `[audio]`（格式为 `名称@宿主API`，只改这些键，其余内容与注释保持不动）。
- **刷新设备**：重新枚举设备（插拔麦克风/耳机后使用）。
- **实时记录**：显示两路 `原文` / `译文` / `错误`，带时间戳；状态栏显示 `未启动 / 正在启动… / 运行中 / 已停止`。
- **实时状态**（主窗口“实时状态”一栏 + 悬浮字幕窗方向标签旁）：用不同颜色、会闪烁的文字标出程序此刻在做什么——`○ 未启动`（灰）、`◌ 正在启动…`（黄）、`● 监听中（等待说话）`（绿）、`● AI 识别中…`（蓝）、`● AI 翻译中…`（紫）、`● 语音合成中…`（橙）、`♪ 正在播报声音…`（玫红）、`◌ 正在停止…`（黄）；播报队列播完后自动回到 `● 监听中`，出错也会回到 `● 监听中`。文字旁还有跟着动的**动态图标**：收到/处理语音（识别 / 翻译 / 合成阶段）显示**喇叭 + 一圈圈声波**；正在播报（或历史录音窗口回放）时显示**头像张嘴说话 + 声波**；其余状态图标自动隐藏。
- **桌面字幕**：勾选后屏幕上出现一个置顶半透明悬浮字幕窗（默认在屏幕下方居中），只显示当前方向（双向时两块），每块 `原文`（白）在上 + `译文`（黄）在下，识别出来就立刻显示原文，翻译回来再补上译文；方向标签旁同步显示上面的实时状态标记。
  - **边说边出字**（中文方向）：说话过程中原文先用灰字滚动显示临时识别结果（像豆包语音输入），断句定稿后灰字先清空、再换成正式白字原文；草稿不进实时记录、不写 SRT。
  - 左键按住可拖动位置；滚轮（或右键菜单“字号 +/−”）调字号（12~48）；右键“透明度”选 50%/70%/85%/100%；右键“关闭字幕窗”或取消勾选即可关闭。
  - 每次运行还会同时把字幕写成标准 SRT 文件：录音开启时在会话目录的 `subtitles.srt`（关闭“录音并保存”时仍是 `logs/subtitles/subtitle_YYYYmmdd-HHMMSS.srt`），每条字幕 = 原文一行 + 译文一行，时间码按两次原文出现的时间切分，可直接用播放器/VLC 加载。
- **录音并保存**（勾选框，默认开，运行中也可随时勾选/取消，只对下一次点“开始”生效）：每次点“开始”新建会话目录 `logs/sessions/YYYYmmdd-HHMMSS/`，把整场会话保存下来：
  - `audio.wav`：本次采集到的原始音频（16 kHz 单声道 WAV，就是 VAD/ASR 听的那一路）；双向模式且两路输入设备不同时，分别是 `audio_zh.wav` 和 `audio_ja.wav`；
  - `subtitles.srt`：实时字幕（时间轴与录音对齐：以录音开始为 0 点）；
  - `session.json`：会话元数据（时间、方向、档位、时长、录音文件）+ 每条字幕（方向、起止秒数、原文、译文）；
  - `transcript.txt`：人能直接打开的纯文本（`[00:01 - 00:03] 中→日` + 原文 + 译文）。
  - 停止或关闭窗口时自动收尾并写入 `session.json` / `transcript.txt`，记录区会提示“已保存会话: …”。取消勾选则不录音（只写 SRT）。
- **打开录音…**（主窗口按钮，运行中禁用）：打开“历史录音”窗口，列出 `logs/sessions/` 里的会话（新的在上），选中一个会话即显示全部翻译文字；点 `▶ 播放` 播放该会话的录音，并按时间同步**高亮当前句**、滚动跟随、显示 `播放中 mm:ss / mm:ss` 进度；`■ 停止` 停止播放；`录音文件` 下拉框在双向两路录音之间切换；`打开文件夹` 在资源管理器中打开该会话目录。
- 启动/停止在后台线程执行，界面不会卡住；关闭窗口会自动停止管线并收尾字幕文件、保存会话。

### 音频设备说明

- **采集电脑正在播放的声音（网页视频 / 播放器 / 会议）**：输入设备列表里有带 **`[系统声音回环]`** 的伪设备（WASAPI loopback，来自可选依赖 `pyaudiowpatch`），名称与对应的播放设备相同（默认播放设备的回环排在最前），在图形界面“日语输入设备”下拉框里直接选中它即可，例如 `ASUS MG278 (2- NVIDIA High Definition Audio) [系统声音回环]`。它直接录系统输出，不需要声卡支持。
- 备选：在 Windows 声音设置里启用 **立体声混音** 并选带“立体声混音 / Stereo Mix”的项（只录该声卡自己的输出；默认播放设备是 HDMI/显示器音频时可能录不到）。
- `sounddevice 0.5.x` 本身不支持 WASAPI loopback；`[audio]` 里的设备写法：`""`=系统默认；`麦克风`=名称子串（不区分大小写，优先 WASAPI，其次 DirectSound/MME，最后 WDM-KS）；`麦克风@MME`=名称子串 + 宿主 API 子串（图形界面“保存为默认”写的就是这种；回环设备写作 `设备名@Windows WASAPI 回环`）；`#13`=PortAudio 设备编号（重启后可能变化）。
- 两路可以指向同一个麦克风（对话双方轮流说话时靠 ASR 语言能力区分方向会不可靠，**建议各接一路物理输入**，例如两个 USB 声卡/两支麦克风）。常见“双向”用法：中文麦克风（说话人）+ 日语输入设备选 `[系统声音回环]`（网页/播放器里的日语视频），两路各自独立采集。
- 听网页视频时请把系统默认播放设备设为实际在出声的那个（回环按播放设备建流；列表里默认播放设备的回环排在最前）。若日语输入设备留空（系统默认麦克风），采集到的是环境声，听不到视频声音。
- 播报设备 `audio.output` 留空 = 系统默认输出（优先取 WASAPI 默认输出）；播放走独立串行队列，两路译文不会互相打断。
- **不会自激循环**：回环采集与播报输出是同一个播放端点时，程序会把“自己播报的 TTS”从回环采集里逐样本抵消（用实际写出的音频做参考，互相关对齐延迟和音量），视频原声保留，不会再出现“播中文 → 回环录到中文 → 当成日语识别 → 再翻译再播报”的死循环。默认输出即走 WASAPI，与回环同一端点、同一采样率，抵消最干净；若手动把 `audio.output` 设成 MME/DirectSound 等会被系统重采样的设备，则退化为“播报期间屏蔽回环输入”（不循环，但会短暂听不到视频声）。用麦克风采说话人时建议戴耳机，避免扬声器里的播报被麦克风又录进去形成声学回声。

## 配置要点（config.toml）

| 项 | 说明 |
| --- | --- |
| `mt.engine` | `ollama`（默认）/ `openai` / `echo` |
| `general.direction` | 翻译方向：`zh2ja`（默认，我说中文→播日语）/ `ja2zh`（输入日语→播中文）/ `both`（双向）；图形界面单选按钮和 `--direction` 会覆盖它 |
| `general.profile` | 性能档位：`high`（高配，默认，`qwen_asr` + `demonbyron/HY-MT1.5-1.8B` + 草稿开）/ `mid`（中配，`sensevoice` + `qwen3:4b-instruct-2507-q4_K_M` + 草稿开）/ `low`（低配，`sensevoice` + `demonbyron/HY-MT1.5-1.8B` + 草稿关）；界面“性能档位”下拉框与 `--profile` 可覆盖它。档位会覆盖 `capswriter.model_type`、`mt.ollama.model`（仅 `mt.engine = "ollama"` 时，且 `general.mt_model` 非空时以它为准）和 `sensevoice.interim`，其余键以本文件为准 |
| `general.mt_model` | 手动指定 Ollama 翻译模型（界面“翻译模型”下拉框，点“保存为默认”写回这里）：留空 = 跟随性能档位预设；填模型名（如 `"demonbyron/HY-MT1.5-1.8B"`）= 固定用这个模型，切档位也不变，且启动时若未安装会询问是否自动 `ollama pull` |
| `mt.ollama.model` | 任意已 pull 的 Ollama 模型（会被 `general.mt_model` / `general.profile` 覆盖，直接改这里只有在 `mt_model` 留空且档位预设相同时才生效；界面下拉框或 `general.mt_model` 才是推荐改法）；`think=false` 关闭思考链 |
| `mt.ollama.timeout` | 默认 120s，兼容冷加载模型 |
| `tts.engine` | `kokoro` / `none`（`kokoro` 模式实际是：中文 Kokoro + 日语 Supertonic） |
| `tts.zh_model_dir` / `tts.ja_model_dir` | 中文 Kokoro 模型目录 / 日语 Supertonic 模型目录 |
| `tts.zh_gender` / `tts.ja_gender` | 播报音色性别：`female`（女声，默认）/ `male`（男声）。中文 Kokoro：女声 zf_083 / 男声 zm_009；日语 Supertonic：女声 F1 / 男声 M1。旧配置里的 `tts.zh_voice` / `tts.ja_voice`（音色 ID）仍能加载但会被忽略 |
| `tts.play_zh` / `tts.play_ja` | 分方向播报开关（按译文语言）：`play_zh` 控制“日→中”是否播放中文语音（默认 `true`，界面“播报中文”复选框），`play_ja` 控制“中→日”是否播放日语语音（默认 `true`，界面“播报日语”复选框）；设为 `false` 时该方向只显示字幕，不合成也不播报译文。总开关仍是 `tts.playback` / `tts.engine`（`tts.playback = false` 时两个方向都不播） |
| `tts.ja_num_steps` | Supertonic 去噪步数，默认 8（越大越慢、音质略好） |
| `vad.max_speech_duration` | 单句最长秒数，默认 12s，超长会被强制切句 |
| `capswriter.autostart` | 服务端没起时是否由程序自动启动 `vendor/CapsWriter-Offline/start_server.exe` |
| `capswriter.model_type` | 中文识别引擎：`qwen_asr`（Qwen3-ASR-1.7B，最准，需独显约 1.6GB 显存，本机实测约 0.2s/句）/ `sensevoice`（最快，准确率一般）/ `fun_asr_nano` / `paraformer`（会被 `general.profile` 覆盖：高配 `qwen_asr`，中/低配 `sensevoice`）；程序启动时会把该值写入 `vendor/CapsWriter-Offline/config_server.py`；若服务端已在运行且引擎不一致，会自动结束旧的 `start_server.exe` 并按新引擎重启 |
| `sensevoice.interim` / `sensevoice.interim_interval` | 中文“边说边出字”草稿预览开关（默认 `true`，会被 `general.profile` 覆盖：低配关闭）与刷新间隔秒数（默认 `0.8`）；只用本地 SenseVoice 预扫当前这句话，不写 SRT |

配置采用严格校验：未知字段或未知段会直接报错，避免拼写错误被静默忽略。

## 测试

```powershell
$env:PYTHONPATH='src'; .venv\Scripts\python.exe -m unittest discover -s tests -v
```

覆盖：配置加载/校验（含 `capswriter.model_type` 校验、`general.profile` 三档预设与覆盖规则/非法档位、`tts.zh_gender` / `ja_gender` 校验）、CapsWriter 协议编解码与繁体→简体转换、
假 WebSocket 服务端的客户端交互（final/partial/超时/拒连）、`config_server.py` 里 `model_type` 的读取与切换、`core/__init__.py` 的 UTF-8 标准输出补丁（重定向到日志时中文不再编码报错）、`netstat`/`tasklist` 输出解析与切档位时自动重启旧引擎服务端、
Ollama 模型检测与 `/api/pull` 流式下载（假 HTTP 客户端）、
重采样与设备匹配、管线事件流（全链路/空识别/翻译失败/TTS 关闭/边说边出字草稿与清空/草稿关闭/采集线程写录音 WAV）、
会话录制与保存（`SessionRecorder` 单路 `audio.wav` / 双路 `audio_zh.wav`+`audio_ja.wav` 的 PCM16 WAV 校验、`session.json` 存取、`transcript.txt` 文本、历史会话列表排序与损坏跳过、`ReplayPlayer` 读取 WAV、字幕 `direction` 与 `t0` 对齐、`cues_at` 回放定位）、TTS 音色性别→音色 ID 映射、
以及模型就绪后的集成测试
（`test_tts_integration.py`：中/日女声、男声合成；`test_sensevoice_vad.py`：用 SenseVoice 自带 `test_wavs/ja.wav` 验证 VAD 断句 + 日语识别、`test_wavs/zh.wav` 验证说话过程中 `current_speech` 可取到草稿音频，模型缺失时自动跳过）。

## 已知限制

- CapsWriter 对每句单独建一条 WebSocket 连接，并在收到 `is_final` 结果后才断开（服务端按连接缓存音频，必须先收到 `is_final` 才提交最后一段）。
- `qwen_asr` 引擎依赖独显（GGUF 走 Vulkan）且首次加载模型约 6s、首句冷启动较慢（之后每句约 0.2s）；若显卡/驱动不支持 Vulkan，改回 `model_type = "sensevoice"` 或在 `vendor/CapsWriter-Offline/config_server.py` 的 `Qwen3ASRGGUFArgs` 里设 `llm_use_gpu = False`（纯 CPU 会明显变慢）。
- “边说边出字”草稿用的是本地 SenseVoice（整句模型对半句话会有误识别，如把“开放时间”听成“开饭时间”），只作预览；正式原文仍以 CapsWriter 定稿结果为准。
- 设备列表只有 WDM-KS 输入时（如本机），录音为内核流方式，可能无法与其他程序共享同一麦克风。
- 会话录制的是采集到的那一路 16k 单声道音频（不含播报的 TTS 声音）；双向两路不同设备时保存为两个 WAV，历史录音窗口里用下拉框选择回放其中一路，不会混音播放。
- 录音时长与字幕时间轴以采集线程开始运行为 0 点，启动时加载模型的时间不计入。
- 翻译速度取决于模型大小与显存状态：默认 `demonbyron/HY-MT1.5-1.8B` 约 0.05~0.1 s/句；`gemma4:12b` 干净单模型时约 0.3 s/句，但显存不足或 Ollama 同时常驻多个模型时会反复换入换出，实测可慢到 10~20 s/句（用 `ollama ps` 查看、`ollama stop <模型>` 释放不需要的模型；日志里的“Ollama 翻译较慢”警告会提示）；`qwen3:32b` 质量更好但显存占用约 20 GB（本机 16 GB 显存需部分落 CPU，会明显变慢）。
