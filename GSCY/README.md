# GSCY — 中文 ↔ 日语离线同声传译

在 Windows 桌面离线运行的双向同声传译：**中文说话 → 日语语音播报**，**日语说话 → 中文语音播报**。
全部模型本地推理，不依赖任何在线接口（可选 OpenAI 兼容翻译引擎）。

## 处理流程

```
中文麦克风 ──> Silero VAD 断句 ──> CapsWriter 服务端 (SenseVoice-Small) ──┐
                                                                        ├─> Ollama 翻译 ──> TTS ──> 播报
日语麦克风 ──> Silero VAD 断句 ──> sherpa-onnx SenseVoice (language=ja) ─┘
```

- **VAD**：sherpa-onnx 内置 Silero VAD，实时把连续音频切成一句一句。
- **中文 ASR**：CapsWriter-Offline v2.6 服务端（WebSocket `ws://127.0.0.1:6016`，JSON+base64 float32 16k 音频协议）。
- **日语 ASR**：sherpa-onnx `OfflineRecognizer.from_sense_voice`，模型 `sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17`（**通用多语言版**；2025-09-09 是粤语微调版，日语不可用）。
- **翻译**：Ollama 本地大模型（默认 `gemma4:12b`，可改 `qwen3:32b` 等）。
- **TTS**：中文用 sherpa-onnx Kokoro `kokoro-int8-multi-lang-v1_1`（仅支持中/英，音色 47）；日语用 sherpa-onnx **Supertonic 3** `sherpa-onnx-supertonic-3-tts-int8-2026-05-11`（31 种语言含日语，音色 0~9，44100Hz；Kokoro 不支持日语）。两者可在 `config.toml` 调整。

## 目录结构

```
config.toml              运行配置
requirements.txt
src/gscy/
  app.py                 命令行入口：devices / selftest / run
  config.py              TOML -> 强类型配置
  audio.py               录音采集(重采样到16k)、播放队列、设备选择
  vad.py                 Silero VAD 断句
  asr_capswriter.py      CapsWriter WebSocket 协议与客户端
  capswriter_server.py   CapsWriter 服务端探测 / 配置修正 / 自动启动
  asr_sensevoice.py      日语 SenseVoice 识别
  translate.py           Ollama / OpenAI 兼容 / echo 翻译引擎
  tts.py                 离线 TTS（中文 Kokoro / 日语 Supertonic 3）
  pipeline.py            双路管线（采集->断句->识别->翻译->播报）
scripts/
  setup_env.ps1          创建 .venv 并安装依赖
  download_models.ps1    下载全部模型（分片并行+断点续传+自动解压）
  setup_models.ps1       整理 vendor 目录、修正 CapsWriter 配置
  start_capswriter.ps1   单独启动 CapsWriter 服务端
  run.ps1                启动同声传译
tests/                   unittest 测试（python -m unittest discover -s tests）
vendor/CapsWriter-Offline  CapsWriter 发行版（含 SenseVoice-Small 模型）
models/                  vad / asr / tts 模型
```

## 安装

前置条件：Windows + PowerShell 7、`uv`（或 Python 3.11）、Ollama（已 `ollama pull gemma4:12b`）。

```powershell
pwsh -File scripts\setup_env.ps1        # 创建 .venv 并安装依赖
pwsh -File scripts\download_models.ps1  # 下载模型（约 1.5GB，自动走镜像+断点续传）
pwsh -File scripts\setup_models.ps1     # 整理 vendor、设置 model_type='sensevoice'
```

下载脚本会按 `hk.gh-proxy.com` → `gh-proxy.org` → `gh-proxy.com` → GitHub 直连 的顺序重试；中断后重新执行即可续传。
只重下某一条目：`pwsh -File scripts\download_models.ps1 -Only kokoro-v1_1`（可用 Id：`silero_vad` `sense-voice` `kokoro-v1_1` `supertonic-3` `capswriter` `capswriter-model`）。

## 使用

```powershell
# 查看音频设备，把名称子串填到 config.toml 的 [audio]
$env:PYTHONPATH='src'; .venv\Scripts\python.exe -m gscy devices

# 检查 Ollama / 模型 / CapsWriter / 设备是否就绪（不会启动服务端）
$env:PYTHONPATH='src'; .venv\Scripts\python.exe -m gscy selftest

# 启动同声传译（自动拉起 CapsWriter 服务端；Ctrl+C 退出）
pwsh -File scripts\run.ps1
pwsh -File scripts\run.ps1 --no-tts       # 只识别+翻译
pwsh -File scripts\run.ps1 --no-playback  # 合成不播放
```

启动时会预热 Ollama 模型（首次约 1~2 分钟，之后秒回）。

### 音频设备说明

- `sounddevice 0.5.x` 不支持 WASAPI loopback，采集系统声音请在 Windows 声音设置里启用 **立体声混音**，然后把 `audio.zh_input` / `audio.ja_input` 设为 `立体声混音`。
- 名称是子串匹配（不区分大小写），优先 WASAPI，其次 DirectSound/MME，最后 WDM-KS。
- 两路可以指向同一个麦克风（对话双方轮流说话时靠 ASR 语言能力区分方向会不可靠，**建议各接一路物理输入**，例如两个 USB 声卡/两支麦克风）。
- 播报设备 `audio.output` 留空 = 系统默认输出；播放走独立串行队列，两路译文不会互相打断。

## 配置要点（config.toml）

| 项 | 说明 |
| --- | --- |
| `mt.engine` | `ollama`（默认）/ `openai` / `echo` |
| `mt.ollama.model` | 任意已 pull 的 Ollama 模型；`think=false` 关闭思考链 |
| `mt.ollama.timeout` | 默认 120s，兼容冷加载模型 |
| `tts.engine` | `kokoro` / `none`（`kokoro` 模式实际是：中文 Kokoro + 日语 Supertonic） |
| `tts.zh_model_dir` / `tts.ja_model_dir` | 中文 Kokoro 模型目录 / 日语 Supertonic 模型目录 |
| `tts.zh_voice` / `tts.ja_voice` | 中文 Kokoro 音色 ID（默认 47）；日语 Supertonic 说话人 ID（默认 0，可选 0~9）；越界自动回退 0 |
| `tts.ja_num_steps` | Supertonic 去噪步数，默认 8（越大越慢、音质略好） |
| `vad.max_speech_duration` | 单句最长秒数，默认 12s，超长会被强制切句 |
| `capswriter.autostart` | 服务端没起时是否由程序自动启动 `vendor/CapsWriter-Offline/start_server.exe` |

配置采用严格校验：未知字段或未知段会直接报错，避免拼写错误被静默忽略。

## 测试

```powershell
$env:PYTHONPATH='src'; .venv\Scripts\python.exe -m unittest discover -s tests -v
```

覆盖：配置加载/校验、CapsWriter 协议编解码、假 WebSocket 服务端的客户端交互（final/partial/超时/拒连）、
重采样与设备匹配、管线事件流（全链路/空识别/翻译失败/TTS 关闭）、以及模型就绪后的集成测试
（`test_sensevoice_vad.py`：用 SenseVoice 自带 `test_wavs/ja.wav` 验证 VAD 断句 + 日语识别，模型缺失时自动跳过）。

## 已知限制

- CapsWriter 对每句单独建一条 WebSocket 连接，并在收到 `is_final` 结果后才断开（服务端按连接缓存音频，必须先收到 `is_final` 才提交最后一段）。
- 设备列表只有 WDM-KS 输入时（如本机），录音为内核流方式，可能无法与其他程序共享同一麦克风。
- 翻译质量取决于本地模型大小：`gemma4:12b` 响应约 0.3s/句，`qwen3:32b` 质量更好但显存占用约 20GB（本机 16GB 显存需部分落 CPU，会明显变慢）。
