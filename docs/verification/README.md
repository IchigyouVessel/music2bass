# 验证证据索引（v0.1.1）

本目录中的 JSON 与截图来自 2026-12-22 v0.1.1 干净重装之后（新建 `.venv`、`node_modules`、`models`，重新下载并校验权重）的实际运行：

- [real_models_report.json](real_models_report.json)：`scripts/test.ps1 -RealModels` 的报告（pytest 91.96 s，任务链路整体 88.64 s）。模式 A 阶段耗时合计 51.809 s（首次冷启动 separating 42.829 s、transcribing 7.002 s、exporting 0.454 s，34 个谱面音、472 条 alphaTab 回读断言）；模式 B 合计 27.438 s（separating 20.838 s、analyzing 5.429 s、synth 0.068 s、mixing 0.331 s、exporting 0.349 s，17 个贝斯音、256 条回读断言）。报告还断言上传 `demo_band.wav` 后的下载名：`demo_band_vocals.wav`、`demo_band_bass.wav`（模式 B 新贝斯独奏）、`demo_band_bass_version.wav`、`demo_band_accompaniment.wav`、`demo_band_bass.gp` 等，并明确 `guitar_pro_8_desktop_tested=false`。
- [browser_e2e_report.json](browser_e2e_report.json)：`scripts/test.ps1 -Browser` 的报告（pytest 91.51 s，报告进程内 87.10 s，Playwright headless Chrome，无外部请求、无控制台错误/页面异常）。记录两种模式真实浏览器上传→等待真实 worker→原生播放器播放→alphaTab SVG 渲染→**本地 SoundFont Tab 演奏预览**（播放状态、进度前进、1.5× 速度切换、暂停、拖动进度条、停止归零、模式 B 光标 DOM）→以新文件名下载 `demo_band_stems.zip`、`demo_band_bass.gp`、`demo_band_bass_version.wav`、`demo_band_bass.wav`、`demo_band_accompaniment.wav`；模式 B A/B 播放中与暂停中切换的 currentTime/暂停状态；页面重排 120 BPM、3/4 后新下载 `.gp` 的 GPIF 检查、音频 DOM 未变、新谱面播放器重新就绪；以及带 `?job=` 新页面恢复且 Tab 播放器可用。
- 截图：[e2e_00_upload.png](e2e_00_upload.png)（上传/模式选择）、[e2e_01_mode_a_score.png](e2e_01_mode_a_score.png)（模式 A 四线谱 + Tab 演奏控件）、[e2e_02_mode_a_result.png](e2e_02_mode_a_result.png)（模式 A 结果）、[e2e_03_mode_b_ab.png](e2e_03_mode_b_ab.png)（Bass Version A/B）、[e2e_04_mode_b_score.png](e2e_04_mode_b_score.png)（Bass Version 四线谱正在演奏）、[e2e_05_mode_b_result.png](e2e_05_mode_b_result.png)（重排后 120 BPM / 3/4 结果与下载区）、[mobile_tab_player.png](mobile_tab_player.png)（390px 移动端 Tab 演奏控件）。

测试使用 Chrome：`C:\Program Files\Google\Chrome\Application\chrome.exe`；本机没有 Guitar Pro 8。完整硬件/版本/命令/结果和人工 GP8 验收清单见仓库根 [README](../../README.md)。

