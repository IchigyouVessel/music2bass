# 验证证据索引（v0.2.0）

本目录中的 JSON 与截图来自 2026-12-23 v0.2.0 的实际运行（在 v0.1.2 重建的 `.venv`/`node_modules` 环境中更新到 v0.2.0；模型权重复用上一轮新鲜下载并 SHA-256 校验过的本地备份，未重新下载）。模型仍是 Demucs `htdemucs_6s` + Basic Pitch ONNX，无新增权重。

- [real_models_report.json](real_models_report.json)：`scripts/test.ps1 -RealModels`（pytest 117.54 s，报告任务与 worker/persistence 总 114.72 s）。三种模式均经 API + 独立 worker 真实执行，并在新 app 实例重启后回读：
  - 模式 A：33.509 s（separating 27.683 s，shifts=2；transcribing 3.780 s；36 attacks；GP 496 条回读断言）；`separation.shifts=2, overlap=0.25, quality_profile=enhanced_shift_ensemble`。
  - 模式 B：32.838 s（separating 26.404 s；analyzing 5.283 s；synth+mix 0.077+0.263 s；17 attacks；GP 256 条）；`harmony_confidence=0.954899`（v0.1.2 为 0.72231），`chroma_source=non_bass_harmonic_stems`，和弦仍为 C–Am–F–G×2。
  - 模式 C：36.440 s（separating 27.230 s；analyzing 5.416 s；transcribing 2.510 s；arranging 0.003 s；GP 332 条）；主旋律来源 `other`，17 个源旋律音 MIDI 69–79 → 全局 −36 半音 → 17 个贝斯音 MIDI 33–43（A1–G2），全部 `role=melody`；`bass.gp`/三个 WAV/mix report 与实际音符全部校验通过。
- [browser_e2e_report.json](browser_e2e_report.json)：`scripts/test.ps1 -Browser`（pytest 120.31 s，报告进程内 119.37 s；无外部请求、无控制台错误、无页面异常）。三种模式均真实浏览器上传、渲染 alphaTab、测试橙色谱线竖线：
  - 竖线为 `.at-cursor-beat`，约 3px 宽、覆盖当前谱表高度约 92–93px，橙色渐变背景、opacity=1；播放约 0.35 s 后坐标移动；暂停停留、停止隐藏；不存在旧水平 `#tab-progress-bar`。
  - 模式 A upload→可渲染 35.80 s，跳转至首音中点显示 `C2 · 第 1 小节 · 第 1.75 拍 · A1 弦 · 3 品`；模式 B 25.38 s；模式 C 24.42 s，播放时显示 `E2 · 第 1 小节 · 第 2 拍 · D2 弦 · 2 品 · C 和弦 · 主旋律改编`。
  - 模式 C 浏览器轮次：来源 `other`，18 个源旋律音 → 18 个贝斯音，−36 半音，MIDI 33–43；候选得分 piano 2.0149 / guitar 0.2965 / other 34.9158；实际下载 `demo_band_melody.json` 与 `demo_band_arrangement.json`（debug chip）并解析成功。
  - 原有下载/A-B 实时切换、重排 r2 的 120 BPM + 3/4 GPIF 检查、音频 DOM 保持、刷新 `?job=` 恢复全部通过。
- [separation_quality_report.json](separation_quality_report.json)：在合成样带已知内部 ground-truth 上的 Demucs 基准（同一 CPU、单 fixture）：旧默认 shifts=1/overlap=.25 → bass SI-SDR 16.558 dB、drums 18.738 dB、13.60 s；新默认 shifts=2/overlap=.25 → bass 16.880 dB（+0.322 dB）、drums 18.835 dB（+0.097 dB）、18.13 s；shifts=2/overlap=.5 → bass 16.988 dB、drums 18.739 dB、25.69 s（未选为默认）。仅单合成 fixture，bass/drums 指标，不代表商业曲目主观质量。
- 截图：[e2e_00_upload.png](e2e_00_upload.png)（三模式上传卡）、[e2e_01_mode_a_score.png](e2e_01_mode_a_score.png)（模式 A 橙色谱线竖线 + 当前音符）、[e2e_02_mode_a_result.png](e2e_02_mode_a_result.png)、[e2e_03_mode_b_ab.png](e2e_03_mode_b_ab.png)、[e2e_04_mode_b_score.png](e2e_04_mode_b_score.png)（模式 B 竖线播放）、[e2e_05_mode_b_result.png](e2e_05_mode_b_result.png)、[e2e_06_mode_c_score.png](e2e_06_mode_c_score.png)（模式 C 主旋律 Bass 谱面 + 竖线 + 主旋律改编标签）、[e2e_07_mode_c_result.png](e2e_07_mode_c_result.png)（模式 C 结果/来源/映射/下载区）、[mobile_tab_player.png](mobile_tab_player.png)（390px 移动端橙色谱线竖线与模式 C 当前音符面板，无横向溢出）。

测试使用 Chrome：`C:\Program Files\Google\Chrome\Application\chrome.exe`；本机没有 Guitar Pro 8，未用 GP8 桌面程序打开验证。完整步骤、测试清单与限制见仓库根 [README](../../README.md)。
