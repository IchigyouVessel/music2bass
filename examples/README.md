# Music2Bass 示例产物

这些文件由运行中的真实 Music2Bass 服务（`scripts/start.ps1` 启动 FastAPI + 独立 SQLite 队列 worker）处理 [demo_band.wav](../samples/demo_band.wav) 得到，不是手写占位文件。生成命令：

```powershell
.venv\Scripts\python.exe scripts\build_examples.py --base-url http://127.0.0.1:8000
```

`demo_band.wav` 是 `scripts/generate_sample.py` 生成的原创合成乐队样带（20.55 秒，100 BPM，4/4，C–Am–F–G 两遍），不包含第三方录音。

> 从 v0.1.1 起，网站在线下载时文件名自动为「上传文件名去扩展名 + 乐器/用途后缀」（如 `demo_band_vocals.wav`、`demo_band_bass.wav`、`demo_band_bass_version.wav`、`demo_band_bass.gp`），各目录的 `metadata.json` 记录了服务返回的 `download_filename`。本目录中的示例文件仍以稳定的静态名称保存（`bass_version.wav`、`generated_bass.wav` 等），便于直接引用。

> v0.2.0 的示例由真实服务重新生成：Demucs 默认 `shifts=2`（双移位集成），模式 B 的和弦置信度约 `0.955–0.957`；新增模式 C 目录 `melody_bass/`，记录从主旋律提取到贝斯改编的完整产物。自动提取/改编均为启发式初稿，不是人工扒谱；具体来源、映射和候选得分见对应 `metadata.json`。

## 模式 A：分离音轨（`stems/`）

- [bass.gp](stems/bass.gp)：基于 Demucs `bass` stem 的 Basic Pitch 转录事件、四弦标准定弦的单轨贝斯谱（GPIF 8.1.3 容器，alphaTab 1.9.0 回读校验 488 条断言）。
- [stems.zip](stems/stems.zip)：`vocals.wav`、`drums.wav`、`bass.wav`、`guitar.wav`、`piano.wav`、`other.wav` 六条 44.1 kHz / 16-bit PCM / 立体声真实分轨。
- [notes.json](stems/notes.json)、[score.json](stems/score.json)、[gp_validation.json](stems/gp_validation.json)、[metadata.json](stems/metadata.json)：目标事件、量化排谱数据、逐拍 alphaTab 回读/ZIP/GPIF 校验和耗时/警告记录。

## 模式 B：改写为 Bass Version（`bass_remix/`）

- [bass_version.wav](bass_remix/bass_version.wav)：最终改写混音（非贝斯 stem + 新合成贝斯；立体声 PCM16 / 44.1 kHz / 906,255 帧）。
- [generated_bass.wav](bass_remix/generated_bass.wav)：**最终混音增益下**的单独新贝斯（因此独听时比伴奏轻约 10 dB；满足 `bass_version = accompaniment + generated_bass`）。
- [accompaniment.wav](bass_remix/accompaniment.wav)：全部非贝斯 stem 按原始相对增益相加的伴奏，不含 `bass` stem。
- [bass.gp](bass_remix/bass.gp)：直接基于 `BasslineGenerator` 新贝斯事件的四线贝斯谱（不是原曲贝斯转录；alphaTab 回读校验 256 条断言）。
- [harmony.json](bass_remix/harmony.json)、[notes.json](bass_remix/notes.json)、[score.json](bass_remix/score.json)、[mix_report.json](bass_remix/mix_report.json)、[gp_validation.json](bass_remix/gp_validation.json)、[metadata.json](bass_remix/metadata.json)。

**提醒**：Bass Version 是规则型自动编配初稿（强拍/和弦变化根音 + 持续和弦中拍五度），不是人工品质成品；详见 [README](../README.md) 的已知限制。本环境未安装 Guitar Pro 8，`.gp` 仅经 alphaTab 1.9.0 回读和独立 ZIP/GPIF 容器校验，未在 GP8 桌面程序实测打开。

## 模式 C：主旋律改成贝斯（`melody_bass/`）

- [bass_version.wav](melody_bass/bass_version.wav)：主旋律贝斯改编版混音（全部非贝斯原曲 stem + 新合成的主旋律贝斯；PCM16 / 44.1 kHz / 906,255 帧）。
- [generated_bass.wav](melody_bass/generated_bass.wav)：最终混音增益下的单独主旋律贝斯（满足 `bass_version = accompaniment + generated_bass`）。
- [accompaniment.wav](melody_bass/accompaniment.wav)：全部非贝斯 stem 原始相对增益相加的伴奏，不含原曲 `bass` stem。
- [bass.gp](melody_bass/bass.gp)：由 `MelodyBassArranger` 的贝斯事件排出的四线贝斯谱（alphaTab 回读校验通过；本次示例为 18 个主旋律源音 → 18 个贝斯音，源音 MIDI 67–79 → 全局 −36 半音 → 贝斯 MIDI 31–43）。
- [melody.json](melody_bass/melody.json)：各候选旋律音轨的 Basic Pitch 候选统计、加权区间 DP 选出的主旋律路径、来源 `other`、源音高/时值/置信度/候选得分。
- [arrangement.json](melody_bass/arrangement.json)：主旋律来源、八度映射（`mode=global_octave_shift`, `global_octave_shift_semitones=-36`）、逐音源音高/贝斯音高/和弦标签与警告。
- [notes.json](melody_bass/notes.json)、[harmony.json](melody_bass/harmony.json)、[score.json](melody_bass/score.json)、[mix_report.json](melody_bass/mix_report.json)、[gp_validation.json](melody_bass/gp_validation.json)、[metadata.json](melody_bass/metadata.json)。

**提醒**：模式 C 从分离出的候选旋律音轨中用启发式上声部加权 DP 推断主旋律，再整体折叠到贝斯音区；不是人工扒谱，也可能把高音伴奏/泛音误当主旋律或漏音。它演示的是“把主旋律改写为贝斯”的完整真实链路与可核对报告，听感/准确性需人工试听评估；详见 [README](../README.md) 的模式 C 与已知限制。
