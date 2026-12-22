# 验证证据索引

本目录中的 JSON 与截图均来自 2026-12-22 干净重装之后（新建 `.venv`、`node_modules`、`models`，重新下载并校验权重）的实际运行：

- [real_models_report.json](real_models_report.json)：`scripts/test.ps1 -RealModels` 的报告（pytest 81.94 s）。模式 A 阶段耗时合计 45.807 s（首次冷启动 separating 38.002 s、transcribing 5.890 s）；模式 B 合计 25.020 s（separating 17.778 s、analyzing 5.984 s、synth 0.081 s、mixing 0.362 s）。报告同时记录健康检查、逐阶段历史、和弦/生成/混音/GP 校验和产物大小，并明确 `guitar_pro_8_desktop_tested=false`。
- [browser_e2e_report.json](browser_e2e_report.json)：`scripts/test.ps1 -Browser` 的报告（pytest 77.71 s，Playwright headless Chrome，无外部请求、无控制台错误/页面异常）。记录两种模式真实浏览器上传→等待真实 worker→原生播放器播放→alphaTab SVG 渲染→下载；模式 B A/B 播放中与暂停中切换的 currentTime/暂停状态；页面重排 120 BPM、3/4 后新下载 `.gp` 的 GPIF 检查与音频 DOM 未变；以及带 `?job=` 新页面恢复。
- 截图：[e2e_00_upload.png](e2e_00_upload.png)（上传/模式选择）、[e2e_01_mode_a_score.png](e2e_01_mode_a_score.png)（模式 A 四线谱）、[e2e_02_mode_a_result.png](e2e_02_mode_a_result.png)（模式 A 结果）、[e2e_03_mode_b_ab.png](e2e_03_mode_b_ab.png)（Bass Version A/B）、[e2e_04_mode_b_score.png](e2e_04_mode_b_score.png)（Bass Version 四线谱）、[e2e_05_mode_b_result.png](e2e_05_mode_b_result.png)（重排后 120 BPM / 3/4 结果与下载区）。

测试使用 Chrome：`C:\Program Files\Google\Chrome\Application\chrome.exe`；本机没有 Guitar Pro 8。完整硬件/版本/命令/结果和人工 GP8 验收清单见仓库根 [README](../../README.md)。

