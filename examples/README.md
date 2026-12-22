# Music2Bass 示例产物

这些文件由运行中的真实 Music2Bass 服务（`scripts/start.ps1` 启动 FastAPI + 独立 SQLite 队列 worker）处理 [demo_band.wav](../samples/demo_band.wav) 得到，不是手写占位文件。生成命令：

```powershell
.venv\Scripts\python.exe scripts\build_examples.py --base-url http://127.0.0.1:8000
```

`demo_band.wav` 是 `scripts/generate_sample.py` 生成的原创合成乐队样带（20.55 秒，100 BPM，4/4，C–Am–F–G 两遍），不包含第三方录音。

> 从 v0.1.1 起，网站在线下载时文件名自动为「上传文件名去扩展名 + 乐器/用途后缀」（如 `demo_band_vocals.wav`、`demo_band_bass.wav`、`demo_band_bass_version.wav`、`demo_band_bass.gp`），各目录的 `metadata.json` 记录了服务返回的 `download_filename`。本目录中的示例文件仍以稳定的静态名称保存（`bass_version.wav`、`generated_bass.wav` 等），便于直接引用。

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
