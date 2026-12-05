/* 截图转代码面板前端：只负责渲染与收集输入，网络/文件/剪贴板都在扩展主进程 */
(function () {
  'use strict';

  const vscode = acquireVsCodeApi();
  const $ = (id) => document.getElementById(id);

  const els = {
    app: $('app'),
    history: $('history'),
    historyCount: $('history-count'),
    historyEmpty: $('history-empty'),
    welcome: $('welcome'),
    detail: $('detail'),
    dot: $('d-dot'),
    time: $('d-time'),
    status: $('d-status'),
    name: $('d-name'),
    progress: $('d-progress'),
    bar: $('d-bar'),
    stage: $('d-stage'),
    retry: $('btn-retry'),
    cancel: $('btn-cancel'),
    del: $('btn-delete'),
    newWindow: $('btn-new-window'),
    tabs: $('tabs'),
    dirty: $('dirty'),
    revert: $('btn-revert'),
    save: $('btn-save'),
    paneMd: $('pane-md'),
    paneTex: $('pane-tex'),
    paneImage: $('pane-image'),
    paneSource: $('pane-source'),
    editorMd: $('editor-md'),
    editorTex: $('editor-tex'),
    metaMd: $('meta-md'),
    metaTex: $('meta-tex'),
    copyMd: $('btn-copy-md'),
    copyTex: $('btn-copy-tex'),
    newdocMd: $('btn-newdoc-md'),
    newdocTex: $('btn-newdoc-tex'),
    insertMd: $('btn-insert-md'),
    insertTex: $('btn-insert-tex'),
    imageMeta: $('image-meta'),
    texImage: $('tex-image'),
    imageEmpty: $('image-empty'),
    imagePending: $('image-pending'),
    genImage: $('btn-gen-image'),
    copyImage: $('btn-copy-image'),
    saveImage: $('btn-save-image'),
    sourceImage: $('source-image'),
    renderToggle: $('opt-render-image'),
    toast: $('toast'),
  };

  const state = {
    shots: [],
    detail: null,
    currentId: null,
    tab: 'md',
    drafts: new Map(), // `${shotId}:md|tex` -> { value, dirty }
    lastSourceId: null,
    toastTimer: null,
  };

  const STATUS_TEXT = {
    queued: '排队中',
    running: '识别中',
    done: '完成',
    failed: '失败',
    cancelled: '已取消',
    interrupted: '已中断',
  };
  const ACTIVE = new Set(['queued', 'running']);
  const FAILED = new Set(['failed', 'cancelled', 'interrupted']);

  function post(type, extra) {
    vscode.postMessage(Object.assign({ type }, extra || {}));
  }

  function fmtTime(iso) {
    if (!iso) return '';
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return String(iso).slice(0, 16);
    const pad = (n) => String(n).padStart(2, '0');
    return `${date.getMonth() + 1}-${pad(date.getDate())} ` +
      `${pad(date.getHours())}:${pad(date.getMinutes())}`;
  }

  function statusText(status) {
    return STATUS_TEXT[status] || status || '';
  }

  function isTextTab() {
    return state.tab === 'md' || state.tab === 'tex';
  }

  function editorFor(lang) {
    return lang === 'tex' ? els.editorTex : els.editorMd;
  }

  function draftKey(id, lang) {
    return `${id}:${lang}`;
  }

  function getDraft(id, lang) {
    return state.drafts.get(draftKey(id, lang)) || null;
  }

  function setDraft(id, lang, value) {
    const serverText = state.detail
      ? (lang === 'tex' ? state.detail.tex : state.detail.md) || ''
      : '';
    if (value === serverText) {
      state.drafts.delete(draftKey(id, lang));
    } else {
      state.drafts.set(draftKey(id, lang), { value, dirty: true });
    }
  }

  function currentShot() {
    return state.detail ? state.detail.shot : null;
  }

  function secondsText(value) {
    const n = Number(value);
    return Number.isFinite(n) && n > 0 ? `${n.toFixed(1)} s` : '';
  }

  // ---------- 历史列表 ----------

  function historyMeta(shot) {
    const parts = [fmtTime(shot.created_at)];
    if (shot.status === 'done') {
      const chars = Number(shot.md_chars) || 0;
      parts.push(`MD ${chars.toLocaleString()} 字`);
      if (shot.tex_ok) parts.push('TeX');
      if (shot.image) parts.push('长图');
      const elapsed = secondsText(shot.elapsed_s);
      if (elapsed) parts.push(elapsed);
    } else if (ACTIVE.has(shot.status)) {
      parts.push(`${Math.max(0, Number(shot.progress) || 0)}%`);
    } else {
      parts.push(statusText(shot.status));
    }
    return parts.join(' · ');
  }

  function renderHistory() {
    els.history.textContent = '';
    els.historyCount.textContent = String(state.shots.length);
    els.historyEmpty.classList.toggle('hidden', state.shots.length > 0);

    for (const shot of state.shots) {
      const item = document.createElement('button');
      item.type = 'button';
      item.className = 'hist-item' + (shot.id === state.currentId ? ' active' : '');
      item.title = shot.input_name || '';

      const dot = document.createElement('span');
      dot.className = `dot ${shot.status || ''}`;
      item.appendChild(dot);

      const main = document.createElement('span');
      main.className = 'hist-main';

      const snippet = document.createElement('span');
      snippet.className = 'hist-snippet';
      snippet.textContent = shot.snippet ||
        (ACTIVE.has(shot.status) ? '识别中…' : '（无文本）');
      main.appendChild(snippet);

      const meta = document.createElement('span');
      meta.className = 'hist-meta';
      meta.textContent = historyMeta(shot);
      main.appendChild(meta);

      item.appendChild(main);
      item.addEventListener('click', () => post('select', { id: shot.id }));
      els.history.appendChild(item);
    }
  }

  // ---------- 详情 ----------

  function applyEditors() {
    const detail = state.detail;
    if (!detail) return;
    const id = detail.shot.id;
    for (const lang of ['md', 'tex']) {
      const editor = editorFor(lang);
      const draft = getDraft(id, lang);
      const text = draft && draft.dirty
        ? draft.value
        : (lang === 'tex' ? detail.tex : detail.md) || '';
      if (editor.value !== text) editor.value = text;
    }
    updateActions();
  }

  function currentDraft() {
    if (!state.currentId || !isTextTab()) return null;
    return getDraft(state.currentId, state.tab);
  }

  function updateActions() {
    const shot = currentShot();
    if (!shot) return;
    const detail = state.detail;
    const active = ACTIVE.has(shot.status);
    const draft = currentDraft();
    const dirty = !!(draft && draft.dirty) && isTextTab();

    els.dirty.classList.toggle('hidden', !dirty);
    els.save.classList.toggle('hidden', !dirty);
    els.revert.classList.toggle('hidden', !dirty);

    const mdText = els.editorMd.value;
    const texText = els.editorTex.value;
    const canMd = !active && !!mdText.trim();
    const canTex = !active && !!texText.trim();
    els.copyMd.disabled = !canMd;
    els.newdocMd.disabled = !canMd;
    els.insertMd.disabled = !canMd;
    els.copyTex.disabled = !canTex;
    els.newdocTex.disabled = !canTex;
    els.insertTex.disabled = !canTex;

    els.metaMd.textContent = mdText
      ? `${mdText.length.toLocaleString()} 字符`
      : (active ? '识别中…' : '暂无 Markdown');
    let texMeta = texText ? `${texText.length.toLocaleString()} 字符` : '暂无 TeX 片段';
    if (!texText && shot.tex_error) texMeta += ` · ${shot.tex_error}`;
    els.metaTex.textContent = texMeta;

    // 图片页
    const hasImage = !!detail.image;
    const pending = !!shot.image_pending;
    els.genImage.disabled = active || !canTex;
    els.genImage.textContent = hasImage ? '重新生成' : '生成图片';
    els.copyImage.disabled = !hasImage;
    els.saveImage.disabled = !hasImage;
    if (pending) {
      els.imageMeta.textContent = '后台编译中…';
    } else if (hasImage) {
      const info = detail.image || {};
      const pages = info.pages ? `${info.pages} 页` : '长图';
      const size = info.width && info.height ? ` · ${info.width}×${info.height}` : '';
      els.imageMeta.textContent = pages + size;
    } else {
      els.imageMeta.textContent = shot.image_error
        ? `生成失败：${shot.image_error}`
        : (texText ? '尚无长图' : '需要先生成 TeX 片段');
    }
  }

  function renderImage() {
    const detail = state.detail;
    if (!detail) return;
    const shot = detail.shot;
    const pending = !!shot.image_pending;
    const hasImage = !!detail.image;

    els.imagePending.classList.toggle('hidden', !pending);
    els.texImage.classList.toggle('hidden', pending || !hasImage);
    els.imageEmpty.classList.toggle('hidden', pending || hasImage);

    if (hasImage && !pending) {
      if (els.texImage.dataset.url !== detail.texImageUrl) {
        els.texImage.dataset.url = detail.texImageUrl;
        els.texImage.src = detail.texImageUrl;
      }
    } else {
      els.texImage.removeAttribute('src');
      delete els.texImage.dataset.url;
    }

    if (!hasImage && !pending) {
      els.imageEmpty.innerHTML = shot.image_error
        ? '长图生成失败<br /><span class="muted"></span>'
        : '还没有长图<br /><span class="muted">点「生成图片」把当前 TeX 编译成长图</span>';
      if (shot.image_error) {
        els.imageEmpty.querySelector('.muted').textContent = shot.image_error;
      }
    }
  }

  function renderDetail() {
    const detail = state.detail;
    if (!detail) {
      els.welcome.classList.remove('hidden');
      els.detail.classList.add('hidden');
      updateActions();
      return;
    }

    els.welcome.classList.add('hidden');
    els.detail.classList.remove('hidden');

    const shot = detail.shot;
    const active = ACTIVE.has(shot.status);
    const failed = FAILED.has(shot.status);

    els.dot.className = `dot ${shot.status || ''}`;
    els.time.textContent = fmtTime(shot.finished_at || shot.created_at);
    els.status.textContent = statusText(shot.status);
    els.name.textContent = shot.input_name || '';

    els.progress.classList.toggle('hidden', !(active || failed));
    const percent = Math.max(0, Math.min(100, Number(shot.progress) || 0));
    els.bar.style.width = `${percent}%`;
    if (failed) {
      els.stage.textContent = shot.error || statusText(shot.status);
      els.stage.classList.add('error');
    } else {
      els.stage.textContent = shot.stage || '准备中…';
      els.stage.classList.remove('error');
    }

    els.retry.classList.toggle('hidden', !failed);
    els.cancel.classList.toggle('hidden', !active);
    els.del.disabled = active;

    if (state.lastSourceId !== shot.id) {
      state.lastSourceId = shot.id;
      els.sourceImage.src = detail.sourceUrl;
    }

    applyEditors();
    renderImage();
  }

  function switchTab(tab) {
    state.tab = tab;
    for (const button of els.tabs.querySelectorAll('.tab')) {
      button.classList.toggle('active', button.dataset.tab === tab);
      button.setAttribute('aria-selected', button.dataset.tab === tab ? 'true' : 'false');
    }
    els.paneMd.classList.toggle('hidden', tab !== 'md');
    els.paneTex.classList.toggle('hidden', tab !== 'tex');
    els.paneImage.classList.toggle('hidden', tab !== 'image');
    els.paneSource.classList.toggle('hidden', tab !== 'source');
    updateActions();
  }

  // ---------- 提示 ----------

  function showToast(text, kind, ms) {
    if (!text) return;
    els.toast.textContent = text;
    els.toast.className = `toast ${kind || ''}`.trim();
    els.toast.classList.remove('hidden');
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      els.toast.classList.add('hidden');
    }, ms || (kind === 'error' ? 6000 : 2600));
  }

  // ---------- 事件 ----------

  function startFromClipboard() {
    post('createClipboard');
  }

  function startFromFile() {
    post('createFile');
  }

  function saveCurrent() {
    if (!state.currentId || !isTextTab()) return;
    const draft = currentDraft();
    if (!draft || !draft.dirty) return;
    post('save', {
      id: state.currentId,
      lang: state.tab,
      content: editorFor(state.tab).value,
    });
  }

  function revertCurrent() {
    if (!state.currentId || !isTextTab()) return;
    state.drafts.delete(draftKey(state.currentId, state.tab));
    applyEditors();
    showToast('已还原为识别结果');
  }

  function copyCurrent() {
    if (!isTextTab()) return;
    post('copyText', { text: editorFor(state.tab).value });
  }

  function insertCurrent(mode) {
    if (!isTextTab()) return;
    post('insert', {
      text: editorFor(state.tab).value,
      lang: state.tab,
      mode: mode || 'insert',
    });
  }

  $('btn-paste').addEventListener('click', startFromClipboard);
  $('btn-paste-2').addEventListener('click', startFromClipboard);
  $('btn-file').addEventListener('click', startFromFile);
  $('btn-file-2').addEventListener('click', startFromFile);
  $('btn-refresh').addEventListener('click', () => post('refresh'));
  $('btn-log').addEventListener('click', () => post('showLog'));
  $('btn-settings').addEventListener('click', () => post('revealSettings'));

  // 编译图片开关：写回 VSCode 设置，只影响之后新提交的截图
  els.renderToggle.addEventListener('change', () => {
    post('setRenderImage', { value: els.renderToggle.checked });
  });

  $('btn-side').addEventListener('click', () => {
    els.app.classList.toggle('hide-side');
    const hidden = els.app.classList.contains('hide-side');
    const saved = vscode.getState() || {};
    vscode.setState(Object.assign({}, saved, { sideHidden: hidden }));
  });

  els.newWindow.addEventListener('click', () => post('newWindow'));
  els.del.addEventListener('click', () => {
    if (state.currentId) post('delete', { id: state.currentId });
  });
  els.retry.addEventListener('click', () => {
    if (state.currentId) post('retry', { id: state.currentId });
  });
  els.cancel.addEventListener('click', () => {
    if (state.currentId) post('cancel', { id: state.currentId });
  });

  els.save.addEventListener('click', saveCurrent);
  els.revert.addEventListener('click', revertCurrent);
  els.copyMd.addEventListener('click', copyCurrent);
  els.copyTex.addEventListener('click', copyCurrent);
  els.newdocMd.addEventListener('click', () => insertCurrent('newDoc'));
  els.newdocTex.addEventListener('click', () => insertCurrent('newDoc'));
  els.insertMd.addEventListener('click', () => insertCurrent('insert'));
  els.insertTex.addEventListener('click', () => insertCurrent('insert'));

  els.genImage.addEventListener('click', () => {
    if (state.currentId) post('generateImage', { id: state.currentId });
  });
  els.copyImage.addEventListener('click', () => {
    if (state.currentId) post('copyImage', { id: state.currentId });
  });
  els.saveImage.addEventListener('click', () => {
    if (state.currentId) post('downloadImage', { id: state.currentId });
  });

  for (const button of els.tabs.querySelectorAll('.tab')) {
    button.addEventListener('click', () => switchTab(button.dataset.tab));
  }

  for (const lang of ['md', 'tex']) {
    const editor = editorFor(lang);
    editor.addEventListener('input', () => {
      if (!state.currentId) return;
      setDraft(state.currentId, lang, editor.value);
      updateActions();
    });
    editor.addEventListener('keydown', (event) => {
      const mod = event.ctrlKey || event.metaKey;
      if (mod && event.key.toLowerCase() === 's') {
        event.preventDefault();
        saveCurrent();
      } else if (mod && event.key === 'Enter') {
        event.preventDefault();
        insertCurrent('insert');
      }
    });
  }

  // ---------- 主进程消息 ----------

  window.addEventListener('message', (event) => {
    const message = event.data || {};
    switch (message.type) {
      case 'history':
        state.shots = Array.isArray(message.shots) ? message.shots : [];
        renderHistory();
        break;

      case 'detail': {
        const detail = message.detail;
        if (!detail || !detail.shot) break;
        if (state.currentId !== detail.shot.id) {
          state.currentId = detail.shot.id;
          state.lastSourceId = null;
        }
        state.detail = detail;
        renderDetail();
        renderHistory();
        break;
      }

      case 'cleared':
        state.detail = null;
        state.currentId = null;
        state.lastSourceId = null;
        els.detail.classList.add('hidden');
        els.welcome.classList.remove('hidden');
        renderHistory();
        break;

      case 'saved': {
        if (message.id && message.lang) {
          // 保存期间用户可能又敲了字：只有内容仍然等于刚保存的版本才清草稿
          const editor = editorFor(message.lang);
          if (editor.value === message.content) {
            state.drafts.delete(draftKey(message.id, message.lang));
          }
          // 不立刻 applyEditors：此时 state.detail 还是保存前的旧内容，
          // 等随后的 detail 消息带回新内容再同步，避免闪回旧文本
          updateActions();
        }
        break;
      }

      case 'config':
        els.renderToggle.checked = !!message.renderImage;
        break;

      case 'toast':
        showToast(message.text, message.kind);
        break;

      default:
        break;
    }
  });

  // 侧栏显示偏好随 webview 状态保存
  const saved = vscode.getState() || {};
  if (saved.sideHidden) els.app.classList.add('hide-side');

  switchTab('md');
  post('ready');
})();
