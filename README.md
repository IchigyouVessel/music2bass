# Music2Bass

本地三模式音乐工作台：上传一段音频，可以拆成六条独立音轨并转录原贝斯（模式 A），用一条和声规则型贝斯线替换原低音层（模式 B），或者把歌曲的主旋律提取出来、折叠到四弦贝斯音区，生成**主旋律 Bass 改编版**（模式 C）。页面内直接试听、A/B 对比、用本地音色**演奏四线 Tab**（橙色谱线竖线在谱面上移动）、重排谱面并下载 `.gp`；下载文件名自动为「上传文件名去扩展名 + 乐器/用途后缀」。

> **当前验证状态摘要（v0.2.0）**：快速测试 **43 passed**；真实模型三模式测试 **1 passed**（Demucs `htdemucs_6s` + Basic Pitch ONNX，真实 worker 进程）；无前端构建的 Playwright 浏览器 E2E **1 passed**（三种模式上传、模式 C 主旋律贝斯改编、Tab 演奏时橙色谱线竖线在谱面上移动、当前音符/小节/弦/品实时指示、上传文件名+乐器名下载）；Guitar Pro 8 桌面程序**未安装，因此没有用 GP8 实际打开验证**；全部 `.gp` 通过 alphaTab 1.9.0 重新加载与独立 ZIP/GPIF 检查。自动生成/混音的主观听感仍需人工用耳朵验收，本环境只完成了真实播放器播放、Tab 合成器演奏、A/B 状态同步、PCM/能量/频谱/事件/峰值等自动验证。分轨质量改进有合成 ground-truth 基准，模式 B 和弦置信度有真实样本前后对比；没有商业曲目/主观听感指标。

## 入口与产物

- Web 前端入口：[frontend/index.html](frontend/index.html)，由后端 `/` 直接托管；纯原生 HTML5 + CSS + JavaScript，无 React/Vue/Angular，无前端构建。
- 示例输入：[samples/demo_band.wav](samples/demo_band.wav)（本仓库脚本生成的原创合成乐队样带，20.55 秒，100 BPM，4/4，C–Am–F–G 两遍；无第三方录音版权）。
- 示例交付物（由真实服务与真实 worker 生成）：
  - 模式 A：[examples/stems/bass.gp](examples/stems/bass.gp)、[examples/stems/stems.zip](examples/stems/stems.zip)、[examples/stems/notes.json](examples/stems/notes.json)、[examples/stems/score.json](examples/stems/score.json)、[examples/stems/gp_validation.json](examples/stems/gp_validation.json)
  - 模式 B：[examples/bass_remix/bass_version.wav](examples/bass_remix/bass_version.wav)、[examples/bass_remix/generated_bass.wav](examples/bass_remix/generated_bass.wav)、[examples/bass_remix/accompaniment.wav](examples/bass_remix/accompaniment.wav)、[examples/bass_remix/bass.gp](examples/bass_remix/bass.gp)、[examples/bass_remix/harmony.json](examples/bass_remix/harmony.json)、[examples/bass_remix/mix_report.json](examples/bass_remix/mix_report.json)
  - 模式 C：[examples/melody_bass/bass_version.wav](examples/melody_bass/bass_version.wav)、[examples/melody_bass/generated_bass.wav](examples/melody_bass/generated_bass.wav)、[examples/melody_bass/accompaniment.wav](examples/melody_bass/accompaniment.wav)、[examples/melody_bass/bass.gp](examples/melody_bass/bass.gp)、[examples/melody_bass/melody.json](examples/melody_bass/melody.json)、[examples/melody_bass/arrangement.json](examples/melody_bass/arrangement.json)、[examples/melody_bass/notes.json](examples/melody_bass/notes.json)
  - 汇总：[examples/report.json](examples/report.json)；每个目录的 `metadata.json` 记录任务 ID、真实阶段耗时、警告、模型和产物清单。
- 验证证据：[docs/verification/](docs/verification/) 中有真实模型测试报告、浏览器 E2E 报告和浏览器截图。

## 三种模式实际怎么工作

### 模式 A：分离音轨（`mode=stems`）

状态序列：`queued → separating → transcribing → scoring → exporting → succeeded`（任一阶段可 `failed`）。

1. **上传与校验**：`POST /api/jobs` 流式校验大小上限（默认 50 MB），用随锁安装的 FFmpeg 7.1 将文件**完整解码**为 44.1 kHz、立体声、16-bit PCM 的 `original.wav`；采样长度需在 1 秒–5 分钟之间。只有扩展名或损坏的文件会返回可读错误，不创建任务。
2. **真实六轨分离（v0.2.0 增强）**：独立 worker 进程从 SQLite 队列认领任务，调用 Demucs 4.1.0 的 `htdemucs_6s`（Hugging Face `adefossez/HTDemucs-6s`，权重存本机 `models/demucs_hf`）。默认使用 **两次随机移位集成（`shifts=2`、`overlap=0.25`，固定随机种子 0）**，由 Demucs 平均两次移位推理以降低分离噪声；`processing` 元数据中的 `separation` 记录 `shifts/overlap/quality_profile=enhanced_shift_ensemble`。保存**全部六条**原始增益 stem：`vocals`、`drums`、`bass`、`guitar`、`piano`、`other`，逐条检查存在、PCM16/44.1 kHz/双声道、采样长度与原曲一致。若任一原始 stem 峰值超过 0.98，只对所有 stem 统一乘同一系数避免 PCM16 削波，相对增益不变。`stems.zip` 打包这六条 WAV。质量基准见下文“分离与改写质量改进”。
3. **真实贝斯转录**：在 `stems/bass.wav` 上运行 Basic Pitch 0.4.0 的 ICASSP 2022 ONNX 模型（`nmp.onnx`，ONNX Runtime CPU）。模型封装在 `music2bass/transcription.py`，可整体替换。推理使用可配置的 onset/frame 阈值与 60 ms 最短音长；之后按可配置置信度、力度和四弦音域 `E1–G4`（MIDI 28–67）过滤并记录各类过滤数量。
4. **单音目标线**：45 ms 内的近同拍音符视为一个同时发声簇，只保留最适合低音线的一个（低音区适配度 > 置信度 > 时值），其余写入 `POLYPHONIC_NOTES_REMOVED`；与前音重叠的下一音会收短前音尾并写 `OVERLAPPING_NOTES_RESOLVED`，被舍弃事件明细持久化。不会静默丢音。
5. **无可记谱贝斯**：如果 bass 轨接近静音，或过滤/单音化后没有任何音符，任务在 `transcribing` 阶段失败，错误码 `NO_BASS_DETECTED`，消息建议改用「主旋律改成贝斯」或「改写为 Bass Version」；不会生成 `bass.gp` 或空谱来冒充成功。
6. **默认定速排谱**：模式 A 不做节拍/和弦分析，转录目标事件先按 **100 BPM、4/4、最近十六分音符网格**排谱（`RESCORE_DEFAULT_GRID` 警告），随后可只重排谱面。`notes.json` 是不可变的目标事件源；量化后同网格碰撞会按置信度/时值/音高择优并记录 `QUANTIZATION_COLLISION_RESOLVED`，因此最终谱面音符数可能略少于 `notes.json` 事件数，结果和报告中会保留警告与来源数量。

### 模式 B：改写为 Bass Version（`mode=bass_remix`）

状态序列：`queued → separating → analyzing → generating_bass → mixing → scoring → exporting → succeeded`（任一阶段可 `failed`）。

1. **分轨**：与模式 A 共用同一真实 `htdemucs_6s` 六轨分离阶段。之后只把**非贝斯 stem**（`vocals`、`drums`、`guitar`、`piano`、`other`，以及模型可能给出的其他轨）送入伴奏与混音；`bass` stem 被明确排除。
2. **节拍与和声分析（`analyzing`，v0.2.0 增强）**：用 librosa 0.11：
   - **节拍/下拍重音仍从完整原曲预览**用 `beat_track` 跟踪拍点 → 最小二乘拟合恒定节拍间隔 → 取整为整数 BPM（Guitar Pro 谱面不支持小数速度），首拍为拟合截距；
   - 下拍相位由「onset 强拍重音 + 拍间 chroma 和声变化」联合评分，在 4 个相位中选一个；
   - 单拍号固定 **4/4**、单一恒定 BPM；不处理变速、变拍、自由速度、摇摆或三连音；这些假设写入 `harmony.json` 并产生 `CONSTANT_TEMPO_TIME_ASSUMED` 警告；
   - **和弦/调性色度改用分离后的非贝斯、非鼓谐波 stem 混合**（`vocals+guitar+piano+other`，`chroma_source=non_bass_harmonic_stems`；失败/静音时回退原曲并在 `analysis.chroma_source_fallback` 记录）。这避免旧贝斯和鼓错误地左右和弦性质/根音；节拍仍来自完整混音保持鼓点稳定。`chroma_cqt` + 24 个大小三和弦模板余弦相似度 + **按调性置信度加权的调内三和弦先验**（根/三/五音在估计调内小幅加分）+ Viterbi 平滑（stay bonus 0.085）；4/4 下以半小节（2 拍）为时窗；输出带 `start_sec/end_sec/root/root_pc/quality/symbol/confidence` 的连续和弦分段；调性用 24 个 Krumhansl 调性轮廓相关估计。真实合成样带的和弦平均置信度由 v0.1.2 的约 0.722 提升到约 **0.955**，仍识别为 C–Am–F–G 循环（详值见 `docs/verification/real_models_report.json`）。
   - **置信度策略**：平均和弦置信度 ≥ 0.5 为正常路径；< 0.5 但调性中心可靠（调性置信 ≥ 0.45、调性轮廓相关 ≥ 0.45、领先优势 ≥ 0.015）时，退化为每小节调性主和弦的保守根音/五度路径，置 `conservative_mode=true` 并写入显著的 `LOW_HARMONY_CONFIDENCE`；两者都不可靠时明确失败 `HARMONY_UNRELIABLE`，不生成结果。
3. **确定性规则编配（`generating_bass`）**：`music2bass/bassline.py` 的 `BasslineGenerator`，无随机数、无付费 API、无生成式模型：
   - 每个小节强拍、以及小节内每个和弦变化处，都发出当前和弦的根音；
   - 持续和弦在小节中间拍发出五度；长音中间不会出现无依据的离调和弦外音；
   - 根音统一选在 `E1–D#2`（MIDI 28–39，十二平均律所有根音都可演奏的低音区），五度为根音 + 7 半音，全部落在标准四弦贝斯可演奏范围内（最终指法还会验证）；
   - 事件直接写入 `notes.json`（`source="BasslineGenerator"`，带 `role/rule/chord_symbol` 等）；**同一批事件直接送入合成器与排谱**，不先合成再反扒。
4. **本地合成与安全混音（`mixing`）**：
   - 合成器 `music2bass/synth.py`：归零相位的加法振荡器（谐波权重 1.0/0.34/0.17/0.08）→ `tanh` 软饱和 → 独立音符 ADSR 包络 → 1700 Hz 四阶（2 阶节 ×2）低通 → 全局峰值归一到 0.65。采样率 44.1 kHz，参数全部固定、无随机、可复现。
   - 伴奏 `accompaniment.wav`：把所有非贝斯 stem **按原始相对增益相加（每轨单位增益）**，仅允许对整体乘统一增益；不重采样单轨、不变调、不改变时长、不 EQ。
   - 混音 `bass_version.wav`：`accompaniment + 新贝斯`（按最终交付增益逐样本相加，PCM16 量化后误差 < 4/32768）。混音前检查低频相位相关；若低于 −0.35 则整体反转新贝斯极性并记录警告。新贝斯自动增益以“伴奏 RMS 的 32%（约 −9.9 dB）”为目标，并受单轨峰值上限 0.72 约束；若叠加峰值将超过 0.94（约 −0.54 dBFS），则对伴奏与新贝斯**同时**乘统一整体增益，因此相对平衡不变、没有硬削波。原 `bass` stem 从不进入 `accompaniment` 或 `bass_version`。
   - 自动验证交付的 PCM16 文件：有效 PCM、44.1 kHz、双声道、采样帧数与输入一致、三者非静音、峰值安全、`generated_bass` 在每个生成事件起音附近都有能量，且写盘后仍满足 PCM 加法恒等式；任何一项失败任务即 `failed`，不会把分轨重命名冒充 Bass Version。`mix_report.json` 记录所有增益、峰值、RMS、相位相关、事件检查和文件校验。
   - 注：`generated_bass.wav` 是**最终混音增益下**的新贝斯单轨（因此单独试听时比伴奏轻约 10 dB，这是正常混音分轨电平）；三者严格满足加法关系。

### 模式 C：主旋律改成贝斯（`mode=melody_bass`，v0.2.0 新增）

状态序列：`queued → separating → analyzing → transcribing → arranging → mixing → scoring → exporting → succeeded`（任一阶段可 `failed`）。

1. **分轨**：与模式 A/B 共用增强版 `htdemucs_6s`（`shifts=2`）。只把旋律候选音轨送去转录：`vocals`、`piano`、`guitar`、`other`；`drums` 与旧 `bass` 不参与主旋律提取。非贝斯 stem 仍全部进入伴奏/混音（原 `bass` 明确排除）。
2. **节拍与和声（`analyzing`）**：使用与模式 B 相同的增强节拍/和声分析（节拍来自原曲，chroma 来自非贝斯谐波 stem + 调内三和弦先验）。模式 C 的主旋律提取不依赖和弦正确性，因此该模式把和弦/调性阈值设为 0：和弦只作为可选标签；当 `harmony_confidence < 0.5` 时不把和弦标签附到音符并写 `MELODY_HARMONY_LOW_CONFIDENCE` 警告，仍可用节拍网格完成改编。
3. **主旋律候选提取（`transcribing`）**：对每个达到能量门槛的旋律音轨单独运行 Basic Pitch ONNX（`onset=0.45`、`frame=0.28`、最短 70 ms、MIDI `55–88` 即 G3–E6、confidence ≥ 0.28、velocity ≥ 24，`melodia_trick=True`）。候选音轨 RMS 门槛为 `max(2e-4, 2% × 最强旋律 stem RMS)`；能量太低的 stem 被跳过并在 `melody.json.excluded` 写明原因，全静音时写 `MELODIC_STEMS_SILENT` 并由编排阶段明确失败 `NO_MELODY_DETECTED`（不会输出空谱）。每个 stem 的候选音符数、原始事件数、RMS、得分写入 `melody.json`；真实样带中选择 `other`（其他伴奏），因为它是实际承载主旋律/旋律混合的最强来源。
4. **上声部主旋律推断**：Basic Pitch 是多音模型，直接输出和弦/伴奏/泛音。`music2bass/melody.py` 对每个 stem 的旋律候选先合并相邻同音高碎片，再用**加权区间动态规划**选一条非重叠的连贯旋律线：以置信度、时值（0.65 次幂）和上声部音区权重（每高一个八度权重 ×`2^1.5`）为收益，对高于 `A5`（MIDI 81）的疑似八度泛音乘 0.5 惩罚，并奖励与上一音同音高/小音程的连续性。各候选 stem 的最高分路径比较，最高分者为“主旋律来源”。输出 `melody.json.selected_notes`（源音高/时值/置信度）与 `candidate_scores`。这是启发式自动扒谱，不是 Demucs 分轨或人工校对。
5. **贝斯音区改编（`arranging`）**：将主旋律 MIDI 按十二平均律移调到一个八度以内的全局移调，使其落在 `E1–G3`（MIDI 28–55），并尽量靠近 `E2`（40）；若原旋律跨度超过 27 半音，则逐音做八度折叠并写 `MELODY_OCTAVE_FOLDED`（可能出现跳进）。保留原有音程/节奏轮廓；音高类别不变，不加入和弦根音/五度填充，不改变速度/时长。样例：`other` 的主旋律源 MIDI `69–79`（A4–G5）全局下移 **−36 半音**，改编为贝斯 MIDI `33–43`（A1–G2），每个改编音同时记录 `melody_source_midi/string/fret/role="melody"` 与可选和弦标签。最终输出 16–18 个左右的旋律贝斯音（随 Demucs 随机移位/转录片段有少量波动），全部经指法 DP 分配到四弦标准定弦。
6. **混音与交付**：同一批改编后的事件写入 `notes.json`（`source="MelodyBassArranger"`, `role="melody"`）→ 本地合成器渲染新贝斯 → 与全部非贝斯 stem 按原有增益安全混音 → `bass_version.wav`、`generated_bass.wav`、`accompaniment.wav`；`bass.gp`/`score.json`/`gp_validation.json` 由同一事件排谱和回读。额外留下 `melody.json`、`arrangement.json` 供核对来源与映射；下载名遵循文件名规则（如 `demo_band_melody.json`、`demo_band_arrangement.json`、`demo_band_bass.wav`）。警告 `MELODY_BASS_ARRANGED` 概括来源、音符数与音区；结果页显著展示“主旋律自动改编初稿，可试听后下载”。
7. **只重排谱面**：模式 C 同享 `rescore`（只改 `score.json`/`bass.gp`/验证报告，不改任何音频、`notes.json`、`melody.json`、`arrangement.json`）。

### 三种模式共用：量化、四弦指法、`.gp` 导出与回读

- 统一分辨率：`PPQ=960`，十六分音符 = 240 tick；`score.json` 包含 BPM、拍号、小节、每小节事件（含生成的休止）、事件小节内位置/时值、MIDI、内部弦索引、品位、延音组、跨小节/时值拆分连音线、警告和版本信息。
- 起音与时值量化到最近十六分网格，最小时值十六分；跨小节延音拆成带 `tie_from_prev/tie_to_next` 的分段；所有间隙生成休止，逐小节验证时值之和 == 小节长度；同网格碰撞/量化重叠会记录警告。
- 指法：标准四弦贝斯从低到高 `E1=28, A1=33, D2=38, G2=43`（`string_index=0` 是 E1 粗弦，`3` 是 G2 细弦）；候选品位 `0..max_fret`（默认 24）必须满足 `open_midi[string_index] + fret == midi`。全序列用确定性的动态规划/Viterbi 选指法，权重集中在 `FingeringConfig`（换把每品 1.0、换弦 3.0、超过 4 品跨度 0.5/品、高于 5 品高把位 0.25/品、空弦奖励 −0.1）。超范围默认 `OUT_OF_RANGE_NOTES` 错误并列出具体音符；只有请求显式 `octave_up: true` 才逐音升八度、记录 `OCTAVE_UP_APPLIED` 且不改写 `notes.json`。
- **alphaTab 1.9.0（Node CLI）导出**：`score.json → alphaTex（\tuning G2 D2 A1 E1、\staff{score tabs}、\clef bass、逐拍弦品/休止/连音线）→ ScoreLoader → Gp7Exporter → bass.gp`。alphaTab 文本/模型内部弦号与最终 GP 回读映射均在代码里显式换算并验证；GPIF 容器内定弦为低到高 `28 33 38 43`，alphaTab 回读 `staff.tuning` 为高到低 `[43,38,33,28]`，两者是同一套标准定弦。
- **导出后独立校验**：Node 用 alphaTab 重新加载生成的 `.gp`，断言 1 条轨、1 个 staff、4 根弦、标准定弦、`showTablature=true`、`showStandardNotation=true`、非打击乐、速度、拍号、小节数，以及**逐拍**时值、休止、品位、弦号、真实 MIDI 音高（`fret + tuning == midi`）、连音目标标志与攻击数量都与 `score.json` 展开一致；Python 再用 `zipfile + ElementTree` 检查 ZIP 完整性、`Content/score.gpif`、`GPIF` 根、`GPVersion 8.x`、一条 GPIF Track、Tuning Pitches 与 Instrument=Bass。校验失败任务不会成功。`gp_validation.json` 保存完整检查明细。
- **`POST /api/jobs/{id}/rescore`**：请求 `{bpm, time_signature, max_fret?, octave_up?}`。只读既有 `notes.json`，重新量化、重算指法、写 `score.json` 并导出/回读新的 `bass.gp`、刷新谱面产物；**不运行**分离、转录、和弦分析或混音，也不写 `notes.json` 或任何音频。接口用每任务锁串行化、先写临时文件、所有校验通过后再原子替换公开谱面；失败保留旧 `.gp`。响应结果带 `rescore_notice: "仅重排谱面，不改变已生成音频，notes.json 未被改写。"`、新 `score_revision`；`processing.json`、阶段历史、音频哈希与 `notes.json` bytes/mtime 均保持不变（测试断言）。

## 分离与改写质量改进（v0.2.0）

- **分离：默认启用双移位集成**。`Settings.demucs_shifts` 默认从 1 改为 **2**（`M2B_DEMUCS_SHIFTS=2`，`overlap=0.25` 不变），并在推理前固定 `torch.manual_seed(0)` 以保证可复现；对 20.55 秒原创样带用 `generate_sample.render_demo()` 的内部 ground-truth 分轨做基准（CPU，20.55 秒合成信号，取最优标量后的单声道 SI-SDR）：
  
  | 配置（htdemucs_6s） | bass SI-SDR / 相关 | drums SI-SDR / 相关 | 推理时间 |
  |---|---|---|---:|
  | shifts=1, overlap=0.25（旧默认） | 16.558 dB / 0.9889 | 18.738 dB / 0.9933 | 13.60 s |
  | **shifts=2, overlap=0.25（新默认）** | **16.880 dB / 0.9897（+0.322 dB）** | **18.835 dB / 0.9934（+0.097 dB）** | 18.13 s（约 1.33×） |
  | shifts=2, overlap=0.5 | 16.988 dB / 0.9899 | 18.739 dB / 0.9933 | 25.69 s（约 1.9×） |
  
  overlap=0.5 的额外收益较小且显著增加耗时，故默认用 `shifts=2, overlap=0.25`；仍可通过环境变量调优，基准可用 `scripts/benchmark_separation.py` 重跑。基准（含局限说明）在 [docs/verification/separation_quality_report.json](docs/verification/separation_quality_report.json)。这是单个合成 fixture，只量化 bass/drums 与其对应 ground-truth，不代表商业录音上的绝对质量；最终听感仍需人工验收。真实模型报告中三个模式均记录 `shifts=2/quality_profile=enhanced_shift_ensemble`，真实运行的 separating 耗时约 23–28 秒/模式（本机 CPU，暖缓存后）。
- **模式 B 改写：先净化和声来源，再用和弦先验**。色度改从非贝斯/非鼓的谐波 stem 混合提取，节拍仍用完整原曲；识别时加入按调性置信度加权的调内三和弦先验。同一真实样带运行中 `harmony_confidence` 从 v0.1.2 的 **0.72231** 提升到 **0.954899**，8 个和弦分段仍准确为 `C, Am, F, G, C, Am, F, G`（起始/结束边界保持在 3.0/5.4/7.8/… 秒），调性 C major / 置信 1.0。详见 [real_models_report.json](docs/verification/real_models_report.json) 的 `bass_remix` 段。
- **“改写不准确”的主旋律方案**：新增模式 C 让贝斯线跟随真实主旋律轮廓（`other`/`vocals`/`piano`/`guitar` 候选经 DP 选上声部、保留时值与音高类别、整体八度映射到贝斯音区），而不是只按和弦根音/五度生成。真实样带上模式 C 从 `other` 选出 17 个主旋律音（MIDI 69–79），整体 −36 半音映射为 A1–G2 的 17 个可演奏贝斯音，全部经 alphaTab 回读；同时保留 A/B 对比让用户检查。模式 B 的和弦根音/五度规则仍保留作为快速简单版；两者都是**自动初稿，不宣称人工扒谱/商业级准确度**。没有使用生成式模型、也没有替换/新增下载模型。
- **模型/数据规模未变**：仍然是 Demucs `htdemucs_6s` + Basic Pitch ONNX；没有新增权重文件或第三方服务。改进集中在推理配置、色度来源/先验、新增主旋律候选与改编算法、以及可解释的报告字段。

## 安装与启动（Windows PowerShell）

### 最简单：双击 `music2bass.bat`

直接双击仓库根目录的 [music2bass.bat](music2bass.bat) 即可：

- 本地环境或模型缓存不完整时，自动运行 `scripts\setup.ps1` 完成安装/下载/校验；
- 启动 FastAPI 与独立 worker，确认 `/health` 为 `ok` 后自动打开 `http://127.0.0.1:8000/`；
- 服务已经在运行时再次双击只会重新打开页面，不会重复启动进程；
- 启动完成后黑色窗口约 5 秒自动关闭；如失败会停住并显示排查命令与日志位置；
- 停止服务：在仓库目录打开命令行运行 `music2bass.bat stop`（或在 PowerShell 运行 `scripts\stop.ps1`）。

可选：`music2bass.bat --no-browser` 只启动不打开浏览器；`M2B_PORT=8010` 环境变量可换端口。批次文件已用 UTF-8（无 BOM）+ CRLF 保存，并实测“启动 → 重复运行 → `stop`”均返回 0、服务正常起停。

### PowerShell 手动方式

**前置条件**：Windows 10/11 x64，PowerShell 5.1+；[uv](https://docs.astral.sh/uv/)；Node.js 20+ 与 npm；首次在线安装可访问 PyPI、npm、GitHub 与 Hugging Face。无需系统 Python 3.11（`uv venv --python 3.11` 会获取/使用它）。如系统执行策略禁止运行 `.ps1`，使用下面的 `powershell -ExecutionPolicy Bypass -File ...` 形式（只绕过当前进程）。

```powershell
cd D:\CZY\develop\music2bass
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1
# 浏览器打开 http://127.0.0.1:8000/
# 停止：
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\stop.ps1
```

`setup.ps1` 执行：

1. 创建 `.venv`（Python 3.11），`uv pip sync requirements.lock` 安装 83 个精确锁定依赖，`uv pip install --no-deps -r requirements-basic-pitch.lock` 安装 Basic Pitch 0.4.0，再 `--no-deps -e .` 安装包本身。Basic Pitch 单独安装是刻意的：只使用其 ONNX 权重与后处理，不安装不需要的 TensorFlow（Windows 上没有可用的轻量 TF 组合）。
2. `npm ci` 按 [package-lock.json](package-lock.json) 安装唯一的 Node 依赖 `@coderline/alphatab@1.9.0`（仅用于导出/校验，不是前端构建工具）。
3. 把 alphaTab 浏览器包、Bravura 字体与本地 `sonivox.sf2` SoundFont 复制到 `frontend/vendor/alphatab/`，页面只从同源 `/static` 加载，**无 CDN**。
4. 下载/校验模型权重到 `models/`（见下）。

可选开关：`-SkipNode`、`-SkipModels`、`-Offline`（只用已有模型缓存）、`-InstallBrowser`（额外安装 Playwright Chromium；已有 Chrome/Edge 时可省略，E2E 优先用系统 Chrome）。

`start.ps1` 把独立 worker 与 uvicorn API 作为两个后台进程启动，PID 写入 `data/api.pid`、`data/worker.pid`，日志在 `data/logs/`；默认 `127.0.0.1:8000`，可用 `-Port`/`-BindHost` 修改（E2E 测试会自选空闲端口并自建临时数据目录）。默认单 worker，SQLite WAL 持久队列。服务重启时 `recover_interrupted_jobs` 会把上次处于任何运行中阶段的任务标为 `failed`、`error.code=INTERRUPTED`、保留失败阶段，不会卡在“处理中”。

### 模型权重、缓存与离线

权重**不提交**到仓库（`.gitignore` 忽略 `models/`）：

| 模型 | 锁定版本/来源 | 本机位置 | SHA-256 |
|---|---|---|---|
| Demucs `htdemucs_6s` | Demucs 4.1.0；Hugging Face `adefossez/HTDemucs-6s` 的 `htdemucs_6s.yaml` + `5c90dfd2.safetensors` | `models/demucs_hf/models--adefossez--HTDemucs-6s/snapshots/.../` | 权重 `d2a1745f0744721f6b8ca5bf469b67c651ea5ed1b52998cab033b2158609d411`；yaml `207405151270af8fd81c2373c25d27950916682ac91dca7884a11ce13dad6f58` |
| Basic Pitch | `basic-pitch==0.4.0` 的 ICASSP 2022 ONNX `nmp.onnx` | `models/basic_pitch/nmp.onnx` | `2c3c1d144bfa61ad236e92e169c13535c880469a12a047d4e73451f2c059a0ec` |

权重约 54.9 MB（Demucs）+ 230 KB（Basic Pitch）；首次由 `scripts/download_models.py` 下载并校验哈希（约 55 MB）。FFmpeg 7.1 静态二进制随 `imageio-ffmpeg==0.6.0` wheel 提供（约 30 MB），不依赖系统 PATH。离线运行时：先确保 `models/` 已存在，再运行 `.\scripts\setup.ps1 -Offline` 或 `.\scripts\download_models.py --offline` 校验；worker 在分轨前强制设置 `HF_HUB_CACHE=<models/demucs_hf>` 与 `HF_HUB_OFFLINE=1`，因此任务执行期间不发网络请求。前端字体、CSS、JS、alphaTab 均为本地静态资源。

### 配置（环境变量）

`M2B_DATA_DIR`（默认 `data`）、`M2B_MODEL_DIR`（默认 `models`）、`M2B_MAX_UPLOAD_MB=50`、`M2B_MIN_DURATION_SEC=1`、`M2B_MAX_DURATION_SEC=300`、`M2B_WORKER_POLL_SEC=0.75`、`M2B_DEMUCS_MODEL=htdemucs_6s`、`M2B_DEMUCS_DEVICE=cpu`（可设 `cuda`，本机 CPU wheel 会自动回退并写警告）、`M2B_DEMUCS_SHIFTS=2`（v0.2.0 默认双移位；设为 1 可更快、质量略低）、`M2B_DEMUCS_OVERLAP=0.25`、`M2B_TRANSCRIPTION_ONSET_THRESHOLD=0.5`、`M2B_TRANSCRIPTION_FRAME_THRESHOLD=0.3`、`M2B_TRANSCRIPTION_MIN_NOTE_MS=60`、`M2B_TRANSCRIPTION_MIN_CONFIDENCE=0.2`、`M2B_TRANSCRIPTION_MIN_VELOCITY=12`、`M2B_HARMONY_CONFIDENCE_THRESHOLD=0.5`、`M2B_KEY_CONFIDENCE_THRESHOLD=0.45`、`M2B_MIX_PEAK_LIMIT=0.94`、`M2B_BASS_RMS_RATIO=0.32`、`M2B_BASS_PEAK_CAP=0.72`、`M2B_FFMPEG`、`M2B_NODE`。阈值也可直接在 `Settings`/`HarmonyConfig`/`MelodyConfig`/`SynthConfig` 中改；改变后任务报告会记录使用值。

## REST API 速查

| 方法与路径 | 行为 |
|---|---|
| `POST /api/jobs` | `multipart/form-data`：`file`、`mode=stems\|bass_remix\|melody_bass`；校验并解码、落盘、建 queued 任务，返回 **202** 与任务 JSON（`id/status/stage/progress/mode/stages/stage_history/...`）。未知模式 400 `UNKNOWN_MODE`；扩展名不在 WAV/MP3/FLAC/M4A/OGG 为 415；无效/空/损坏/过短/过长分别 422 `INVALID_AUDIO`/`EMPTY_FILE`/`AUDIO_TOO_SHORT`/`AUDIO_TOO_LONG`；超大为 413 `FILE_TOO_LARGE`；依赖缺失为 503 `DEPENDENCY_NOT_READY`。 |
| `GET /api/jobs/{id}` | 持久化的 `status`（与阶段同名）、`stage`、`progress`、`mode`、`error`、`warnings`、`bpm`、`time_signature`、`note_count`、`score_revision`、`stages`、`stage_history`；未知任务 404。 |
| `GET /api/jobs/{id}/result` | 仅成功后返回 200；返回模式、BPM、拍号、`tuning`（`open_midi=[28,33,38,43]`，低到高）、音符数、警告、`artifacts` 与按用途分组的 `groups`；模式 C 额外有 `arrangement`（主旋律来源、音符数、八度映射、候选得分）。每个 artifact 含稳定 `key`、`label`、`type`、`format`、`group`、`filename`、`size_bytes`、`download_url`、`preview_url`；前端不自拼路径。未成功返回 409 `JOB_NOT_SUCCEEDED`。 |
| `GET /api/jobs/{id}/artifacts/{name}` | **只**允许该任务 DB 产物白名单的稳定键名（`[a-z0-9_]`），数据库映射到任务目录内文件并再次 `commonpath` 校验。音频/所有文件支持单段 `Range` 与 `206 Partial Content`、`Accept-Ranges`、`Content-Range`、HEAD，越界/多段 416；不支持的名字/路径穿越一律 404。下载加 `?download=1` 返回 `Content-Disposition: attachment`。 |
| `POST /api/jobs/{id}/rescore` | JSON `{ "bpm": 120, "time_signature": "3/4", "max_fret": 24, "octave_up": false }`；成功返回更新后的完整 result JSON。BPM 必须为 30–300 整数（`INVALID_BPM`）；非法拍号/品数 422；超出可演奏范围为 422 `OUT_OF_RANGE_NOTES`（`details.notes` 列出具体音名/MIDI/时间）；未成功或未知任务 409/404；校验失败 500 且旧产物不变。 |
| `GET /health` | API 与依赖就绪状态：`status=ok\|degraded`、`ready.{core,stems,bass_remix,melody_bass}`、`modes.{stems,bass_remix,melody_bass}`、逐项 `ffmpeg/node/alphatab/demucs/basic_pitch/audio_stack/database` 版本/权重/路径检查、限制与模式可用性。 |
| `GET /`、`/static/*` | 原生前端与本地 vendored alphaTab/Bravura 字体；`/docs` 为 FastAPI OpenAPI 文档。 |

产物稳定键名：`original`；模式 A：`stem_vocals`、`stem_drums`、`stem_bass`、`stem_guitar`、`stem_piano`、`stem_other`、`stems_zip`；模式 B：`bass_version`、`generated_bass`、`accompaniment`、`harmony_json`、`mix_report_json`；模式 C：`bass_version`、`generated_bass`、`accompaniment`、`harmony_json`、`melody_json`、`arrangement_json`、`mix_report_json`；三者共用：`bass_gp`、`notes_json`、`score_json`、`gp_validation_json`。任务目录为 `data/jobs/<uuid>/`，原始显示文件名只进 DB 与页面文本（经过 basename/控制字符清洗），不拼入路径；上传原件保存为 `input/original.<ext>`，解码预览为 `original.wav`。历史任务表的 `mode CHECK` 约束会在启动时自动迁移以允许 `melody_bass`（原任务与 artifacts 保留）。外部命令全部通过参数数组 + `subprocess.run`/`run_command`，不使用 shell 字符串。

### 下载文件名：上传文件名 + 乐器/用途后缀

所有下载链接的 `Content-Disposition` 与 HTML `<a download>` 都使用后端 artifact 返回的动态 `filename`：先取**上传文件名的基名**（去掉原扩展名；保留中文、空格、括号等可读字符，只清理 Windows 非法字符与路径分隔符），再加下划线、乐器名或用途后缀。示例（上传 `demo_band.wav`）：

| 产物 | 下载文件名 |
|---|---|
| 原曲预览 | `demo_band_original.wav` |
| 六条独立音轨 | `demo_band_vocals.wav`、`demo_band_drums.wav`、`demo_band_bass.wav`、`demo_band_guitar.wav`、`demo_band_piano.wav`、`demo_band_other.wav` |
| 全部分轨打包 | `demo_band_stems.zip` |
| Bass Version 完整混音 | `demo_band_bass_version.wav` |
| 单独的新贝斯（模式 B） | `demo_band_bass.wav`（与模式 A 原贝斯 stem 在各自模式内的下载名一致） |
| 非贝斯伴奏 | `demo_band_accompaniment.wav` |
| 四线贝斯谱 | `demo_band_bass.gp` |
| 调试/校验 JSON | `demo_band_notes.json`、`demo_band_harmony.json`、`demo_band_score.json`、`demo_band_mix_report.json`、`demo_band_gp_validation.json` |

例如上传 `巡演 样带 (demo).wav` 时，分轨下载名为 `巡演 样带 (demo)_vocals.wav` 等，`.gp` 为 `巡演 样带 (demo)_bass.gp`。后端 `Content-Disposition` 使用 ASCII fallback + RFC 5987 `filename*=UTF-8''...`，中文/空格文件名在 Chrome 下载时正确保留；任务目录与白名单 API 的稳定 `key`（如 `bass_gp`、`generated_bass`）不变，仅存储的展示/下载 `filename` 动态生成。重排谱面后 `bass.gp` 下载名保持不变，内容更新。

## 前端与预览

- 入口页面含三种**明确可见、可键盘操作**的 radio 模式卡（默认“分离音轨”，可切换“改写为 Bass Version”和“主旋律改成贝斯”），各有通俗说明；模式 B 与模式 C 在表单、结果页、notices 中多次注明自动初稿及需试听核对；并明确各自的新 `.gp` 不代表原贝斯转录。模式 C 卡说明主旋律来源、上声部推断、八度折叠到四弦贝斯及可能的泛音/八度误判。
- 文件选择/拖拽、客户端格式与大小提示、服务端错误逐字展示、真实阶段进度条（`role=progressbar`）、阶段步骤列表（`aria-current=step`）、失败面板（错误码/阶段/可读原因/音符明细）；模式 A 的 `NO_BASS_DETECTED` 提供一键切到「主旋律改成贝斯」的按钮。任务 ID 写入 `?job=<uuid>`，刷新/新页面恢复任务、结果、播放器、A/B 与谱面。
- **模式 A 试听**：原曲 + 六条 stem 各自的原生 `<audio controls>` 和独立下载按钮；播放器设置 `preload=metadata`、`controlslist=nodownload`，`play()` 后 `currentTime` 实际前进（E2E 验证）。
- **模式 B 试听**：原曲 / Bass Version 的 **A/B 对比**：两个原生 `<audio controls>`，同一时间只显示当前一侧；切换按钮暂停当前一侧、把 `currentTime` 同步到另一侧（含 `loadedmetadata` 暂存逻辑）、保持播放/暂停状态。E2E 在实际播放中测得 A 3.44 s → B 从 3.84 s 继续播放，反向暂停于 6.25 s 两侧精确一致。另有“单独的新贝斯”“非贝斯伴奏”两个独立原生播放器与下载按钮。
- **模式 C 试听与结果**：与模式 B 相同的 A/B（A=原曲，B=主旋律 Bass 改编版）+“单独的主旋律贝斯”+“非贝斯伴奏”四个原生播放器；结果统计额外显示**主旋律来源**（如“其他伴奏”）、源旋律音数 → 贝斯音数以及八度映射（如全局八度移调 −36 半音）；下载区含新的 `*_melody.json`、`*_arrangement.json` 与同样的 `*_bass_version.wav` / `*_bass.wav` / `*_accompaniment.wav` / `*_bass.gp`。
- **四线谱预览与演奏**：本地 `frontend/vendor/alphatab/alphaTab.min.js` + `font/Bravura.woff2`，从白名单 URL 取 `.gp`，用 `ScoreLoader.loadScoreFromBytes` 回读，前端先行检查 PK 头、单轨单 staff、4 弦标准定弦、`showTablature`，再用 `AlphaTabApi`（Page 布局、`StaveProfile.Tab`、`useWorkers=false`）实际渲染 SVG 四线指板谱；失败显示可读错误和“重新加载谱面”按钮，不用表格替代。桌面 1440px 和移动 390px 下均验证能渲染与滚动；视口宽度变化会重新排版。
- **Tab 演奏预览**：同一 alphaTab 实例启用内置 MIDI 合成器（`PlayerMode.EnabledSynthesizer`、`WebAudioScriptProcessor` 输出），加载本地 `frontend/vendor/alphatab/soundfont/sonivox.sf2`（1.35 MB，Apache-2.0，无外部请求）。谱面上方提供“播放谱面 / 暂停演奏 / 重新演奏”、停止并回到开头、`0:00 / 总时长` 时间与状态文本、速度选择（0.5× / 0.75× / 1.0× / 1.25× / 1.5×）和循环开关；点击谱面或使用隐藏的键盘 `input[type=range]` 跳转进度，谱面容器自动滚动跟随当前小节（内容超高时容器内滚动）。播放的是**当前目标贝斯线谱面**（模式 A 为原贝斯转录谱；模式 B 为新编配贝斯线谱；模式 C 为主旋律改编后的贝斯线谱）。SoundFont 加载/准备期间按钮禁用并显示进度，加载失败或浏览器音频错误以可读文本显示在播放器状态区；重新排谱加载新 `.gp` 会重建谱面播放器（音频 A/B 播放器不受影响）。重新加载页面后本地音色播放器自动恢复就绪。
- **Tab 演奏进度条 = 谱面上的橙色谱线竖线**：v0.2.0 移除了水平进度条，改为把 alphaTab 的 `.at-cursor-beat` 设为醒目的橙色渐变竖线（约 3px 宽、覆盖当前四线谱高度、带柔光），`.at-cursor-bar` 给当前小节淡橙底色；播放时竖线随 `playerPositionChanged` 沿当前谱表横向移动，到下一小节/下一行自动换行并滚动跟随；暂停时竖线停驻并保持可见，停止后隐藏，重新播放从当前小节继续。竖线的 x/y 随播放实时改变、暂停时坐标不变，均由 Playwright E2E 实测（模式 A/B/C 均验证，包括 `.is-tab-playing` / `.is-tab-paused` 类与可见性）。同一播放事件携带 MIDI tick：前端并行读取白名单 `score_json`，把每小节事件（音符/休止）展开成按 tick 排序区间并用二分查找定位当前事件，映射回 MIDI、弦名、品位、拍位与和弦信息。谱面上方“当前演奏音符”面板实时显示：**音名（如 `C2` / `A1`）**、小节号、第几拍（支持十六分音符的小数拍）、弦（`E1/A1/D2/G2`）、品位，以及模式 B 的和弦名与根音/五度角色、模式 C 的和弦与“主旋律改编”标签；连音延续显示“延音”，休止显示“休止 / 等待下一音”，暂停保留当前音符并标记“已暂停”，停止后恢复准备就绪。初始状态显示总小节数和记谱音符数。E2E 在三种模式下暂停后跳转到第一个音符的中点，断言面板显示该音符的真实音名、小节、拍位、弦、品（模式 B 含和弦名），并验证竖线在播放中移动、暂停时静止、停止后隐藏；隐藏键盘 range 仍可寻址跳转。
- 结果区展示 BPM、拍号、定弦、音符数、小节数；模式 A 显示模型信息，模式 B 显示调性估计/和弦均值置信/保守路径提示，模式 C 另显示主旋律来源与八度映射；全部 warnings 可见。重新排谱表单（BPM 30–300 整数、拍号 4/4·3/4·2/4·6/8、最大品数 0–24）注明“仅重排谱面，不改变已生成音频”；成功后结果统计/下载链接/谱面刷新，**原播放器 DOM 节点、播放位置、A/B 状态不被重建或暂停**（E2E 以 marker 断言）。
- 下载区按原曲/独立音轨/Bass Version 与分轨试听/四线谱面分组，调试 JSON 默认折叠在 `<details>`；所有链接来自后端 artifact `download_url`。布局响应式、可键盘操作、`skip-link`、`:focus-visible`、`aria-live`、降低动效媒体查询，样式/脚本全部同源静态文件。UI 不使用 `innerHTML` 插入服务器文本内容。

## 测试与验收

安装后（以下命令也由 [scripts/test.ps1](scripts/test.ps1) 包装）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test.ps1              # 快速单元 + API 集成
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test.ps1 -RealModels   # 真实 Demucs+Basic Pitch 三模式
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test.ps1 -Browser      # Playwright 浏览器 E2E
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test.ps1 -All          # 全部
```

或直接 `.venv\Scripts\python.exe -m pytest -q` / `-m "not slow and not e2e"` / `-m slow` / `-m e2e`。

### 验证环境与结果（2026-12-23，v0.2.0，本机）

本轮在 v0.1.2 已重建的依赖环境上运行（新建的 `.venv` 83 个锁定包与 `node_modules`；模型权重复用上一轮全新下载并通过 SHA-256 校验的本地备份，权重未变；没有把 v0.2.0 描述为再次成功下载模型）。硬件/版本同下：AMD Ryzen 7 5800H、31.9 GiB RAM、Windows 11 专业版 10.0.26200 x64；`torch 2.5.1+cpu`（`torch.cuda.is_available()==False`）；Python 3.11.15、Demucs 4.1.0、Basic Pitch 0.4.0 ONNX、onnxruntime 1.20.1、librosa 0.11.0、FFmpeg 7.1-essentials、Node v22.23.1、npm 10.9.8、alphaTab 1.9.0。测试命令与结果：

- `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\test.ps1` → **43 passed, 2 deselected, 1 warning in 45.07 s**（最终代码复跑；警告仅为 Starlette TestClient 的 anyio 弃用提示；含新增的旋律改编、色度来源、模式 C 管线/重排、旧库迁移、质量默认值测试）。
- `... .\scripts\test.ps1 -RealModels` → **1 passed, 1 warning in 117.54 s**（三种模式依次在独立 worker 进程中真实执行；报告进程内总耗时 **114.72 s**；细节见下）。
- `... .\scripts\test.ps1 -Browser` → **1 passed, 1 warning in 120.31 s**（Playwright headless Chrome；三种模式真实上传；报告进程内 **119.37 s**；`external_requests=[]`、`console_errors=[]`、`page_errors=[]`）。
- `music2bass.bat --no-browser` 一键启动、重复运行识别已在运行、`music2bass.bat stop` 成功停止；`/health` 返回 `status=ok`、`version=0.2.0`、`modes` 三项全部 true；本地 SoundFont 静态资源返回 200（1,351,896 字节）。v0.2.0 用运行中的真实服务重新生成/覆盖 `examples/`（含新增 `examples/melody_bass/`）。
- 移动端 390×844 另用 Playwright 检查：文档宽度 = 视口宽度 = 390（无横向溢出）；橙色谱线竖线可见、在 Tab 上移动，当前音符面板/控件均在屏内；截图 `docs/verification/mobile_tab_player.png`。

### 自动化测试清单（45 个测试函数；其中 43 快速 + 1 slow + 1 e2e）

- **指法 / 量化 / GP 导出**（`tests/test_scoring.py`、`tests/test_gp_export.py`、`tests/test_synth_mix.py` 等）：保留 v0.1.x 的空弦映射、DP 指法、十六分网格、跨小节连音、GP7 导出/逐拍回读、PCM/混音恒等式、Range/白名单/存档/重排等全部断言。
- **BasslineGenerator 与和声策略**（`tests/test_bassline.py`、`tests/test_harmony_transcription.py`）：保留根音/五度、调性保守路径、噪声失败等测试；新增 `test_harmony_uses_non_bass_harmonic_chroma_with_original_beat_tracking`，验证原曲含误导性旧贝斯时仍用非贝斯谐波源恢复 C–Am–F–G、`chroma_source=non_bass_harmonic_stems`，并提供静音 chord_audio 回退 `original_mix_fallback`。
- **主旋律提取与改编**（`tests/test_melody_arrangement.py`，4 个测试）：加权区间 DP 合并持续音、抑制低音伴奏与高八度泛音；来源 stem 选择、全局 −36 半音轮廓保持、弦/品/拍位与和弦上下文；超宽旋律逐音八度折叠及 `MELODY_OCTAVE_FOLDED`；低 RMS stem 跳过、全静音返回 `MELODIC_STEMS_SILENT` 与 `NO_MELODY_DETECTED`。
- **管线 + API**（`tests/test_pipeline_api.py`，11 个测试）：三种模式的阶段历史、产物键/下载名、PCM/zip/GP 校验；模式 C 的 `melody.json`/`arrangement.json`/notes/score 契约、`arrangement` 结果和 `rescore` 后 `notes.json` 不变；旧两模式 SQLite CHECK 表自动迁移并保留 job/artifact；`melody_bass` 健康就绪；默认 `demucs_shifts=2` 且可被环境变量覆盖；Unicode 文件名、RFC 5987、白名单、持久化、重启恢复等原有测试。
- **真实模型端到端**（`tests/test_real_models_e2e.py`，`slow`）：见下，三种模式（含模式 C 主旋律→贝斯→混音→GP）全部通过 API + 独立 worker 验证并在新 app 实例中回读。
- **浏览器端到端**（`tests/test_browser_e2e.py`，`e2e`）：自启 uvicorn + 独立 worker + 临时 SQLite/数据目录。真实上传三种模式；断言三个模式卡/说明；模式 A/B/C 均 alphaTab 真实渲染、原生 audio 播放；**验证橙色谱线竖线**：`.at-cursor-beat` 在播放时 opacity=1、黄色到橙色渐变背景（`backgroundImage != none`）、约 3px 宽且覆盖约 92–93px 高四线谱，播放 ~0.35 s 后 x/y 移动；暂停时 `.is-tab-paused` 且坐标保持；停止时隐藏（opacity=0），页面不存在旧的水平 `#tab-progress-bar`；三种模式均把隐藏的键盘 range 定位到第一个音符中点，断言当前音符面板的音名、小节、拍位、弦、品（模式 B 另有 C 和弦根音；模式 C 显示“C 和弦 · 主旋律改编”）；切换 1.5× 速度。原有 A/B 播放/暂停切换、重排（120 BPM/3/4）验证与 A/B DOM 保持、新页面 `?job=` 恢复、下载真实文件（`demo_band_stems.zip`、`demo_band_bass.gp`、三个 WAV、模式 C 的 `demo_band_melody.json` 和 `demo_band_arrangement.json` 从 debug chip 真实下载并解析）、ZIP/GPIF/Chrome `suggested_filename` 断言全部通过。见 `docs/verification/browser_e2e_report.json` 与 9 张截图（`e2e_00`…`e2e_07` + mobile）。

### 真实模型端到端结果与耗时（v0.2.0）

证据：[docs/verification/real_models_report.json](docs/verification/real_models_report.json)、[examples/report.json](examples/report.json)、[docs/verification/separation_quality_report.json](docs/verification/separation_quality_report.json)。测试命令 `.\scripts	est.ps1 -RealModels` 通过 API 上传 + 独立 `python -m music2bass.worker --once` 进程真实执行，含重启 API 实例后持久化查询。样本 20.55 秒、44.1 kHz 双声道、906,255 帧；pytest 整体 117.54 s，报告任务与 worker/persistence 总 114.72 s：

| 阶段（真实日志） | 模式 A：分离 | 模式 B：Bass Version | 模式 C：主旋律改成贝斯 |
|---|---:|---:|---:|
| separating（htdemucs_6s，shifts=2） | 27.683 s | 26.404 s | 27.230 s |
| analyzing（librosa 节拍/和弦） | — | 5.283 s | 5.416 s |
| transcribing（Basic Pitch ONNX） | 3.780 s | — | 2.510 s（三个候选音轨合计/本机暖缓存） |
| generating_bass / arranging | — | <0.001 s | 0.003 s |
| synth_render + mixing | — | 0.077 + 0.263 s | 0.066 + 0.248 s |
| scoring + exporting（回读 + ZIP/GPIF） | 0.001 + 0.409 s | 0.000 + 0.380 s | 0.000 + 0.465 s |
| 任务处理合计（不含上传/轮询/web） | **33.509 s** | **32.838 s** | **36.440 s** |

- **模式 A**：原始 Basic Pitch 77 事件 → 过滤 21 极短 + 10 低置信 → 39 个候选（后续按单音目标线处理）→ 量化后 36 个逻辑音/36 attacks；`bass.gp` 通过 **496 条** alphaTab 回读断言，GPIF 8.1.3、1 Track、Tuning `28 33 38 43`/Bass；六个 stem 非静音、PCM16/44.1k/双声道/906,255 帧；`stems.zip` 含 6 个 WAV。`separation` 记录 `shifts=2, overlap=0.25, quality_profile=enhanced_shift_ensemble, shift_ensemble_seed=0`。具体转录数随随机移位略有波动；警告含 `TRANSCRIPTION_FILTERED`/`POLYPHONIC_NOTES_REMOVED`/`OVERLAPPING_NOTES_RESOLVED`。
- **模式 B**：100 BPM、4/4、C major（调性置信 1.0、和弦均值置信 **0.954899**，v0.1.2 为 0.72231；非保守路径）；chords `C(0–3.0s), Am(3.0–5.4), F(5.4–7.8), G(7.8–10.2), C(10.2–12.6), Am(12.6–15.0), F(15.0–17.4), G(17.4–20.55)`；17 个新贝斯事件（9 根音 + 8 五度）；`bass_version.wav` 峰值 0.770、RMS 0.1116；`accompaniment.wav` 峰值 0.737、RMS 0.1070；`generated_bass.wav`（下载名 `demo_band_bass.wav`）峰值 0.0759、RMS 0.0342；新贝斯/伴奏 RMS = −9.897 dB；相位相关 −0.0215（未反转）；写盘后 PCM 恒等式最大误差 3.052e−5；`bass.gp` 通过 256 条回读断言、17 attacks / 30 个记谱发声拍、GPIF 8.1.3/单轨/四弦标准定弦；`mix_report.json` 证实只用 `['vocals','drums','guitar','piano','other']`、原 bass 排除。
- **模式 C**：主旋律来源 `other`（其他伴奏）；候选统计 `piano` 13 个 lead-path 音（score 1.6471）、`guitar` 5（2.589）、`other` 17（36.3651）→ 选 `other`；17 个主旋律音 MIDI 69–79（A4–G5）→ 全局八度移调 **−36 半音** → 17 个贝斯音 MIDI 33–43（A1–G2），角色全部 `melody`，无逐音八度折叠；`arrangement.json` 记录每个改编音的 `melody_source_midi/chord_symbol/melody_octave_shift`；`bass.gp` 通过 **332 条**回读断言、17 attacks；`notes.json` 的 17 个事件与 `melody.json.selected_notes` 一一对应；`bass_version`/`generated_bass`/`accompaniment` 均非静音、PCM16/44.1k/双声道/906,255 帧；警告 `MELODY_BASS_ARRANGED` + `CONSTANT_TEMPO_TIME_ASSUMED`；混音报告证实原 bass 排除。具体源可能随分轨随机性有差异，报告保存了本次真实候选得分。
- **示例**：v0.2.0 真实运行服务生成/覆盖 `examples/`（模式 A/B/C；模式 C 目录包含 `melody.json`、`arrangement.json`、`bass_version.wav`、`generated_bass.wav`、`accompaniment.wav`、`bass.gp`、`notes.json`、`score.json`、`harmony.json`、`mix_report.json`、`gp_validation.json`、`metadata.json`）；各 `metadata.json` 记录真实耗时、警告、质量配置、候选与映射。
- **耗时说明**：以上是 20.55 秒合成样带的 CPU 实测（shifts=2 后 separating 约 26–28 秒/模式，较旧默认更慢）；没有对长音频、GPU 或商业录音做质量/性能承诺。无 GPU 时 UI/README 已提示较慢；缺依赖会 503/失败而非假成功。
- **浏览器 E2E（v0.2.0）**：三种模式上传→四线谱可渲染分别 35.80 s（A）/25.38 s（B）/24.42 s（C）。**竖线播放头**：模式 A 播放约 1.7 s 时 `cursor={x:740.88,y:492.45,width:3,height:92,opacity:1, backgroundImage:linear-gradient(...)}`，0.35 s 后坐标变化；暂停后静止、停止后 opacity=0；模式 B/C 同样验证（C 播放时显示 `G2 · 第 1 小节 · 第 4 拍 · D2 弦 · 5 品 · C 和弦 · 主旋律改编`，竖线约 3×93px）。模式 A 跳转至第一个音符中点显示 `C2 · 第 1 小节 · 第 1.75 拍 · A1 弦 · 3 品`。模式 C 浏览器轮次来源 `other`，18 个源旋律音 → 18 个贝斯音、−36 半音、曲目 MIDI 33–43，候选得分 piano 2.0149/guitar 0.2965/other 34.9158。真实下载 `demo_band_stems.zip`（11,582,496 bytes）与 `demo_band_bass.gp`（4,078 bytes）；模式 C 还从 debug chip 真实下载 `demo_band_melody.json`、`demo_band_arrangement.json` 并解析。A/B 实时切换、重排 r2 120 BPM/3/4 的 GPIF 实测、新页面恢复全部通过；`external_requests=[]`、`console_errors=[]`、`page_errors=[]`。截图见 `docs/verification/e2e_00_upload.png` … `e2e_07_mode_c_result.png`。

### Guitar Pro 8 与人工验收清单

本机**没有安装 Guitar Pro 8**，严格遵守“未安装不得声称 GP8 实测”：

- 已验证：alphaTab 1.9.0 `Gp7Exporter` 输出真实 ZIP/GPIF（`GPVersion 8.1.3`、`EncodingDescription GP8`）`.gp`；独立 ZIP+XML 校验；alphaTab 重新加载逐拍断言；浏览器 alphaTab 实际渲染；Guitar Pro 7+ 扩展名为 `.gp`，不是 `.gp8`、MIDI 或文本。
- **人工 GP8 打开验收待做**：在装有 Guitar Pro 8 的机器上打开 `examples/stems/bass.gp` 与 `examples/bass_remix/bass.gp`，检查 Track 仅 1 条 “Bass”、调弦面板显示 G2 D2 A1 E1（标准四弦）、四线 Tab 与五线谱同步、速度/拍号、休止/连音、音符数与页面一致、可播放。结果页也应人工用耳朵试听：各轨是否语义正确、Bass Version 新低音是否清晰且不淹没原曲/相位是否自然、A/B 切换感受是否符合预期。自动验证只证明真实播放、文件/结构/电平/能量/频谱/事件和状态正确，**不等同于主观听感验收**。

## 已知限制与设计假设

1. **合成样带不是商业录音**：真实模型测试使用仓库内原创合成乐队样带（无第三方版权），用于证明真实 Demucs/Basic Pitch/导出链路；真实商业曲目的分轨串扰、节拍/和弦/转录准确率需另行评估。
2. **Bass Version 是规则型初稿**：只用根音/五度（强拍/和弦变化根音，持续和弦中拍五度），不做行走贝斯、经过音、切分、风格建模或生成式音乐；`auto_arrangement_notice` 全程展示，不应宣传为人工品质成品。
3. **恒定整数速度/单一 4/4 假设**：模式 B 自动分析固定 4/4 与恒定 BPM，并把拟合 BPM 取整（`BPM_ROUNDED_TO_INTEGER` 在偏差 ≥0.08 时警告）；长曲/现场演奏的变速、变拍、摇摆、三连音、自由速度无法准确表示。重排允许 3/4、2/4、6/8 等，但只是从原 `notes.json` 重排，不会改变音频时间轴。
4. **调性与和弦**：大小三和弦模板 + chroma，半小节粒度；七和弦、转位、挂留、转调与密集爵士和声不在范围；低和弦置信但调性可靠时按调性主和弦保守生成并显著警告，不能保证逐小节和声正确；两者都不可靠直接失败。真实测试覆盖了正常路径和不可识别失败路径，保守路径由纯策略单元测试覆盖，未用真实音乐做保守听感验收。
5. **模式 A 默认无节拍分析**：默认 100 BPM/4/4 只是排谱网格，可能不是原曲真实速度；必须用重排表单调整到合适 BPM/拍号（不改音频/`notes.json`）。Basic Pitch 可能八度误判或漏音，目标线被显式限制为单音；超范围转录事件会被剔除并记录警告，量化同网格碰撞可能让谱面逻辑音少于 `notes.json`（均警告/记录 `logical_note_count`/`source_note_count`）。本次真实样带中 `other` 低音区有少量 Bass 泛音，模式 A 转录目标来自 Demucs `bass` 分轨，非人工校对谱。
6. **分轨串扰**：Demucs `htdemucs_6s` 是真实模型，但任何分离都会有串扰；`accompaniment` 是 Demucs 非贝斯原始 stem 的单位增益相加，可能含少量原贝斯漏音；原 `bass` stem 本身绝不混入。真实样带中 `vocals`/`guitar` stem 很轻但非静音，模型语义分轨准确度不代表商业音质。
7. **混音限制**：无多段压缩、EQ、混响、侧链或自动母带；仅统一整体增益 + 目标 RMS 比例 + 峰值余量。新贝斯以 32% 伴奏 RMS 为目标并受峰值 0.72 限制，实际可能被上限压低；`generated_bass.wav` 在最终混音增益下约为 −22 dBFS 峰值（独听偏低但可辨），这是保持 `bass_version = accompaniment + generated_bass` 的设计取舍；未进行真实音箱/耳机主观试听。
8. **FP 整数 BPM**：Guitar Pro 7+ 导出经 alphaTab 仅保留整数速度；接口对小数 BPM 明确 422 `INVALID_BPM` 而非静默取整；模式 B 分析端的损失会在警告中说明。
9. **音频格式与限制**：输入限 WAV/MP3/FLAC/M4A/OGG，默认 50 MB、1 秒–5 分钟，解码后统一 44.1 kHz 双声道 PCM16；不支持多轨工程文件/视频文件（视频只读取首条音频但扩展名会被拒）；解码/时长校验同步发生在 `POST /api/jobs`，模型工作只在 worker 中。
10. **部署假设**：本地单用户、单 API 进程 + 默认单 worker；启动时把所有处于运行中阶段的任务标为失败（单实例假设），没有多租户鉴权/限流/任务取消/删除接口；适合 localhost，若要暴露公网需自行加认证/HTTPS/反向代理。`model` 初始化在 worker 进程内，处理多个任务可复用 OS 文件缓存但每个新 worker 冷启动仍需模型加载。CPU-only 环境无 GPU 优化。
11. **GP8 未实测**：见上；所有 `.gp` 仅有 alphaTab 1.9.0 回读 + ZIP/GPIF 结构证据，不声称已在 Guitar Pro 8 桌面打开。
12. **Tab 演奏预览是谱面合成试听**：使用 alphaTab 内置 MIDI 合成器 + 本地 SONiVOX SoundFont、`WebAudioScriptProcessor` 兼容输出，音色与页面中 `generated_bass.wav` 的本地合成器音色不同；只演奏当前目标贝斯线谱面（不是整首乐队混音），播放时间轴包含开头休止/小节取整（示例 20.55 秒音频的谱面演奏约 21.6 秒），可调速度/循环只影响预览，不改交付音频或 `.gp` 速度。浏览器自动播放策略通常要求用户先点击“播放谱面”；WebAudio 被禁用、音频设备异常或 SoundFont 缺失时播放器状态区会显示错误。无头 Chrome E2E 验证了合成器状态、竖直播放线移动/暂停静止/停止隐藏、暂停/跳转/停止与本地 SoundFont 加载，不评估实际扬声器响度/音色，桌面与移动设备的实际外放听感仍需人工验收。重新排谱会重建谱面播放器（A/B 音频播放器保持），刷新恢复后需重新点击播放（SoundFont 播放器自动重新就绪）。**当前音符读数来自排谱后的 `score_json` 与 alphaTab tick 的映射，不是实时音高检测**：它显示记谱事件（含连音分段与休止），音名为 MIDI 十二平均律拼写，拍位四舍五入到 0.01 拍；速度变化时总时长显示当前速度下的播放时间轴（例如 1.5× 时约 0:14），音符定位按谱面 tick 一致。橙色谱线竖线是当前演奏位置的可视化（alphaTab `.at-cursor-beat`），不是音频波形/响度指示；在暂停、停止和切换谱面刷新时有 CSS 状态切换，需保持该元素有足以辨认的宽度/对比度。
13. **模式 C 主旋律提取是启发式初稿**：Basic Pitch 是通用多音转录模型，不是主旋律分离模型；上声部/时值/连续性加权 DP 与泛音惩罚只提供可解释的自动推断，歌曲中若有高音伴奏、厚重和声、混响、转调、快速花腔或多声部对唱，可能选错旋律来源或音符；八度折叠只保持音高类别与节奏轮廓，不保证调性/和声功能或听感自然。真实样带中它给出了接近合成 LEAD 的行进（A4–G5 源音经 −36 映射到 A1–G2），但仍属于自动初稿，不能宣称人工扒谱准确度。模式 C 不改变上传/分轨/转录模型；分离质量基准仅在单个合成 fixture 上量化了 SI-SDR 的相对提升，对商业曲目的改善幅度和主观听感仍需另行试听评估。

## 目录结构

```text
music2bass/
  music2bass.bat              Windows 一键启动/停止脚本
  music2bass/                 Python 包
    config.py database.py audio.py errors.py constants.py
    separator.py transcription.py melody.py harmony.py bassline.py synth.py
    scoring.py gp_export.py pipeline.py worker.py api.py
  scripts/
    setup.ps1 start.ps1 stop.ps1 test.ps1
    download_models.py generate_sample.py build_examples.py benchmark_separation.py gp_export.mjs
  frontend/
    index.html styles.css app.js favicon.svg
    vendor/alphatab/          # alphaTab 1.9.0 浏览器包 + Bravura 字体 + 本地 SoundFont/许可证
  tests/                      45 个 pytest 测试（单元/API/真实模型/浏览器 E2E）
  samples/demo_band.wav       原创合成样带
  examples/                   真实链路示例交付物 + report.json
  docs/verification/          真实模型/浏览器/分离质量报告与截图证据
  models/                     仅本机缓存，git 忽略
  data/                       jobs/<uuid>/、SQLite、日志、PID（git 忽略）
  requirements.lock requirements-basic-pitch.lock package.json package-lock.json pyproject.toml
```

任务目录示例（`data/jobs/<uuid>/`）：`input/original.<ext>`、`original.wav`、`stems/{vocals,drums,bass,guitar,piano,other}.wav`、`stems.zip`、`notes.json`、`harmony.json`（B/C）、`melody.json`、`arrangement.json`（C）、`score.json`、`bass.gp`、`gp_validation.json`、`bass_version.wav`、`generated_bass.wav`、`accompaniment.wav`、`mix_report.json`（B/C）、`processing.json`、`logs/job.log`。

## 许可与归属

本项目代码以仓库根 [LICENSE](LICENSE) 为准。第三方组件：Demucs（MIT）、Basic Pitch（Apache-2.0，仅使用其 PyPI wheel 与官方 ONNX 模型）、librosa（ISC）、alphaTab（MPL-2.0，许可证随 `frontend/vendor/alphatab/` 保留）、Bravura 字体（SIL OFL，许可证见 `frontend/vendor/alphatab/font/Bravura-OFL.txt`）、SONiVOX EAS SoundFont（Apache-2.0，许可证/说明见 `frontend/vendor/alphatab/soundfont/`）、FFmpeg（LGPL/GPL 依发行构建，来自 `imageio-ffmpeg` wheel）。模型权重不随仓库分发。
