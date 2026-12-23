/* Music2Bass frontend — vanilla HTML5, DOM and Fetch. No framework, no build step. */
(() => {
  'use strict';

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const ALLOWED_EXT = ['wav', 'mp3', 'flac', 'm4a', 'ogg'];
  const STAGE_LABELS = {
    queued: '排队等待',
    separating: '分离音轨',
    transcribing: '音高转录',
    analyzing: '分析节拍与和弦',
    generating_bass: '生成新贝斯线',
    arranging: '主旋律改编为贝斯',
    mixing: '合成并混音',
    scoring: '量化与指法',
    exporting: '导出并校验谱面',
    succeeded: '已完成',
    failed: '失败',
  };
  const STEM_ORDER = ['vocals', 'drums', 'bass', 'guitar', 'piano', 'other'];
  const STEM_LABELS = {
    vocals: '人声', drums: '鼓', bass: '贝斯', guitar: '吉他', piano: '钢琴', other: '其他伴奏',
  };
  const STEM_DESC = {
    vocals: '人声 stem（vocals）', drums: '鼓组 stem（drums）', bass: '原贝斯 stem（bass）',
    guitar: '吉他 stem（guitar）', piano: '钢琴 stem（piano）', other: '其他伴奏 stem（other）',
  };
  const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const scrollBehavior = reduceMotion ? 'auto' : 'smooth';

  const state = {
    file: null,
    mode: 'stems',
    busy: false,
    jobId: null,
    job: null,
    result: null,
    pollSeq: 0,
    pollTimer: null,
    pollHadError: false,
    limits: { max_upload_mb: 50, min_duration_sec: 1, max_duration_sec: 300 },
    ab: null,
    scoreApi: null,
    scoreObject: null,
    scoreRenderSeq: 0,
    tab: { ready: false, playing: false, completed: false, durationMs: 0, currentEvent: null, currentTick: 0 },
    tabScore: null,
    tabNowSignature: '',
    rescoreBusy: false,
    toastTimer: null,
    lastWidth: window.innerWidth,
  };

  const els = {};

  function cacheElements() {
    [
      'upload-form', 'file-input', 'drop-zone', 'selected-file', 'selected-file-ext',
      'selected-file-name', 'selected-file-meta', 'clear-file-btn', 'form-error', 'submit-btn',
      'submit-label', 'upload-limits-note', 'health-indicator', 'health-text',
      'job-section', 'job-heading', 'job-mode-kicker', 'job-title', 'job-file', 'job-status-pill',
      'progress-panel', 'stage-label', 'progress-value', 'progress-track', 'progress-fill',
      'stage-list', 'failure-panel', 'error-code', 'error-stage-label', 'error-message',
      'error-notes', 'suggestion-button', 'job-warnings',
      'result-section', 'result-heading', 'result-revision-note', 'result-mode-badge', 'result-title',
      'result-file', 'result-stats', 'result-notice', 'result-warnings', 'listen-desc',
      'audio-container', 'rescore-form', 'rescore-bpm', 'rescore-ts', 'rescore-fret', 'rescore-btn',
      'rescore-btn-label', 'rescore-error', 'score-render-status', 'score-loading', 'score-error',
      'tab-play-btn', 'tab-play-icon', 'tab-play-label', 'tab-stop-btn', 'tab-progress',
      'tab-current-time', 'tab-player-status', 'tab-total-time', 'tab-speed', 'tab-loop',
      'tab-current-note-tag', 'tab-current-note', 'tab-current-note-detail',
      'score-viewer', 'download-groups', 'download-desc', 'debug-details', 'debug-downloads', 'toast',
    ].forEach((id) => { els[id.replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = document.getElementById(id); });
  }

  function h(tag, props, ...children) {
    const node = document.createElement(tag);
    if (props) {
      for (const [key, value] of Object.entries(props)) {
        if (value === null || value === undefined || value === false) continue;
        if (key === 'class') node.className = value;
        else if (key === 'text') node.textContent = String(value);
        else if (key === 'dataset') Object.assign(node.dataset, value);
        else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2).toLowerCase(), value);
        else if (value === true) node.setAttribute(key, '');
        else node.setAttribute(key, String(value));
      }
    }
    appendChildren(node, children);
    return node;
  }

  function appendChildren(node, children) {
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
  }

  function formatBytes(bytes) {
    const value = Number(bytes) || 0;
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
    return `${(value / (1024 * 1024)).toFixed(2)} MB`;
  }

  function formatDuration(seconds) {
    const total = Math.max(0, Number(seconds) || 0);
    const minutes = Math.floor(total / 60);
    const secs = Math.round(total % 60);
    if (minutes <= 0) return `${total.toFixed(1)} 秒`;
    return `${minutes} 分 ${String(secs).padStart(2, '0')} 秒`;
  }

  function formatClock(seconds) {
    const total = Math.max(0, Number(seconds) || 0);
    const minutes = Math.floor(total / 60);
    return `${minutes}:${String(Math.floor(total % 60)).padStart(2, '0')}`;
  }

  function formatTimeLimit(seconds) {
    return Number(seconds) % 60 === 0 ? `${Number(seconds) / 60} 分钟` : `${Number(seconds)} 秒`;
  }

  function confidenceText(value) {
    const n = Number(value);
    return Number.isFinite(n) ? n.toFixed(2) : '—';
  }

  function showToast(message) {
    if (!els.toast) return;
    els.toast.textContent = message;
    els.toast.classList.add('is-visible');
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => els.toast.classList.remove('is-visible'), 4200);
  }

  function makeUiError(payload, status) {
    const detail = payload && payload.detail;
    if (Array.isArray(detail)) {
      const message = detail.map((item) => item && (item.msg || item.message)).filter(Boolean).join('；');
      const error = new Error(message || '请求字段格式无效。');
      error.code = 'REQUEST_INVALID';
      error.details = detail;
      return error;
    }
    if (detail && typeof detail === 'object') {
      const error = new Error(detail.message || `请求失败（HTTP ${status}）`);
      error.code = detail.code || `HTTP_${status}`;
      error.details = detail.details || null;
      return error;
    }
    const error = new Error(typeof detail === 'string' && detail ? detail : `请求失败（HTTP ${status}）`);
    error.code = `HTTP_${status}`;
    error.details = null;
    return error;
  }

  async function readApiError(response) {
    let payload = null;
    try { payload = await response.json(); } catch (_) { payload = null; }
    return makeUiError(payload, response.status);
  }

  function errorText(error) {
    let text = error.message || '发生未知错误。';
    if (error.code && !text.includes(error.code)) text = `[${error.code}] ${text}`;
    const notes = error.details && Array.isArray(error.details.notes) ? error.details.notes : null;
    if (notes && notes.length) {
      const preview = notes.slice(0, 6).map((item) => {
        const label = item.note || (item.midi !== undefined ? `MIDI ${item.midi}` : '音符');
        const time = item.start_sec !== null && item.start_sec !== undefined ? ` @ ${Number(item.start_sec).toFixed(2)}s` : '';
        return `${label}${time}`;
      }).join('、');
      text += ` 涉及音符：${preview}${notes.length > 6 ? ` 等 ${notes.length} 个` : ''}。`;
    }
    return text;
  }

  function setFormError(message) {
    if (!els.formError) return;
    els.formError.textContent = message || '';
    els.formError.hidden = !message;
  }

  function extractExtension(name) {
    const clean = String(name || '').replace(/\\/g, '/').split('/').pop() || '';
    const dot = clean.lastIndexOf('.');
    return dot > 0 ? clean.slice(dot + 1).toLowerCase() : '';
  }

  function validateClientFile(file) {
    if (!file) return '请先选择一段音频文件。';
    const ext = extractExtension(file.name);
    if (!ALLOWED_EXT.includes(ext)) return '仅支持 WAV、MP3、FLAC、M4A、OGG 音频文件；请重新选择。';
    if (file.size === 0) return '这个文件是空的，无法作为音频处理。';
    const maxBytes = Number(state.limits.max_upload_mb) * 1024 * 1024;
    if (file.size > maxBytes) return `文件 ${formatBytes(file.size)} 超过上限 ${state.limits.max_upload_mb} MB；请压缩或换一段更短的音频。`;
    return null;
  }

  function setFile(file) {
    state.file = file || null;
    setFormError('');
    if (!els.selectedFile) return;
    if (!state.file) {
      els.selectedFile.hidden = true;
      return;
    }
    const ext = extractExtension(state.file.name);
    els.selectedFileExt.textContent = ext ? ext.toUpperCase() : 'AUDIO';
    els.selectedFileName.textContent = state.file.name;
    els.selectedFileMeta.textContent = `${formatBytes(state.file.size)} · 提交后由服务端 FFmpeg 完整解码校验`;
    els.selectedFile.hidden = false;
  }

  function updateLimitsUi(limits) {
    if (!limits) return;
    state.limits = { ...state.limits, ...limits };
    if (els.uploadLimitsNote) {
      els.uploadLimitsNote.textContent = `时长 ${state.limits.min_duration_sec} 秒–${formatTimeLimit(state.limits.max_duration_sec)} · 最大 ${state.limits.max_upload_mb} MB。上传后用 FFmpeg 完整解码确认文件有效；仅修改扩展名或损坏的文件会被拒绝。`;
    }
  }

  async function loadHealth() {
    const pill = els.healthIndicator;
    pill.classList.remove('is-ok', 'is-warn', 'is-error', 'is-loading');
    try {
      const response = await fetch('/health', { cache: 'no-store' });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      state.health = data;
      updateLimitsUi(data.limits);
      const missing = Object.entries(data.dependencies || {})
        .filter(([, item]) => !item || !item.ok)
        .map(([name]) => name);
      if (data.status === 'ok') {
        pill.classList.add('is-ok');
        els.healthText.textContent = '本机引擎就绪';
        pill.title = 'API、FFmpeg、Demucs htdemucs_6s、Basic Pitch、Node/alphaTab 均就绪';
      } else {
        pill.classList.add('is-warn');
        els.healthText.textContent = '部分依赖未就绪';
        pill.title = `未就绪：${missing.join('、') || '未知'}。运行 scripts\\setup.ps1 后重试。`;
      }
    } catch (error) {
      pill.classList.add('is-error');
      els.healthText.textContent = '无法连接服务';
      pill.title = `无法读取 /health：${error.message || error}`;
    }
  }

  function updateModeUi() {
    const checked = $('input[name="mode"]:checked', els.uploadForm);
    state.mode = checked ? checked.value : 'stems';
    $$('.mode-option', els.uploadForm).forEach((label) => {
      const selected = label.dataset.mode === state.mode;
      label.classList.toggle('is-selected', selected);
    });
    if (els.submitLabel) {
      if (state.busy) els.submitLabel.textContent = '正在上传并校验…';
      else if (state.mode === 'stems') els.submitLabel.textContent = '开始分离音轨';
      else if (state.mode === 'bass_remix') els.submitLabel.textContent = '开始生成 Bass Version';
      else els.submitLabel.textContent = '开始主旋律改成贝斯';
    }
  }

  function setModeUi(mode) {
    const radio = $(`input[name="mode"][value="${mode}"]`, els.uploadForm);
    if (radio) radio.checked = true;
    updateModeUi();
  }

  function setBusy(busy) {
    state.busy = busy;
    els.submitBtn.disabled = busy;
    els.uploadForm.setAttribute('aria-busy', busy ? 'true' : 'false');
    updateModeUi();
  }

  function updateUrl(jobId) {
    const url = new URL(window.location.href);
    if (jobId) url.searchParams.set('job', jobId);
    else url.searchParams.delete('job');
    window.history.replaceState({}, '', url);
  }

  async function submitUpload(event) {
    event.preventDefault();
    if (state.busy) return;
    const file = state.file || (els.fileInput.files && els.fileInput.files[0]) || null;
    const clientError = validateClientFile(file);
    if (clientError) {
      setFormError(clientError);
      els.dropZone.focus();
      return;
    }
    updateModeUi();
    const mode = state.mode;
    setFormError('');
    setBusy(true);
    try {
      const formData = new FormData();
      formData.append('mode', mode);
      formData.append('file', file, file.name);
      const response = await fetch('/api/jobs', { method: 'POST', body: formData });
      if (!response.ok) throw await readApiError(response);
      const job = await response.json();
      const seq = ++state.pollSeq;
      clearTimeout(state.pollTimer);
      await attachJob(job, seq, { fromSubmit: true });
      showToast('任务已提交。可以留在本页查看真实进度，刷新页面也会恢复这个任务。');
    } catch (error) {
      setFormError(errorText(error));
      showToast('上传未创建任务，请根据表单里的说明调整后重试。');
    } finally {
      setBusy(false);
    }
  }

  function setStatusPill(status, stageLabel) {
    const pill = els.jobStatusPill;
    pill.classList.remove('is-running', 'is-succeeded', 'is-failed');
    if (status === 'succeeded') {
      pill.classList.add('is-succeeded');
      pill.textContent = '已完成';
    } else if (status === 'failed') {
      pill.classList.add('is-failed');
      pill.textContent = '失败';
    } else if (status === 'queued') {
      pill.textContent = '排队中';
    } else {
      pill.classList.add('is-running');
      pill.textContent = stageLabel || '处理中';
    }
  }

  function renderWarnings(container, warnings, title) {
    if (!container) return;
    container.replaceChildren();
    const list = Array.isArray(warnings) ? warnings : [];
    if (!list.length) {
      container.hidden = true;
      return;
    }
    container.hidden = false;
    container.append(h('p', { class: 'warnings-title', text: `${title || '提示与注意事项'}（${list.length}）` }));
    const wrap = h('div', { class: 'warning-list' });
    for (const warning of list) {
      const item = typeof warning === 'string' ? { code: 'NOTE', message: warning } : warning;
      wrap.append(h('div', { class: 'warning-item' },
        h('span', { class: 'warning-code', text: item.code || 'NOTE' }),
        h('p', { text: item.message || String(item) }),
      ));
    }
    container.append(wrap);
  }

  function renderStageList(job) {
    els.stageList.replaceChildren();
    const stages = Array.isArray(job.stages) ? job.stages : [];
    const keys = stages.map((item) => item.key);
    const errorStage = job.status === 'failed' && job.error ? job.error.stage : null;
    const failedIndex = errorStage ? keys.indexOf(errorStage) : -1;
    const currentIndex = keys.indexOf(job.stage);
    stages.forEach((stage, index) => {
      let statusClass = 'is-pending';
      let mark = String(index + 1);
      if (job.status === 'succeeded') {
        statusClass = 'is-done';
        mark = '✓';
      } else if (job.status === 'failed') {
        if (failedIndex >= 0 && index === failedIndex) {
          statusClass = 'is-failed';
          mark = '×';
        } else if ((failedIndex >= 0 && index < failedIndex) || (failedIndex < 0 && job.stage_history && job.stage_history.some((item) => item.stage === stage.key))) {
          statusClass = 'is-done';
          mark = '✓';
        }
      } else if (index === currentIndex) {
        statusClass = 'is-current';
        mark = '●';
      } else if (currentIndex >= 0 && index < currentIndex) {
        statusClass = 'is-done';
        mark = '✓';
      } else if (job.stage_history && job.stage_history.some((item) => item.stage === stage.key)) {
        statusClass = 'is-done';
        mark = '✓';
      }
      const li = h('li', { class: `stage-item ${statusClass}` },
        h('span', { class: 'stage-mark', 'aria-hidden': 'true', text: mark }),
        h('span', { text: stage.label || STAGE_LABELS[stage.key] || stage.key }),
      );
      if (statusClass === 'is-current' || statusClass === 'is-failed') li.setAttribute('aria-current', 'step');
      els.stageList.append(li);
    });
  }

  function renderFailure(job) {
    const failure = job.error;
    if (job.status !== 'failed' || !failure) {
      els.failurePanel.hidden = true;
      return;
    }
    els.failurePanel.hidden = false;
    els.errorCode.textContent = failure.code || 'FAILED';
    els.errorStageLabel.textContent = `阶段：${STAGE_LABELS[failure.stage] || failure.stage || '未知'}`;
    els.errorMessage.textContent = failure.message || '任务未完成，但没有提供可读原因。';
    const notes = failure.details && Array.isArray(failure.details.notes) ? failure.details.notes : [];
    if (notes.length) {
      els.errorNotes.hidden = false;
      els.errorNotes.textContent = `涉及音符：${notes.slice(0, 8).map((item) => `${item.note || item.midi}${item.start_sec != null ? ` @ ${Number(item.start_sec).toFixed(2)}s` : ''}`).join('、')}${notes.length > 8 ? ` 等 ${notes.length} 个` : ''}`;
    } else {
      els.errorNotes.hidden = true;
      els.errorNotes.textContent = '';
    }
    els.suggestionButton.hidden = failure.code !== 'NO_BASS_DETECTED';
  }

  function renderJob(job) {
    state.job = job;
    const modeA = job.mode === 'stems';
    const stageLabel = STAGE_LABELS[job.stage] || job.stage;
    els.jobModeKicker.textContent = modeA
      ? '模式 A / STEMS · 分离音轨'
      : (job.mode === 'bass_remix'
        ? '模式 B / BASS REMIX · 改写为 Bass Version'
        : '模式 C / MELODY BASS · 主旋律改成贝斯');
    let title = `正在${stageLabel}`;
    if (job.status === 'queued') title = '排队等待分轨 worker';
    else if (job.status === 'succeeded') title = '处理完成 · 可以试听与下载';
    else if (job.status === 'failed') title = '任务未完成，没有交付结果';
    els.jobTitle.textContent = title;
    els.jobFile.textContent = `${job.original_filename} · ${formatDuration(job.duration_sec)} · 任务 ${job.id.slice(0, 8)}…`;
    setStatusPill(job.status, stageLabel);
    const progress = job.status === 'succeeded' ? 100 : Math.max(0, Math.min(100, Number(job.progress) || 0));
    els.progressFill.style.width = `${progress}%`;
    els.progressValue.textContent = `${progress}%`;
    els.progressTrack.setAttribute('aria-valuenow', String(progress));
    if (job.status === 'failed' && job.error) {
      els.stageLabel.textContent = `失败于：${STAGE_LABELS[job.error.stage] || job.error.stage}`;
    } else if (job.status === 'succeeded') {
      els.stageLabel.textContent = '所有阶段已完成 · 进度 100%';
    } else {
      els.stageLabel.textContent = stageLabel;
    }
    renderStageList(job);
    renderFailure(job);
    if (job.status === 'succeeded') renderWarnings(els.jobWarnings, [], '');
    else renderWarnings(els.jobWarnings, job.warnings || [], job.status === 'failed' ? '任务记录中的提示' : '处理中的提示');
  }

  function schedulePoll(jobId, seq) {
    clearTimeout(state.pollTimer);
    state.pollTimer = setTimeout(() => pollJob(jobId, seq), 1000);
  }

  async function pollJob(jobId, seq) {
    if (seq !== state.pollSeq) return;
    try {
      const response = await fetch(`/api/jobs/${jobId}`, { cache: 'no-store' });
      if (seq !== state.pollSeq) return;
      if (response.status === 404) {
        showRestoreFailure(new Error('该任务已不存在；任务 ID 可能无效，或本地数据已被清理。'), 'JOB_NOT_FOUND');
        return;
      }
      if (!response.ok) throw await readApiError(response);
      const job = await response.json();
      if (seq !== state.pollSeq) return;
      state.pollHadError = false;
      renderJob(job);
      if (job.status === 'succeeded') {
        await showResultForJob(job, seq);
      } else if (job.status !== 'failed') {
        schedulePoll(jobId, seq);
      }
    } catch (error) {
      if (seq !== state.pollSeq) return;
      if (!state.pollHadError) {
        state.pollHadError = true;
        showToast('暂时无法获取进度，正在自动重试；任务仍在后台持久队列中。');
      }
      clearTimeout(state.pollTimer);
      state.pollTimer = setTimeout(() => pollJob(jobId, seq), 2000);
    }
  }

  function useArtifact(result, key) {
    return (result.artifacts || []).find((item) => item.key === key) || null;
  }

  function downloadHref(artifact) {
    const query = new URLSearchParams({ download: '1' });
    if (artifact.revision) query.set('v', String(artifact.revision));
    return `${artifact.download_url}?${query.toString()}`;
  }

  function makeDownloadLink(artifact, label) {
    return h('a', {
      class: 'download-link',
      href: downloadHref(artifact),
      download: artifact.filename,
      'aria-label': `下载 ${artifact.filename}`,
    }, label || `下载 ${artifact.format.toUpperCase()}`);
  }

  function teardownAudio() {
    if (state.ab) {
      [state.ab.audioA, state.ab.audioB].forEach((audio) => {
        if (!audio) return;
        try { audio.pause(); audio.removeAttribute('src'); audio.load(); } catch (_) { /* noop */ }
      });
    }
    $$('audio', els.audioContainer).forEach((audio) => {
      try { audio.pause(); audio.removeAttribute('src'); audio.load(); } catch (_) { /* noop */ }
    });
    els.audioContainer.replaceChildren();
    state.ab = null;
  }

  function makeAudio(artifact, label) {
    const audio = document.createElement('audio');
    audio.controls = true;
    audio.preload = 'metadata';
    audio.src = artifact.preview_url;
    audio.setAttribute('controlslist', 'nodownload');
    audio.setAttribute('aria-label', `试听：${label || artifact.label}`);
    return audio;
  }

  function makeAudioCard(artifact, options = {}) {
    const titleRow = [
      options.letter ? h('span', { class: `letter-chip ${options.letter === 'B' ? 'is-b' : ''}`, 'aria-hidden': 'true', text: options.letter }) : null,
      h('span', { text: options.title || artifact.label }),
      options.badge ? h('span', { class: 'stems-badge', text: options.badge }) : null,
    ];
    return h('article', { class: `audio-card ${options.className || ''}` },
      h('div', { class: 'audio-head' },
        h('div', {},
          h('h4', { class: 'audio-title' }, titleRow),
          h('p', { class: 'audio-meta', text: options.description || artifact.description }),
        ),
      ),
      makeAudio(artifact, options.title || artifact.label),
      h('div', { class: 'audio-actions' },
        h('span', { class: 'audio-format', text: options.format || 'WAV · 44.1 kHz · 16-bit PCM · 立体声' }),
        makeDownloadLink(artifact, options.downloadLabel || `下载 ${artifact.format.toUpperCase()}`),
      ),
    );
  }

  function setupAB(result) {
    const audioA = $('#ab-audio-a', els.audioContainer);
    const audioB = $('#ab-audio-b', els.audioContainer);
    const panelA = $('[data-ab-panel="a"]', els.audioContainer);
    const panelB = $('[data-ab-panel="b"]', els.audioContainer);
    const buttons = $$('.ab-button', els.audioContainer);
    const statusText = $('#ab-status-text', els.audioContainer);
    if (!audioA || !audioB || !panelA || !panelB) return;
    const ab = { active: 'a', audioA, audioB, pending: { a: null, b: null }, switched: false };
    state.ab = ab;
    const audioFor = (key) => (key === 'a' ? audioA : audioB);
    const nameFor = (key) => (key === 'a' ? 'A · 原曲' : 'B · Bass Version 改写版');
    const applyPending = (key) => {
      const audio = audioFor(key);
      const pending = ab.pending[key];
      if (pending === null || pending === undefined) return;
      if (audio.readyState < 1) return;
      const limit = Number.isFinite(audio.duration) && audio.duration > 0 ? Math.max(0, audio.duration - 0.02) : pending;
      try { audio.currentTime = Math.min(Math.max(0, pending), limit); } catch (_) { /* retry on next metadata */ }
      ab.pending[key] = null;
    };
    audioA.addEventListener('loadedmetadata', () => applyPending('a'));
    audioB.addEventListener('loadedmetadata', () => applyPending('b'));
    audioA.addEventListener('play', () => { if (ab.active !== 'a') audioA.pause(); });
    audioB.addEventListener('play', () => { if (ab.active !== 'b') audioB.pause(); });
    const setActive = (next) => {
      if (next === ab.active) return;
      const from = audioFor(ab.active);
      const to = audioFor(next);
      const position = Number.isFinite(from.currentTime) ? from.currentTime : 0;
      const wasPlaying = !from.paused && !from.ended;
      const wasEnded = from.ended;
      from.pause();
      ab.pending[next] = position;
      if (to.readyState >= 1) applyPending(next);
      panelA.hidden = next !== 'a';
      panelB.hidden = next !== 'b';
      buttons.forEach((button) => button.setAttribute('aria-pressed', button.dataset.ab === next ? 'true' : 'false'));
      ab.active = next;
      ab.switched = true;
      if (statusText) {
        statusText.textContent = `当前：${nameFor(next)} · ${wasPlaying ? `从 ${formatClock(position)} 继续播放` : wasEnded ? '已到结尾（暂停）' : `暂停于 ${formatClock(position)}`} · 已切换 ${ab.switched ? '并同步位置' : ''}`;
      }
      if (wasPlaying && !wasEnded) {
        let playPromise = null;
        try { playPromise = to.play(); } catch (_) { playPromise = null; }
        if (playPromise && typeof playPromise.catch === 'function') {
          playPromise.catch(() => {
            if (statusText) statusText.textContent = `当前：${nameFor(next)} · 浏览器未允许自动继续播放，请按播放键从 ${formatClock(position)} 继续`;
            showToast('浏览器没有自动继续播放。位置已同步，按一次播放键即可。');
          });
        }
      }
    };
    buttons.forEach((button) => button.addEventListener('click', () => setActive(button.dataset.ab === 'b' ? 'b' : 'a')));
  }

  function renderAudio(result) {
    teardownAudio();
    const modeA = result.mode === 'stems';
    const melodyMode = result.mode === 'melody_bass';
    const original = useArtifact(result, 'original');
    if (modeA) {
      if (original) {
        els.audioContainer.append(h('div', { class: 'audio-primary' },
          makeAudioCard(original, {
            className: 'featured', badge: 'ORIGINAL', title: '原曲',
            description: '上传音频经 FFmpeg 解码后的预览副本；音高、速度与时长未改写。',
            downloadLabel: '下载原曲 WAV',
          }),
        ));
      }
      const grid = h('div', { class: 'audio-grid' });
      for (const name of STEM_ORDER) {
        const artifact = useArtifact(result, `stem_${name}`);
        if (!artifact) continue;
        grid.append(makeAudioCard(artifact, {
          className: name === 'bass' ? 'is-bass-stem' : '',
          badge: `STEM · ${name}`,
          title: `${STEM_LABELS[name] || name} · ${name}`,
          description: `${STEM_DESC[name] || name} · 独立试听与下载`,
        }));
      }
      els.audioContainer.append(grid);
      const footnote = h('p', { class: 'listen-footnote', text: '原曲与六条分离音轨都来自本任务的白名单 URL；每个播放器有独立的下载按钮。所有 WAV 为真实分轨的 PCM16 输出，静音轨也会保留并在提示中说明。' });
      els.audioContainer.append(footnote);
      return;
    }

    const bassVersion = useArtifact(result, 'bass_version');
    if (original && bassVersion) {
      const toggle = h('div', { class: 'ab-toggle', role: 'group', 'aria-label': 'A/B 试听对比切换' },
        h('button', { class: 'ab-button', type: 'button', dataset: { ab: 'a' }, 'aria-pressed': 'true' },
          h('span', { class: 'ab-letter', 'aria-hidden': 'true', text: 'A' }),
          h('span', {}, '原曲', h('small', { text: 'ORIGINAL' })),
        ),
        h('button', { class: 'ab-button', type: 'button', dataset: { ab: 'b' }, 'aria-pressed': 'false' },
          h('span', { class: 'ab-letter', 'aria-hidden': 'true', text: 'B' }),
          h('span', {}, melodyMode ? '主旋律 Bass 改编版' : 'Bass Version 改写版', h('small', { text: melodyMode ? 'MELODY BASS MIX' : 'NEW BASS MIX' })),
        ),
      );
      const panelFor = (key, artifact, title, text, letter) => h('div', { class: 'ab-panel', dataset: { abPanel: key } },
        h('h5', { text: title }),
        h('p', { text }),
        makeAudio(artifact, title),
        h('div', { class: 'ab-foot' },
          h('span', { class: 'audio-format', text: `WAV · 44.1 kHz · 16-bit PCM · 立体声 · ${letter === 'A' ? 'A / 原曲' : 'B / 改写版'}` }),
          makeDownloadLink(artifact, `下载 ${letter === 'A' ? '原曲' : 'Bass Version'} WAV`),
        ),
      );
      const panelA = panelFor('a', original, 'A · 原曲', '原始混音预览：这是对比的 A 面，保留原曲所有声音。', 'A');
      panelA.querySelector('audio').id = 'ab-audio-a';
      const panelB = panelFor('b', bassVersion, melodyMode ? 'B · 主旋律 Bass 改编版' : 'B · Bass Version 改写版', melodyMode
        ? '新合成贝斯演奏提取并改编后的主旋律 + 全部非贝斯原曲 stem；没有混回原贝斯分轨，鼓、人声、和弦伴奏的位置保持不变。主旋律自动提取初稿，建议 A/B 试听核对。'
        : '新合成贝斯 + 全部非贝斯原曲 stem；没有混回原贝斯分轨，主旋律、和弦伴奏、鼓与人声位置不变。', 'B');
      const audioB = panelB.querySelector('audio');
      audioB.id = 'ab-audio-b';
      audioB.preload = 'auto';
      panelA.querySelector('audio').preload = 'auto';
      panelB.hidden = true;
      const abCard = h('article', { class: 'ab-card' },
        h('div', { class: 'ab-top' },
          h('div', { class: 'ab-heading' },
            h('p', { class: 'card-kicker', text: 'A/B LISTENING · SAME TIMELINE' }),
            h('h4', { text: melodyMode ? '听主旋律改编为贝斯，其余保持' : '听低音层被替换，其余保持' }),
            h('p', { text: melodyMode
              ? 'A = 原曲；B = 主旋律 Bass 改编版。切换时把当前播放位置和播放/暂停状态带到另一侧，方便比较主旋律与贝斯改编的对应关系。'
              : 'A = 原曲；B = Bass Version 改写版。切换时把当前播放位置和播放/暂停状态带到另一侧，方便只比较低音层的变化。' }),
          ),
          toggle,
        ),
        h('p', { class: 'ab-status', id: 'ab-status', 'aria-live': 'polite' },
          h('span', { class: 'live-dot', 'aria-hidden': 'true' }),
          h('span', { id: 'ab-status-text', text: melodyMode ? '当前：A · 原曲 · 开始试听后点 B 对比主旋律贝斯改编' : '当前：A · 原曲 · 开始试听后点 B 对比低音层' }),
        ),
        panelA,
        panelB,
      );
      els.audioContainer.append(abCard);
    }
    const grid = h('div', { class: 'audio-grid remix-secondary' });
    const bassSolo = useArtifact(result, 'generated_bass');
    const accompaniment = useArtifact(result, 'accompaniment');
    if (bassSolo) {
      grid.append(makeAudioCard(bassSolo, {
        badge: melodyMode ? 'MELODY BASS ONLY' : 'NEW BASS ONLY', title: melodyMode ? '单独的主旋律贝斯' : '单独的新贝斯',
        description: melodyMode
          ? '由提取的主旋律事件经八度折叠后的 notes.json 直接交给本地合成器渲染；不含原曲，不经过二次识别或反扒。'
          : '由 notes.json 的生成事件直接交给本地合成器渲染；不含原曲，不经过二次识别或反扒。',
      }));
    }
    if (accompaniment) {
      grid.append(makeAudioCard(accompaniment, {
        badge: 'NON-BASS STEMS', title: '非贝斯伴奏',
        description: '全部非贝斯 stem 以原始相对增益相加，用于核对人声、主旋律、和弦伴奏与鼓被保留；不包含 bass 分轨。',
      }));
    }
    if (grid.childNodes.length) els.audioContainer.append(grid);
    els.audioContainer.append(h('p', { class: 'listen-footnote', text: 'A/B 面板只显示当前一侧的原生播放器，切换时暂停当前一侧、同步 currentTime 并继续播放另一侧；两个 audio 元素都来自白名单接口。单独新贝斯与非贝斯伴奏是独立试听入口。' }));
    setupAB(result);
  }

  function renderStats(result) {
    els.resultStats.replaceChildren();
    const modeA = result.mode === 'stems';
    const items = [
      { label: 'BPM', value: result.bpm != null ? String(result.bpm) : '—', hint: modeA ? '原贝斯转录默认网格，可重排' : '来自节拍分析 / 重排' },
      { label: '拍号', value: result.time_signature || '—', hint: modeA ? '默认 4/4，可仅重排' : '单一恒定拍号假设' },
      { label: '定弦', value: 'E1 A1 D2 G2', hint: '标准四弦 · 低 → 高' },
      { label: '目标音符', value: String(result.note_count ?? 0), hint: result.bar_count ? `${result.bar_count} 小节谱面` : '谱面音符事件' },
    ];
    if (modeA) {
      items.push({ label: '分轨模型', value: '6 stems', hint: 'htdemucs_6s 真实分离' });
      items.push({ label: '转录模型', value: 'Basic Pitch', hint: '原贝斯轨 · 单音目标线' });
    } else {
      items.push({ label: '调性估计', value: result.key_estimate || '—', hint: `调性置信 ${confidenceText(result.key_confidence)}` });
      items.push({ label: '和弦均值置信', value: confidenceText(result.harmony_confidence), hint: result.conservative_mode ? '低置信：保守路径' : `${result.harmony ? result.harmony.chord_count : 0} 个和弦分段` });
      if (result.mode === 'melody_bass') {
        const arrangement = result.arrangement || {};
        const mapping = arrangement.mapping || {};
        const mappingHint = mapping.mode === 'global_octave_shift' && mapping.global_octave_shift_semitones != null
          ? `全局八度移调 ${mapping.global_octave_shift_semitones > 0 ? '+' : ''}${mapping.global_octave_shift_semitones} 半音`
          : (mapping.per_note_octave_folded ? `${mapping.per_note_octave_folded} 个音逐音八度折叠` : '八度映射到贝斯音区');
        items.push({
          label: '主旋律来源',
          value: arrangement.source_label || arrangement.source_stem || '—',
          hint: `${arrangement.source_melody_count ?? '—'} 个旋律音 → ${arrangement.output_note_count ?? '—'} 个贝斯音 · ${mappingHint}`,
        });
      }
    }
    for (const item of items) {
      els.resultStats.append(h('div', { class: 'stat-item' },
        h('dt', { text: item.label }),
        h('dd', {}, item.value, h('small', { text: item.hint })),
      ));
    }
  }

  function renderDownloads(result) {
    els.downloadGroups.replaceChildren();
    const groups = Array.isArray(result.groups) ? result.groups : [];
    const dataGroup = groups.find((group) => group.key === 'data') || null;
    const primary = groups.filter((group) => group.key !== 'data');
    for (const group of primary) {
      const rows = h('div', { class: 'download-rows' });
      for (const artifact of group.artifacts || []) {
        rows.append(h('div', { class: 'download-row' },
          h('div', { class: 'download-row-copy' },
            h('strong', { text: artifact.label }),
            h('span', { text: `${artifact.filename} · ${formatBytes(artifact.size_bytes)}` }),
          ),
          h('a', {
            class: 'format-chip', href: downloadHref(artifact), download: artifact.filename,
            'aria-label': `下载 ${artifact.label}（${artifact.filename}）`,
          }, artifact.format.toUpperCase()),
        ));
      }
      els.downloadGroups.append(h('section', { class: 'download-group' },
        h('div', { class: 'download-group-head' },
          h('h4', { text: group.label }),
          h('span', { text: `${(group.artifacts || []).length} ITEMS` }),
        ),
        rows,
      ));
    }
    els.debugDownloads.replaceChildren();
    if (dataGroup && dataGroup.artifacts && dataGroup.artifacts.length) {
      els.debugDetails.hidden = false;
      for (const artifact of dataGroup.artifacts) {
        els.debugDownloads.append(h('a', {
          class: 'debug-chip', href: downloadHref(artifact), download: artifact.filename,
          'aria-label': `下载 ${artifact.filename}`, title: artifact.description || artifact.label,
        }, `${artifact.label} ↓`));
      }
    } else {
      els.debugDetails.hidden = true;
    }
  }

  function showRescoreError(message) {
    els.rescoreError.textContent = message || '';
    els.rescoreError.hidden = !message;
  }

  function setRescoreBusy(busy) {
    state.rescoreBusy = busy;
    els.rescoreBtn.disabled = busy;
    ['rescoreBpm', 'rescoreTs', 'rescoreFret'].forEach((key) => { els[key].disabled = busy; });
    els.rescoreBtnLabel.textContent = busy ? '正在重排并回读校验…' : '重排谱面并更新 .gp';
  }

  function setScoreStatus(text, className) {
    els.scoreRenderStatus.textContent = text;
    els.scoreRenderStatus.classList.remove('is-ok', 'is-error');
    if (className) els.scoreRenderStatus.classList.add(className);
  }

  function formatTabTime(ms) {
    const total = Math.max(0, Math.round((Number(ms) || 0) / 1000));
    return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
  }

  const TAB_NOTE_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B'];

  function tabMidiNoteName(midi) {
    const value = Math.round(Number(midi));
    if (!Number.isFinite(value)) return '—';
    return `${TAB_NOTE_NAMES[((value % 12) + 12) % 12]}${Math.floor(value / 12) - 1}`;
  }

  function tabBeatLabel(startBeat) {
    const beat = Math.round(((Number(startBeat) || 0) + 1) * 100) / 100;
    return Number.isInteger(beat) ? String(beat) : beat.toFixed(2).replace(/0+$/, '').replace(/\.$/, '');
  }

  function prepareTabScoreData(score) {
    const events = [];
    if (score && Array.isArray(score.bars)) {
      for (const bar of score.bars) {
        const barNumber = Number(bar.number) || (Number(bar.index) || 0) + 1;
        for (const raw of (bar.events || [])) {
          const start = Number(raw.start_tick);
          const duration = Number(raw.duration_ticks);
          if (!Number.isFinite(start) || !Number.isFinite(duration) || duration <= 0) continue;
          events.push({ ...raw, start_tick: start, end_tick: start + duration, duration_ticks: duration, bar_number: barNumber, _tabIndex: events.length });
        }
      }
    }
    events.sort((a, b) => a.start_tick - b.start_tick);
    return {
      totalTicks: Number(score && score.total_ticks) || 0,
      barCount: Number(score && score.bar_count) || 0,
      barTicks: Number(score && score.bar_ticks) || 0,
      logicalNoteCount: Number(score && (score.logical_note_count ?? score.note_count)) || 0,
      events,
    };
  }

  function findTabEventAtTick(tick) {
    const data = state.tabScore;
    if (!data || !data.events.length || !Number.isFinite(Number(tick))) return null;
    const target = Number(tick);
    let lo = 0;
    let hi = data.events.length - 1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      const event = data.events[mid];
      if (target < event.start_tick) hi = mid - 1;
      else if (target >= event.end_tick) lo = mid + 1;
      else return event;
    }
    return null;
  }

  function updateTabPlayheadState() {
    if (!els.scoreViewer) return;
    const tab = state.tab;
    const hasPosition = Boolean(tab.currentEvent) || Number(tab.currentTick) > 0;
    const pausedAtPosition = Boolean(tab.ready) && !tab.playing && !tab.completed && !tab.lastError && hasPosition;
    els.scoreViewer.classList.toggle('is-tab-playing', Boolean(tab.playing));
    els.scoreViewer.classList.toggle('is-tab-paused', pausedAtPosition);
  }

  function renderTabNowPlaying(force) {
    if (!els.tabCurrentNote) return;
    const tab = state.tab;
    const data = state.tabScore;
    const event = tab.currentEvent || null;
    const signature = [
      data ? 1 : 0, tab.ready ? 1 : 0, tab.playing ? 1 : 0,
      tab.completed ? 1 : 0, event ? event._tabIndex : -1, tab.lastError ? 1 : 0,
    ].join('|');
    if (!force && signature === state.tabNowSignature) return;
    state.tabNowSignature = signature;
    let tag = '待播放';
    let tagClass = '';
    let main = '正在准备本地音色…';
    let mainIsText = true;
    let detail = '谱面就绪后，这里会实时显示正在演奏的音符';
    let detailHighlight = false;
    if (tab.lastError) {
      tag = '不可用';
      tagClass = 'is-error';
      main = '演奏预览不可用';
      detail = tab.errorMessage || '请查看上方谱面错误信息后重试。';
    } else if (!tab.ready) {
      tag = '准备中';
      main = '正在准备本地音色…';
      detail = '谱面就绪后，这里会实时显示正在演奏的音符';
    } else if (tab.completed && !tab.playing) {
      tag = '完成';
      tagClass = 'is-complete';
      main = '演奏完成';
      detail = '点击“重新演奏”可再听一遍';
    } else if (event && event.kind === 'note') {
      if (tab.playing) {
        tag = event.tie_from_prev ? '延音' : '正在演奏';
        tagClass = event.tie_from_prev ? 'is-tie' : 'is-playing';
      } else {
        tag = '已暂停';
        tagClass = 'is-paused';
      }
      main = tabMidiNoteName(event.midi);
      mainIsText = false;
      const parts = [
        `第 ${event.bar_number} 小节`,
        `第 ${tabBeatLabel(event.start_beat)} 拍`,
        `${event.string_name || '—'} 弦`,
        `${event.fret} 品`,
      ];
      if (event.chord_symbol) {
        if (event.role === 'melody') {
          parts.push(`${event.chord_symbol} 和弦 · 主旋律改编`);
        } else {
          const roleText = event.role === 'root' ? '根音' : (event.role === 'fifth' ? '五度' : '');
          parts.push(`${event.chord_symbol} 和弦${roleText}`);
        }
      }
      if (event.tie_from_prev) parts.push('延音');
      detail = parts.join(' · ');
      detailHighlight = true;
    } else if (event && event.kind === 'rest') {
      tag = tab.playing ? '休止' : '已暂停';
      tagClass = tab.playing ? 'is-rest' : 'is-paused';
      main = '休止';
      mainIsText = false;
      detail = `第 ${event.bar_number} 小节 · 第 ${tabBeatLabel(event.start_beat)} 拍 · 等待下一音`;
    } else if (tab.playing) {
      tag = '演奏中';
      tagClass = 'is-playing';
      main = '…';
      mainIsText = false;
      detail = '正在定位当前音符…';
    } else {
      tag = '待播放';
      main = '准备就绪';
      detail = data
        ? `共 ${data.barCount} 小节 · ${data.logicalNoteCount} 个记谱音符 · 点击“播放谱面”开始`
        : '点击“播放谱面”开始演奏';
    }
    els.tabCurrentNoteTag.textContent = tag;
    els.tabCurrentNoteTag.className = `tab-now-tag ${tagClass}`.trim();
    els.tabCurrentNote.textContent = main;
    els.tabCurrentNote.classList.toggle('is-text', mainIsText);
    els.tabCurrentNoteDetail.textContent = detail;
    els.tabCurrentNoteDetail.classList.toggle('is-highlight', detailHighlight);
    updateTabPlayheadState();
  }

  function updateTabCurrentEvent(tick, force) {
    const value = Number(tick);
    state.tab.currentEvent = Number.isFinite(value) ? findTabEventAtTick(value) : null;
    state.tab.currentTick = Number.isFinite(value) ? value : 0;
    renderTabNowPlaying(force);
  }

  function setTabPlayerStatus(text, className) {
    els.tabPlayerStatus.textContent = text;
    els.tabPlayerStatus.classList.remove('is-ready', 'is-playing', 'is-complete', 'is-error');
    if (className) els.tabPlayerStatus.classList.add(className);
  }

  function updateTabPlayButton() {
    const tab = state.tab;
    const label = tab.playing ? '暂停演奏' : (tab.completed ? '重新演奏' : (tab.ready ? '播放谱面' : '正在准备音色…'));
    els.tabPlayBtn.classList.toggle('is-playing', tab.playing);
    els.tabPlayBtn.setAttribute('aria-pressed', tab.playing ? 'true' : 'false');
    els.tabPlayBtn.setAttribute('aria-label', tab.playing ? '暂停四线谱演奏预览' : '播放四线谱演奏预览');
    els.tabPlayIcon.textContent = tab.playing ? '❚❚' : (tab.completed ? '↻' : '▶');
    els.tabPlayLabel.textContent = label;
  }

  function setTabTransportEnabled(enabled) {
    els.tabPlayBtn.disabled = !enabled;
    els.tabStopBtn.disabled = !enabled;
    els.tabProgress.disabled = !enabled;
    els.tabSpeed.disabled = !enabled;
    els.tabLoop.disabled = !enabled;
  }

  function resetTabPlayerUi(statusText) {
    state.tab = { ready: false, playing: false, completed: false, durationMs: 0, currentEvent: null, currentTick: 0, lastError: false, errorMessage: '' };
    if (!els.tabPlayBtn) return;
    state.tabNowSignature = '';
    els.tabSpeed.value = '1';
    els.tabLoop.checked = false;
    els.tabProgress.value = '0';
    els.tabCurrentTime.textContent = '0:00';
    els.tabTotalTime.textContent = '0:00';
    setTabTransportEnabled(false);
    updateTabPlayButton();
    setTabPlayerStatus(statusText || '正在准备本地音色…', '');
    renderTabNowPlaying(true);
  }

  function tabPlayerError(message) {
    state.tab.playing = false;
    state.tab.lastError = true;
    state.tab.errorMessage = message || '演奏音色不可用';
    updateTabPlayButton();
    setTabPlayerStatus(message || '演奏音色不可用', 'is-error');
    renderTabNowPlaying(true);
  }

  function toggleTabPlayback() {
    const api = state.scoreApi;
    if (!api || !state.tab.ready) return;
    if (state.tab.playing) {
      try { api.pause(); } catch (error) { tabPlayerError(`暂停失败：${error.message || error}`); }
      return;
    }
    try {
      if (state.tab.completed && state.tab.durationMs > 0) api.timePosition = 0;
      const started = api.play();
      if (started === false) setTabPlayerStatus('音色或音频输出尚未就绪，请稍候再试。', 'is-error');
    } catch (error) {
      tabPlayerError(`播放失败：${error.message || error}`);
    }
  }

  function stopTabPlayback() {
    const api = state.scoreApi;
    if (!api || !state.tab.ready) return;
    try {
      state.tab.completed = false;
      api.stop();
      state.tab.currentEvent = null;
      state.tab.currentTick = 0;
      els.tabProgress.value = '0';
      els.tabCurrentTime.textContent = '0:00';
      setTabPlayerStatus('已停止，点击播放从头开始', '');
      renderTabNowPlaying(true);
    } catch (error) {
      tabPlayerError(`停止失败：${error.message || error}`);
    }
  }

  function disposeScore() {
    state.scoreRenderSeq += 1;
    if (state.scoreApi) {
      try { state.scoreApi.destroy(); } catch (_) { /* noop */ }
      state.scoreApi = null;
    }
    state.scoreObject = null;
    if (els.scoreViewer) els.scoreViewer.replaceChildren();
    state.tabScore = null;
    resetTabPlayerUi('正在准备本地音色…');
  }

  function showScoreError(message) {
    els.scoreLoading.hidden = true;
    els.scoreError.hidden = false;
    els.scoreError.replaceChildren();
    const copy = h('p', { text: `谱面渲染失败：${message} 音频与下载不受影响；可以重试加载。` });
    const retry = h('button', {
      class: 'secondary-button', type: 'button',
      onClick: () => { if (state.result) loadScorePreview(state.result); },
    }, '重新加载谱面');
    els.scoreError.append(copy, retry);
    setScoreStatus('渲染失败', 'is-error');
    tabPlayerError('谱面未就绪，演奏预览不可用');
  }

  async function loadScorePreview(result) {
    disposeScore();
    const seq = state.scoreRenderSeq;
    els.scoreError.hidden = true;
    els.scoreError.replaceChildren();
    els.scoreLoading.hidden = false;
    setScoreStatus('正在加载 bass.gp…', '');
    const artifact = useArtifact(result, 'bass_gp');
    if (!artifact) {
      showScoreError('结果中没有 bass_gp 产物。');
      return;
    }
    if (!window.alphaTab) {
      showScoreError('本地 alphaTab 浏览器运行包未能加载（/static/vendor/alphatab/alphaTab.min.js）。');
      return;
    }
    try {
      const fetchUrl = `${artifact.download_url}?v=${encodeURIComponent(result.score_revision || 0)}&t=${Date.now()}`;
      const scoreArtifact = useArtifact(result, 'score_json');
      const scorePromise = scoreArtifact
        ? fetch(`${scoreArtifact.download_url}?v=${encodeURIComponent(result.score_revision || 0)}&t=${Date.now()}`, { cache: 'no-store' })
          .then((scoreResponse) => (scoreResponse.ok ? scoreResponse.json() : null))
          .catch(() => null)
        : Promise.resolve(null);
      const [response, scorePayload] = await Promise.all([fetch(fetchUrl, { cache: 'no-store' }), scorePromise]);
      if (!response.ok) {
        let detail = `HTTP ${response.status}`;
        try { const payload = await response.json(); detail = makeUiError(payload, response.status).message; } catch (_) { /* noop */ }
        throw new Error(`无法下载 bass.gp（${detail}）。`);
      }
      const buffer = await response.arrayBuffer();
      if (seq !== state.scoreRenderSeq) return;
      const bytes = new Uint8Array(buffer);
      if (bytes.length < 100 || bytes[0] !== 0x50 || bytes[1] !== 0x4b) {
        throw new Error('返回的 bass.gp 不是有效的 ZIP/GP 容器（缺少 PK 头）。');
      }
      const parsed = window.alphaTab.importer.ScoreLoader.loadScoreFromBytes(bytes);
      const track = parsed.tracks && parsed.tracks[0];
      const staff = track && track.staves && track.staves[0];
      if (!parsed.tracks || parsed.tracks.length !== 1 || !track || track.staves.length !== 1 || !staff) {
        throw new Error('alphaTab 回读发现谱面不是“单轨单谱表”。');
      }
      const tuning = Array.from(staff.tuning || []).map(Number);
      // alphaTab exposes standard bass tuning in its string order, high to low: G2 D2 A1 E1.
      // The GPIF tuning pitches and internal strings still map to MIDI 43,38,33,28 => E1..G2 low to high.
      const expected = [43, 38, 33, 28];
      if (tuning.length !== 4 || tuning.some((value, index) => value !== expected[index])) {
        throw new Error(`alphaTab 回读的四弦定弦不符合标准贝斯 G2 D2 A1 E1（实际 ${JSON.stringify(tuning)}）。`);
      }
      if (staff.showTablature !== true) throw new Error('alphaTab 回读显示该轨未启用 Tab 指板谱。');
      state.scoreObject = parsed;
      if (scorePayload && Array.isArray(scorePayload.bars)) {
        state.tabScore = prepareTabScoreData(scorePayload);
        renderTabNowPlaying(true);
      }
      els.scoreViewer.replaceChildren();
      const narrow = window.innerWidth < 640;
      const settings = {
        core: {
          fontDirectory: '/static/vendor/alphatab/font/',
          useWorkers: false,
        },
        display: {
          layoutMode: window.alphaTab.LayoutMode.Page,
          staveProfile: window.alphaTab.StaveProfile.Tab,
          scale: narrow ? 0.76 : (window.innerWidth < 1000 ? 0.88 : 1.0),
          stretchForce: 1.0,
        },
        player: {
          playerMode: window.alphaTab.PlayerMode.EnabledSynthesizer,
          outputMode: window.alphaTab.PlayerOutputMode.WebAudioScriptProcessor,
          soundFont: '/static/vendor/alphatab/soundfont/sonivox.sf2',
          enableCursor: true,
          enableAnimatedBeatCursor: true,
          enableElementHighlighting: true,
          enableSeekToClick: true,
          enablePlaybackRangeSelection: false,
          scrollElement: els.scoreViewer,
          scrollMode: window.alphaTab.ScrollMode.Continuous,
        },
      };
      const api = new window.alphaTab.AlphaTabApi(els.scoreViewer, settings);
      state.scoreApi = api;
      api.playerReady.on(() => {
        if (seq !== state.scoreRenderSeq) return;
        state.tab.ready = true;
        state.tab.completed = false;
        state.tab.lastError = false;
        state.tab.errorMessage = '';
        state.tab.currentEvent = null;
        state.tab.currentTick = 0;
        els.tabSpeed.value = '1';
        els.tabLoop.checked = false;
        setTabTransportEnabled(true);
        try { api.playbackSpeed = 1; api.isLooping = false; } catch (_) { /* noop */ }
        renderTabNowPlaying(true);
        updateTabPlayButton();
        setTabPlayerStatus('本地音色已就绪，点击播放开始演奏', 'is-ready');
      });
      api.playerStateChanged.on((args) => {
        if (seq !== state.scoreRenderSeq) return;
        state.tab.playing = Number(args.state) === 1;
        if (state.tab.playing) state.tab.completed = false;
        updateTabPlayButton();
        if (state.tab.playing) {
          const speedText = els.tabSpeed.options[els.tabSpeed.selectedIndex]?.textContent || '1.0×';
          setTabPlayerStatus(`正在演奏 · ${speedText} 速度`, 'is-playing');
        } else if (state.tab.ready && !state.tab.completed) {
          setTabPlayerStatus(args.stopped ? '已停止，点击播放重新开始' : '已暂停，可继续播放', '');
        }
        renderTabNowPlaying();
      });
      api.playerPositionChanged.on((args) => {
        if (seq !== state.scoreRenderSeq) return;
        const endMs = Number(args.endTime) || 0;
        if (endMs > 0) {
          state.tab.durationMs = endMs;
          els.tabTotalTime.textContent = formatTabTime(endMs);
        }
        const currentMs = Math.max(0, Math.min(state.tab.durationMs || endMs, Number(args.currentTime) || 0));
        els.tabCurrentTime.textContent = formatTabTime(currentMs);
        const fraction = state.tab.durationMs > 0 ? (currentMs / state.tab.durationMs) : 0;
        if (state.tab.durationMs > 0) els.tabProgress.value = String(Math.round(fraction * 1000));
        const totalTicks = state.tabScore ? state.tabScore.totalTicks : 0;
        let currentTick = Number(args.currentTick);
        if (!Number.isFinite(currentTick)) currentTick = fraction * totalTicks;
        // Keep the idle / stopped state showing the ready summary. Once playing (or paused
        // on a selected position), every position update resolves to the sounding note/rest.
        if (state.tab.playing || state.tab.currentEvent) updateTabCurrentEvent(currentTick);
      });
      api.playerFinished.on(() => {
        if (seq !== state.scoreRenderSeq) return;
        state.tab.completed = true;
        state.tab.playing = api.playerState === 1;
        updateTabPlayButton();
        if (state.tab.playing) setTabPlayerStatus('循环演奏中…', 'is-playing');
        else setTabPlayerStatus('演奏完成，点击“重新演奏”可再听一遍', 'is-complete');
        renderTabNowPlaying();
      });
      api.soundFontLoad.on((args) => {
        if (seq !== state.scoreRenderSeq) return;
        const totalBytes = Number(args.total) || 0;
        const loadedBytes = Number(args.loaded) || 0;
        if (totalBytes > 0 && loadedBytes < totalBytes && !state.tab.ready) {
          setTabPlayerStatus(`正在加载本地音色 ${Math.round((loadedBytes / totalBytes) * 100)}%…`, '');
        }
      });
      api.error.on((error) => {
        if (seq !== state.scoreRenderSeq) return;
        tabPlayerError(`演奏音色加载失败：${error && error.message ? error.message : error}`);
      });
      if (api.player) {
        const onSynthFailure = (error) => {
          if (seq === state.scoreRenderSeq) tabPlayerError(`演奏音色加载失败：${error && error.message ? error.message : error}`);
        };
        if (api.player.soundFontLoadFailed && api.player.soundFontLoadFailed.on) {
          api.player.soundFontLoadFailed.on(onSynthFailure);
        }
        if (api.player.midiLoadFailed && api.player.midiLoadFailed.on) {
          api.player.midiLoadFailed.on(onSynthFailure);
        }
      }
      await new Promise((resolve, reject) => {
        let settled = false;
        const timer = setTimeout(() => {
          if (settled) return;
          settled = true;
          reject(new Error('alphaTab 排版超时（15 秒）。'));
        }, 15000);
        api.renderFinished.on(() => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          resolve();
        });
        try {
          api.renderScore(parsed, [0]);
        } catch (error) {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          reject(error);
        }
      });
      if (seq !== state.scoreRenderSeq) return;
      // With the player enabled alphaTab finishes layout slightly before the SVG/cursor DOM is
      // mounted (and before playerReady). Poll briefly instead of relying on a single fixed delay.
      let visible = null;
      const visibleDeadline = Date.now() + 8000;
      while (Date.now() < visibleDeadline) {
        if (seq !== state.scoreRenderSeq) return;
        visible = els.scoreViewer.querySelector('svg, canvas');
        if (visible) break;
        await new Promise((resolve) => setTimeout(resolve, 60));
      }
      if (seq !== state.scoreRenderSeq) return;
      if (!visible) throw new Error('alphaTab 已完成排版，但页面没有生成可见的谱面画布或 SVG。');
      els.scoreLoading.hidden = true;
      const noteCount = staff.bars.reduce((total, bar) => total + (bar.voices[0]?.beats || []).filter((beat) => !beat.isRest).length, 0);
      setScoreStatus(`四线谱已渲染 · ${staff.bars.length} 小节 · ${noteCount} 个记谱发声音`, 'is-ok');
    } catch (error) {
      if (seq !== state.scoreRenderSeq) return;
      disposeScore();
      showScoreError(error && error.message ? error.message : String(error));
    }
  }

  function renderResult(result, options = {}) {
    const preserveAudio = Boolean(options.preserveAudio);
    state.result = result;
    const modeA = result.mode === 'stems';
    const melodyMode = result.mode === 'melody_bass';
    els.resultSection.hidden = false;
    els.resultModeBadge.textContent = modeA
      ? 'MODE A · STEMS / 分离音轨'
      : (melodyMode ? 'MODE C · MELODY BASS / 主旋律改成贝斯' : 'MODE B · BASS REMIX / 改写为 Bass Version');
    els.resultModeBadge.classList.toggle('is-bass', !modeA);
    els.resultTitle.textContent = modeA
      ? '分离完成，原曲与独立音轨已就绪'
      : (melodyMode ? '主旋律 Bass 改编初稿已生成，可以对比试听' : 'Bass Version 初稿已生成，可以对比试听');
    els.resultFile.textContent = `${result.original_filename} · ${formatDuration(result.duration_sec)} · 本地任务 ${result.job_id.slice(0, 8)}…`;
    els.resultRevisionNote.textContent = `谱面版本 r${result.score_revision ?? 0} · 重排谱面只更新谱面，不改变已生成音频`;
    renderStats(result);
    const noticeParts = [];
    if (!modeA && result.auto_arrangement_notice) noticeParts.push(result.auto_arrangement_notice);
    if (result.score_notice) noticeParts.push(result.score_notice);
    if (!modeA && !melodyMode && result.conservative_mode) noticeParts.push(`和声识别处于保守路径：使用调性中心 ${result.key_estimate || '估计调性'} 的每小节主和弦，而非声称逐小节和弦完全可靠。`);
    els.resultNotice.textContent = noticeParts.join(' ');
    els.resultNotice.classList.toggle('is-conservative', !modeA && !melodyMode && Boolean(result.conservative_mode));
    renderWarnings(els.resultWarnings, result.warnings || [], '任务警告与提示');
    els.listenDesc.textContent = modeA
      ? '原曲与每条分离音轨都可独立试听；全部使用浏览器原生 audio controls，通过后端白名单 URL 加载并支持拖动进度。'
      : (melodyMode
        ? '主旋律 Bass 改编版与原曲可以直接 A/B 对比；另有单独的主旋律贝斯与非贝斯伴奏独立试听。全部通过后端白名单 URL 加载。'
        : 'Bass Version 与原曲可以直接 A/B 对比；另有单独的新贝斯与非贝斯伴奏独立试听。全部通过后端白名单 URL 加载。');
    if (!preserveAudio || !els.audioContainer.childNodes.length) renderAudio(result);
    renderDownloads(result);
    els.rescoreBpm.value = result.bpm != null ? String(result.bpm) : '';
    els.rescoreTs.value = ['4/4', '3/4', '2/4', '6/8'].includes(result.time_signature) ? result.time_signature : '4/4';
    els.rescoreFret.value = String(result.processing && result.processing.score ? result.processing.score.max_fret : 24);
    showRescoreError('');
    loadScorePreview(result);
  }

  async function showResultForJob(job, seq, options = {}) {
    const shouldScroll = options.scroll !== false;
    if (seq !== state.pollSeq) return;
    try {
      const response = await fetch(`/api/jobs/${job.id}/result`, { cache: 'no-store' });
      if (seq !== state.pollSeq) return;
      if (!response.ok) {
        if (response.status === 409) {
          schedulePoll(job.id, seq);
          return;
        }
        throw await readApiError(response);
      }
      const result = await response.json();
      if (seq !== state.pollSeq) return;
      renderResult(result, { preserveAudio: false });
      if (shouldScroll) els.resultSection.scrollIntoView({ behavior: scrollBehavior, block: 'start' });
      showToast(job.mode === 'stems'
        ? '分离、转录与四线谱校验已完成。'
        : (job.mode === 'melody_bass'
          ? '主旋律提取、贝斯改编、合成混音与四线谱校验已完成，可试听后下载。'
          : '自动编配初稿、合成混音与四线谱校验已完成，可试听后下载。'));
    } catch (error) {
      if (seq !== state.pollSeq) return;
      showToast(`结果暂时未能加载：${error.message || error}；正在重试。`);
      clearTimeout(state.pollTimer);
      state.pollTimer = setTimeout(() => pollJob(job.id, seq), 1800);
    }
  }

  async function attachJob(job, seq, options = {}) {
    if (seq !== state.pollSeq) return;
    state.jobId = job.id;
    state.job = job;
    state.result = null;
    state.pollHadError = false;
    teardownAudio();
    disposeScore();
    els.audioContainer.replaceChildren();
    els.resultSection.hidden = true;
    els.jobSection.hidden = false;
    els.progressPanel.hidden = false;
    setModeUi(job.mode);
    updateUrl(job.id);
    renderJob(job);
    if (options.fromSubmit) els.jobSection.scrollIntoView({ behavior: scrollBehavior, block: 'start' });
    if (job.status === 'succeeded') {
      await showResultForJob(job, seq, { scroll: false });
      if (options.restored) els.jobSection.scrollIntoView({ behavior: 'auto', block: 'start' });
    }
    else if (job.status !== 'failed') schedulePoll(job.id, seq);
  }

  function showRestoringState(jobId) {
    els.jobSection.hidden = false;
    els.resultSection.hidden = true;
    els.jobModeKicker.textContent = 'RESTORE SESSION';
    els.jobTitle.textContent = '正在恢复任务…';
    els.jobFile.textContent = `任务 ${jobId}`;
    els.jobStatusPill.className = 'status-pill is-running';
    els.jobStatusPill.textContent = '加载中';
    els.progressPanel.hidden = true;
    els.failurePanel.hidden = true;
    els.jobWarnings.hidden = true;
  }

  function showRestoreFailure(error, code) {
    els.jobSection.hidden = false;
    els.resultSection.hidden = true;
    els.jobModeKicker.textContent = 'TASK NOT FOUND';
    els.jobTitle.textContent = '无法恢复这个任务';
    els.jobFile.textContent = state.jobId ? `任务 ${state.jobId}` : '';
    els.jobStatusPill.className = 'status-pill is-failed';
    els.jobStatusPill.textContent = '失败';
    els.progressPanel.hidden = true;
    els.failurePanel.hidden = false;
    els.errorCode.textContent = code || 'JOB_NOT_FOUND';
    els.errorStageLabel.textContent = '阶段：加载任务';
    els.errorMessage.textContent = error.message || '任务不存在，或本地数据已被清理。';
    els.errorNotes.hidden = true;
    els.suggestionButton.hidden = true;
    els.jobWarnings.hidden = true;
    const url = new URL(window.location.href);
    url.searchParams.delete('job');
    window.history.replaceState({}, '', url);
  }

  async function restoreJob(jobId) {
    const seq = ++state.pollSeq;
    state.jobId = jobId;
    state.job = null;
    state.result = null;
    setModeUi('stems');
    showRestoringState(jobId);
    try {
      const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}`, { cache: 'no-store' });
      if (seq !== state.pollSeq) return;
      if (!response.ok) {
        const error = response.status === 404
          ? Object.assign(new Error('找不到这个任务；它可能来自另一个本地数据目录，或已被清理。'), { code: 'JOB_NOT_FOUND' })
          : await readApiError(response);
        showRestoreFailure(error, error.code);
        return;
      }
      const job = await response.json();
      if (seq !== state.pollSeq) return;
      els.progressPanel.hidden = false;
      await attachJob(job, seq, { fromSubmit: false, restored: true });
    } catch (error) {
      if (seq !== state.pollSeq) return;
      showRestoreFailure(new Error(`无法连接服务读取任务：${error.message || error}`), 'CONNECTION_ERROR');
    }
  }

  async function submitRescore(event) {
    event.preventDefault();
    if (state.rescoreBusy || !state.result || !state.jobId) return;
    const bpm = Number(els.rescoreBpm.value);
    const timeSignature = els.rescoreTs.value;
    const maxFret = Number(els.rescoreFret.value);
    if (!Number.isInteger(bpm) || bpm < 30 || bpm > 300) {
      showRescoreError('BPM 需为 30–300 的整数（Guitar Pro 谱面速度不支持小数）。');
      els.rescoreBpm.focus();
      return;
    }
    if (!Number.isInteger(maxFret) || maxFret < 0 || maxFret > 24) {
      showRescoreError('最大品数需为 0–24 的整数。');
      els.rescoreFret.focus();
      return;
    }
    showRescoreError('');
    setRescoreBusy(true);
    try {
      const response = await fetch(`/api/jobs/${state.jobId}/rescore`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ bpm, time_signature: timeSignature, max_fret: maxFret }),
      });
      let payload = null;
      try { payload = await response.json(); } catch (_) { payload = null; }
      if (!response.ok) throw makeUiError(payload, response.status);
      state.job = { ...state.job, bpm: payload.bpm, time_signature: payload.time_signature, note_count: payload.note_count, score_revision: payload.score_revision, warnings: payload.warnings, status: 'succeeded', stage: 'succeeded' };
      renderResult(payload, { preserveAudio: true });
      showToast('谱面已重排并更新 .gp；音频与 notes.json 未改变。');
    } catch (error) {
      showRescoreError(errorText(error));
    } finally {
      setRescoreBusy(false);
    }
  }

  function bindEvents() {
    $$('input[name="mode"]', els.uploadForm).forEach((radio) => radio.addEventListener('change', updateModeUi));
    els.dropZone.addEventListener('click', () => els.fileInput.click());
    els.dropZone.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        els.fileInput.click();
      }
    });
    els.fileInput.addEventListener('change', () => {
      const file = els.fileInput.files && els.fileInput.files[0];
      if (file) setFile(file);
    });
    els.clearFileBtn.addEventListener('click', () => {
      els.fileInput.value = '';
      setFile(null);
      els.fileInput.click();
    });
    for (const eventName of ['dragenter', 'dragover']) {
      els.dropZone.addEventListener(eventName, (event) => {
        event.preventDefault();
        if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
        els.dropZone.classList.add('is-dragging');
      });
    }
    for (const eventName of ['dragleave', 'dragend']) {
      els.dropZone.addEventListener(eventName, (event) => {
        event.preventDefault();
        els.dropZone.classList.remove('is-dragging');
      });
    }
    els.dropZone.addEventListener('drop', (event) => {
      event.preventDefault();
      els.dropZone.classList.remove('is-dragging');
      const files = event.dataTransfer && event.dataTransfer.files;
      if (files && files.length) {
        const file = files[0];
        setFile(file);
        const clientError = validateClientFile(file);
        if (clientError) setFormError(clientError);
      }
    });
    els.uploadForm.addEventListener('submit', submitUpload);
    els.suggestionButton.addEventListener('click', () => {
      setModeUi('melody_bass');
      $('#workspace').scrollIntoView({ behavior: scrollBehavior, block: 'start' });
      showToast('已切换到「主旋律改成贝斯」。请重新选择同一音频并提交。');
      els.dropZone.focus();
    });
    els.rescoreForm.addEventListener('submit', submitRescore);
    els.tabPlayBtn.addEventListener('click', toggleTabPlayback);
    els.tabStopBtn.addEventListener('click', stopTabPlayback);
    els.tabProgress.addEventListener('input', () => {
      const api = state.scoreApi;
      if (!api || !state.tab.ready || state.tab.durationMs <= 0) return;
      const ratio = Number(els.tabProgress.value) / 1000;
      const targetMs = ratio * state.tab.durationMs;
      els.tabCurrentTime.textContent = formatTabTime(targetMs);
      if (state.tab.completed && targetMs < state.tab.durationMs - 80) {
        state.tab.completed = false;
        updateTabPlayButton();
      }
      try {
        api.timePosition = targetMs;
        const totalTicks = state.tabScore ? state.tabScore.totalTicks : 0;
        updateTabCurrentEvent(ratio * totalTicks, true);
        if (!state.tab.playing) setTabPlayerStatus('已定位到新的演奏位置', '');
      } catch (_) { /* position events will resync the slider */ }
    });
    els.tabSpeed.addEventListener('change', () => {
      const api = state.scoreApi;
      const speed = Number(els.tabSpeed.value) || 1;
      if (api && state.tab.ready) {
        try {
          api.playbackSpeed = speed;
          if (state.tab.playing) {
            const speedText = els.tabSpeed.options[els.tabSpeed.selectedIndex]?.textContent || `${speed}×`;
            setTabPlayerStatus(`正在演奏 · ${speedText} 速度`, 'is-playing');
          }
        } catch (error) {
          tabPlayerError(`切换速度失败：${error.message || error}`);
        }
      }
    });
    els.tabLoop.addEventListener('change', () => {
      if (state.scoreApi && state.tab.ready) {
        try { state.scoreApi.isLooping = els.tabLoop.checked; } catch (_) { /* noop */ }
      }
    });
    let resizeTimer = null;
    window.addEventListener('resize', () => {
      if (Math.abs(window.innerWidth - state.lastWidth) < 50) return;
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        state.lastWidth = window.innerWidth;
        if (state.result && !state.rescoreBusy) loadScorePreview(state.result);
      }, 350);
    });
  }

  async function init() {
    cacheElements();
    bindEvents();
    updateModeUi();
    loadHealth();
    const params = new URLSearchParams(window.location.search);
    const jobId = params.get('job');
    if (jobId) await restoreJob(jobId);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
