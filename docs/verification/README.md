# 验证证据索引（v0.1.2）

本目录中的 JSON 与截图来自 2026-12-22 v0.1.2 重装环境后的实际运行。该轮重新创建了 `.venv` 并安装锁定的 83 个 Python 包和 `@coderline/alphatab@1.9.0`，重新复制 alphaTab/SoundFont 静态资源；模型权重在 Hugging Face 重新下载时本次网络停在 0 字节，因此复用了上一轮全新下载并通过 SHA-256 校验后备份的本地 `models/`（`nmp.onnx` 230,444 字节、`5c90dfd2.safetensors` 54,885,744 字节），随后 `setup.ps1 -SkipNode -SkipModels` 完成剩余步骤。模型权重未改，完整步骤与最终数字见仓库根 [README](../../README.md)。

- [real_models_report.json](real_models_report.json)：`scripts/test.ps1 -RealModels` 的报告（pytest 62.67 s，任务链路整体 60.60 s）。模式 A 阶段耗时合计 34.788 s（separating 28.799 s、transcribing 4.502 s、scoring 0.001 s、exporting 0.319 s；34 个谱面音、464 条 alphaTab 回读断言、GPIF 8.1.3）；模式 B 合计 19.471 s（separating 14.353 s、analyzing 4.076 s、synth 0.068 s、mixing 0.303 s、scoring 0.000 s、exporting 0.304 s；17 个贝斯音、9 根音 + 8 五度、256 条回读断言）。报告断言上传 `demo_band.wav` 后的下载名：`demo_band_vocals.wav`、`demo_band_bass.wav`（模式 B 新贝斯独奏）、`demo_band_bass_version.wav`、`demo_band_accompaniment.wav`、`demo_band_bass.gp` 等，并明确 `guitar_pro_8_desktop_tested=false`。
- [browser_e2e_report.json](browser_e2e_report.json)：`scripts/test.ps1 -Browser` 的报告（pytest 62.42 s，报告进程内 59.73 s，Playwright headless Chrome，无外部请求、无控制台错误/页面异常）。
  - 模式 A 上传→四线谱可渲染 21.24 s；Tab 空闲状态显示“待播放 / 准备就绪 / 共 9 小节 · 40 个记谱音符”，`aria-valuenow=0`、填充 `0%`、8 个小节刻度。播放中 `aria-valuenow=8.3`、填充/滑块 `8.3%`、显示“正在演奏 C2 · 第 1 小节 · 第 3.5 拍 · A1 弦 · 3 品”。暂停后拖到第一个音符中点（4.9%）显示“已暂停 C2 · 第 1 小节 · 第 2 拍 · A1 弦 · 3 品”，填充/滑块 4.9%。停止后归零并恢复“待播放 / 准备就绪”。
  - 模式 B 上传→四线谱可渲染 12.97 s；Tab 播放中显示“正在演奏 C2 · 第 1 小节 · 第 2 拍 · A1 弦 · 3 品 · C 和弦根音”，`aria-valuenow=7.1`、填充/滑块 7.1%、光标 DOM 存在；暂停后拖到第一个音符中点（5.6%）仍显示该音符，并标记“已暂停”。
  - 两种模式还验证了本地 SoundFont 音色加载、播放/暂停、1.5× 速度切换、跳转与停止；模式 B 验证 A/B 音频切换与暂停切换、页面重排 120 BPM/3/4 后新下载 `.gp` 的 GPIF 检查、音频 DOM 未变、新谱面播放器重新就绪，以及带 `?job=` 新页面恢复且 Tab 播放器可用。
- 截图：[e2e_00_upload.png](e2e_00_upload.png)（上传/模式选择）、[e2e_01_mode_a_score.png](e2e_01_mode_a_score.png)（模式 A 四线谱 + Tab 进度条 + 当前音符）、[e2e_02_mode_a_result.png](e2e_02_mode_a_result.png)（模式 A 结果）、[e2e_03_mode_b_ab.png](e2e_03_mode_b_ab.png)（Bass Version A/B）、[e2e_04_mode_b_score.png](e2e_04_mode_b_score.png)（Bass Version 四线谱正在演奏）、[e2e_05_mode_b_result.png](e2e_05_mode_b_result.png)（重排后 120 BPM / 3/4 结果与下载区）、[mobile_tab_player.png](mobile_tab_player.png)（390px 移动端 Tab 演奏、进度条与当前音符面板，无横向溢出）。

测试使用 Chrome：`C:\Program Files\Google\Chrome\Application\chrome.exe`；本机没有 Guitar Pro 8，未用 GP8 桌面程序打开验证。

