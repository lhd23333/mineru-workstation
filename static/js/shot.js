/* 截图转代码页：粘贴上传 → 后台转换 → 历史与详情展示。
   设计要点：
   - 粘贴监听挂在 document 上，只拦剪贴板里的图片；纯文本粘贴保持浏览器默认行为
   - 行签名不变不重建 DOM（与任务表格同一套增量思路），轮询不闪
   - 详情响应带选中 id / 序号校验，旧响应不会覆盖后来的选择
   - 历史与详情只在有在途任务时高频轮询（1.5s），空闲降到 5s */
(function () {
  'use strict';

  const ACTIVE = ['queued', 'running'];
  const ACTIVE_POLL_MS = 1500;
  const IDLE_POLL_MS = 5000;

  const els = {
    pasteZone: document.getElementById('paste-zone'),
    history: document.getElementById('shot-history'),
    historyEmpty: document.getElementById('history-empty'),
    historyCount: document.getElementById('history-count'),
    detail: document.getElementById('shot-detail'),
    dot: document.getElementById('detail-dot'),
    time: document.getElementById('detail-time'),
    status: document.getElementById('detail-status'),
    actions: document.getElementById('detail-actions'),
    image: document.getElementById('detail-image'),
    imageCaption: document.getElementById('detail-image-caption'),
    tabs: document.getElementById('shot-tabs'),
    code: document.getElementById('shot-code'),
    codeHint: document.getElementById('code-hint'),
    dirty: document.getElementById('code-dirty'),
    saveBtn: document.getElementById('btn-code-save'),
    revertBtn: document.getElementById('btn-code-revert'),
    renderInput: document.getElementById('render-image-input'),
    imagePanel: document.getElementById('tex-image-panel'),
    imageView: document.getElementById('tex-image-view'),
    imageEl: document.getElementById('tex-result-image'),
    imageMeta: document.getElementById('tex-image-meta'),
    imageEmpty: document.getElementById('tex-image-empty'),
    imageGenerate: document.getElementById('btn-image-generate'),
    imageRegenerate: document.getElementById('btn-image-regenerate'),
    imageCopy: document.getElementById('btn-image-copy'),
    imageDownload: document.getElementById('btn-image-download'),
  };

  const state = {
    selectedId: null,
    shots: [],
    detail: null,      // { shot, md, tex, image }
    detailSig: '',
    lang: 'md',        // md | tex | image
    renderImage: false, // 解析完成后自动把 TeX 编译成长图
  };

  const RENDER_IMAGE_KEY = 'ws.shot.renderImage';

  let pendingUrl = null;   // 上传中的本地预览（object URL）
  let uploadSeq = 0;
  let detailSeq = 0;
  let listBusy = false;
  let listTimer = null;
  const rows = new Map();  // shot_id -> <button>
  const drafts = new Map();  // "shot_id:lang" -> 未保存的编辑内容（仅内存，切记录/切标签不丢）
  let saving = false;

  /* ---------- 小工具 ---------- */

  function fmtTime(iso, short) {
    const text = String(iso || '');
    const date = text.slice(0, 10);
    const time = text.slice(11, 19);
    if (!time) return date || '—';
    return short ? date.slice(5) + ' ' + time.slice(0, 5) : date + ' ' + time;
  }

  function firstLine(text) {
    return String(text || '').split('\n')[0];
  }

  function isActive(shot) {
    return !!shot && ACTIVE.indexOf(shot.status) >= 0;
  }

  function statusText(shot) {
    const imgPending = shot.status === 'done' && shot.image_pending;
    switch (shot.status) {
      case 'queued': return '排队中';
      case 'running': return (shot.progress || 0) + '% · ' + (shot.stage || '转换中');
      case 'done': return (imgPending ? '完成 · 图片编译中'
        : '完成' + (shot.elapsed_s != null ? ' · ' + shot.elapsed_s + ' s' : ''));
      case 'failed': return '失败';
      case 'cancelled': return '已终止';
      case 'interrupted': return '已中断';
      default: return shot.status || '—';
    }
  }

  function dotClass(status) {
    if (status === 'done') return 'dot-ok';
    if (status === 'failed') return 'dot-err';
    if (status === 'running' || status === 'queued') return 'dot-run';
    return 'dot-unknown';
  }

  /* ---------- 编译图片开关 ---------- */

  function loadRenderImage() {
    try { return localStorage.getItem(RENDER_IMAGE_KEY) === '1'; }
    catch (err) { return false; }
  }

  function saveRenderImage(on) {
    try { localStorage.setItem(RENDER_IMAGE_KEY, on ? '1' : '0'); }
    catch (err) { /* 隐私模式 / 禁用存储时忽略 */ }
  }

  function imageTab() {
    return els.tabs.querySelector('[data-lang="image"]');
  }

  /* ---------- 历史列表 ---------- */

  function historySignature(shot) {
    return [shot.status, shot.progress, shot.stage, shot.elapsed_s,
            shot.snippet, shot.error, shot.tex_ok,
            shot.image, shot.image_pending].join('|');
  }

  function detailSigOf(shot) {
    return [shot.status, shot.finished_at, shot.error, shot.elapsed_s,
            shot.tex_ok, shot.snippet, shot.image, shot.image_pending,
            shot.image_error, shot.image_pages].join('|');
  }

  function buildRow(shot) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'shot-item' + (shot.id === state.selectedId ? ' is-active' : '');
    btn.dataset.id = shot.id;
    btn.dataset.sig = historySignature(shot);
    btn.title = (shot.snippet || firstLine(shot.error) || shot.input_name || '');

    const img = document.createElement('img');
    img.className = 'shot-thumb';
    img.loading = 'lazy';
    img.alt = '';
    img.src = '/api/shots/' + shot.id + '/image';
    img.addEventListener('error', function () { img.classList.add('is-broken'); });

    const main = document.createElement('span');
    main.className = 'shot-item-main';
    const time = document.createElement('span');
    time.className = 'shot-item-time';
    time.textContent = fmtTime(shot.created_at, true);
    const status = document.createElement('span');
    status.className = 'shot-item-status st-' + shot.status;
    status.textContent = statusText(shot);
    const note = document.createElement('span');
    note.className = 'shot-item-snippet';
    note.textContent = shot.snippet || (shot.error ? firstLine(shot.error) : '');
    main.append(time, status, note);

    btn.append(img, main);
    btn.addEventListener('click', function () { select(shot.id); });
    return btn;
  }

  function applyList(shots) {
    state.shots = shots;
    const seen = new Set();
    shots.forEach(function (shot) {
      seen.add(shot.id);
      const sig = historySignature(shot);
      let row = rows.get(shot.id);
      if (!row || row.dataset.sig !== sig) {
        const rebuilt = buildRow(shot);
        if (row && row.parentElement) row.replaceWith(rebuilt);
        rows.set(shot.id, rebuilt);
        row = rebuilt;
      }
      row.classList.toggle('is-active', shot.id === state.selectedId);
      els.history.appendChild(row);  // 已存在节点被移动到末尾 -> 顺序与接口一致
    });
    rows.forEach(function (row, id) {
      if (!seen.has(id)) { row.remove(); rows.delete(id); }
    });

    els.history.classList.toggle('hidden', shots.length === 0);
    els.historyEmpty.classList.toggle('hidden', shots.length > 0);
    els.historyCount.textContent = shots.length;

    const groups = { queue: 0, done: 0, stopped: 0 };
    shots.forEach(function (shot) {
      if (isActive(shot)) groups.queue += 1;
      else if (shot.status === 'done') groups.done += 1;
      else groups.stopped += 1;
    });
    document.getElementById('sb-queue').textContent = groups.queue;
    document.getElementById('sb-done').textContent = groups.done;
    document.getElementById('sb-stopped').textContent = groups.stopped;
  }

  function scheduleList(delay) {
    clearTimeout(listTimer);
    listTimer = setTimeout(refreshList, delay);
  }

  async function refreshList() {
    if (listBusy) { scheduleList(800); return; }
    listBusy = true;
    try {
      const data = await WS.api('/api/shots?limit=100');
      applyList(data.shots || []);
      if (!pendingUrl && state.selectedId) {
        const shot = state.shots.find(function (s) { return s.id === state.selectedId; });
        if (!shot) {
          clearDetail();
        } else {
          updateDetailHead(shot);
          if (detailSigOf(shot) !== state.detailSig) loadDetail(shot.id);
        }
      }
    } catch (err) {
      /* 轮询失败静默，等下一次 */
    } finally {
      listBusy = false;
      // 有在途转换或后台编译图片时保持高频轮询，图片完成即自动出现
      const hasActive = state.shots.some(function (shot) {
        return isActive(shot) || shot.image_pending;
      });
      scheduleList(hasActive ? ACTIVE_POLL_MS : IDLE_POLL_MS);
    }
  }

  /* ---------- 详情 ---------- */

  function updateDetailHead(shot) {
    els.dot.className = 'dot ' + dotClass(shot.status);
    els.time.textContent = fmtTime(shot.created_at, false);
    els.status.textContent = statusText(shot);
    els.status.title = shot.error || shot.stage || '';
  }

  function applyTabState() {
    els.tabs.querySelectorAll('.shot-tab').forEach(function (tab) {
      const on = tab.dataset.lang === state.lang;
      tab.classList.toggle('is-active', on);
      tab.setAttribute('aria-selected', on ? 'true' : 'false');
    });
  }

  /* ---------- 代码编辑 ---------- */

  function originalText(lang) {
    if (!state.detail) return '';
    lang = lang || state.lang;
    return lang === 'tex' ? (state.detail.tex || '') : (state.detail.md || '');
  }

  function draftKey(id, lang) {
    return (id || state.selectedId) + ':' + (lang || state.lang);
  }

  function hasDrafts(id) {
    const prefix = id + ':';
    return Array.from(drafts.keys()).some(function (key) {
      return key.indexOf(prefix) === 0;
    });
  }

  function dropDrafts(id) {
    const prefix = id + ':';
    Array.from(drafts.keys()).forEach(function (key) {
      if (key.indexOf(prefix) === 0) drafts.delete(key);
    });
  }

  function updateDirtyUI() {
    const dirty = !!state.selectedId && !!state.detail && drafts.has(draftKey());
    els.dirty.classList.toggle('hidden', !dirty);
    els.saveBtn.classList.toggle('hidden', !dirty);
    els.revertBtn.classList.toggle('hidden', !dirty);
    els.saveBtn.disabled = saving;
    els.saveBtn.textContent = saving ? '保存中…' : '保存';
  }

  function updateCodeHint() {
    const detail = state.detail;
    if (!detail) { els.codeHint.textContent = ''; els.codeHint.title = ''; return; }
    if (state.lang === 'image') { els.codeHint.textContent = ''; els.codeHint.title = ''; return; }
    const shot = detail.shot;
    const text = els.code.value;
    if (state.lang === 'tex') {
      if (text) {
        els.codeHint.textContent = '片段需 amsmath / graphicx / longtable / booktabs / hyperref / ulem';
        els.codeHint.title = els.codeHint.textContent;
      } else {
        const msg = shot.tex_error || 'TeX 不可用';
        els.codeHint.textContent = msg;
        els.codeHint.title = msg;
      }
      return;
    }
    if (text) {
      els.codeHint.textContent = text.length + ' 字符';
      els.codeHint.title = '';
      return;
    }
    const msg = isActive(shot) ? (shot.stage || '转换中…')
      : (shot.error ? firstLine(shot.error) : '暂无内容');
    els.codeHint.textContent = msg;
    els.codeHint.title = shot.error || '';
  }

  function applyEditorText(text) {
    if (els.code.value !== text) els.code.value = text;  // 值没变就不动，保住光标与撤销栈
  }

  function renderCode() {
    const detail = state.detail;
    const isImage = state.lang === 'image';
    const editable = !!detail && detail.shot.status === 'done' && !isImage;
    const draft = state.selectedId && !isImage ? drafts.get(draftKey()) : undefined;
    applyEditorText(draft !== undefined ? draft : (isImage ? '' : originalText()));
    els.code.disabled = !editable;
    els.code.readOnly = !editable;
    els.code.classList.toggle('hidden', isImage);
    els.imagePanel.classList.toggle('hidden', !isImage);
    updateDirtyUI();
    updateCodeHint();
    if (isImage) updateImagePanel();
  }

  /* 没有可显示的记录（加载中 / 上传中）时清空并锁住编辑区 */
  function resetEditor(hint) {
    els.code.classList.remove('hidden');
    els.imagePanel.classList.add('hidden');
    applyEditorText('');
    els.code.disabled = true;
    els.code.readOnly = true;
    els.codeHint.textContent = hint || '';
    els.codeHint.title = '';
    els.dirty.classList.add('hidden');
    els.saveBtn.classList.add('hidden');
    els.revertBtn.classList.add('hidden');
  }

  /* ---------- TeX 长图：预览 / 生成 / 复制 / 下载 ---------- */

  let generating = false;

  function updateImagePanel() {
    const detail = state.detail;
    const shot = detail && detail.shot;
    const image = detail && detail.image;
    els.imageEl.classList.add('hidden');
    els.imageEmpty.classList.remove('hidden');
    els.imageMeta.textContent = '';
    els.imageCopy.classList.add('hidden');
    els.imageDownload.classList.add('hidden');
    els.imageGenerate.classList.add('hidden');
    els.imageRegenerate.classList.add('hidden');
    if (!shot) return;
    if (shot.status !== 'done') {
      els.imageEmpty.textContent = isActive(shot)
        ? (shot.stage || '转换中…') : '转换尚未完成';
      return;
    }
    if (!detail.tex) {
      els.imageEmpty.textContent = shot.tex_error || '本次没有 TeX 片段，无法生成图片';
      return;
    }
    if (image) {
      const url = image.url;
      if (els.imageEl.getAttribute('src') !== url) els.imageEl.src = url;
      els.imageEl.classList.remove('hidden');
      els.imageEmpty.classList.add('hidden');
      const parts = [];
      if (image.pages) parts.push(image.pages + ' 页');
      if (image.width && image.height) {
        parts.push(image.width + ' × ' + image.height + ' px');
      }
      els.imageMeta.textContent = parts.join(' · ');
      els.imageCopy.classList.remove('hidden');
      els.imageDownload.classList.remove('hidden');
      els.imageRegenerate.classList.remove('hidden');
      return;
    }
    if (shot.image_pending) {
      // MD/TeX 先展示，图片在后台编译；完成后轮询会自动切换为预览
      els.imageEmpty.textContent = '正在后台编译图片…（MD / TeX 已可查看）';
      return;
    }
    els.imageEmpty.textContent = shot.image_error || '尚未生成图片';
    els.imageGenerate.classList.remove('hidden');
  }

  async function generateImage() {
    if (generating) return;
    const id = state.selectedId;
    if (!id || !state.detail) return;
    generating = true;
    els.imageGenerate.disabled = true;
    els.imageRegenerate.disabled = true;
    const label = els.imageGenerate.textContent;
    els.imageGenerate.textContent = '生成中…';
    els.imageEmpty.textContent = '正在编译 TeX…';
    els.imageEmpty.classList.remove('hidden');
    try {
      const data = await WS.postJSON('/api/shots/' + id + '/tex-image', {});
      if (state.selectedId === id && state.detail) {
        state.detail.shot = data.shot;
        state.detail.image = data.image || null;
        state.detailSig = detailSigOf(data.shot);   // 防止轮询拿旧详情覆盖
        updateDetailHead(data.shot);
        renderCode();
      }
      WS.toast('TeX 图片已生成', 'ok');
    } catch (err) {
      WS.toast(err.message, 'err');
      if (state.selectedId === id) updateImagePanel();
    } finally {
      generating = false;
      els.imageGenerate.disabled = false;
      els.imageRegenerate.disabled = false;
      els.imageGenerate.textContent = label;
    }
  }

  async function copyImage() {
    const image = state.detail && state.detail.image;
    if (!image) { WS.toast('图片尚未生成', 'err'); return; }
    // 首选本机服务写系统剪贴板：与右键粘贴共用 Windows 剪贴板链路；
    // 浏览器 Clipboard API 在部分 WebView2 环境会"成功"返回但实际未写入。
    try {
      await WS.postJSON('/api/shots/' + state.selectedId + '/tex-image/copy', {});
      WS.toast('图片已复制到剪贴板', 'ok');
      return;
    } catch (err) {
      /* 非本机 / 非 Windows / 接口不可用：回退浏览器 Clipboard API */
    }
    try {
      const resp = await fetch(image.url, { cache: 'no-store' });
      if (!resp.ok) throw new Error('读取图片失败（HTTP ' + resp.status + '）');
      const blob = await resp.blob();
      if (!(navigator.clipboard && window.ClipboardItem)) {
        throw new Error('当前环境不支持复制图片');
      }
      await navigator.clipboard.write([
        new ClipboardItem({ 'image/png': blob }),
      ]);
      WS.toast('图片已复制到剪贴板', 'ok');
    } catch (err) {
      WS.toast('复制图片失败：' + err.message, 'err');
    }
  }

  function downloadImage() {
    const image = state.detail && state.detail.image;
    if (!image) return;
    const shot = state.detail.shot;
    const stem = String(shot.created_at || '').slice(0, 19)
      .replace(/[-:T ]/g, '').slice(0, 12);
    const link = document.createElement('a');
    link.href = image.url;
    link.download = 'tex-image' + (stem ? '-' + stem : '') + '.png';
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  /* 编辑后同步内存草稿：与识别原文一致即视为"没有修改" */
  function syncDraft() {
    if (!state.selectedId) return;
    const key = draftKey();
    const text = els.code.value;
    if (text === originalText()) drafts.delete(key);
    else drafts.set(key, text);
    updateDirtyUI();
    updateCodeHint();
  }

  /* 替换选区文本：优先 execCommand，保住原生撤销栈；失败退回 setRangeText */
  function editRange(from, to, text, selStart, selEnd) {
    const area = els.code;
    area.focus();
    area.setSelectionRange(from, to);
    let ok = false;
    try { ok = document.execCommand('insertText', false, text); }
    catch (err) { ok = false; }
    if (!ok) area.setRangeText(text, from, to, 'end');  // 不触发 input，下面补同步
    if (selStart != null) area.setSelectionRange(selStart, selEnd == null ? selStart : selEnd);
    syncDraft();
  }

  /* Tab 缩进两空格；多行选中时逐行缩进 */
  function insertIndent() {
    const area = els.code;
    const value = area.value;
    const start = area.selectionStart;
    const end = area.selectionEnd;
    if (start === end) {
      editRange(start, end, '  ', start + 2);
      return;
    }
    const blockStart = value.lastIndexOf('\n', start - 1) + 1;
    const blockEnd = (end > blockStart && value[end - 1] === '\n') ? end - 1 : end;
    const block = value.slice(blockStart, blockEnd);
    const indented = block.split('\n').map(function (line) {
      return line.length ? '  ' + line : line;
    }).join('\n');
    if (indented !== block) {
      editRange(blockStart, blockEnd, indented,
                blockStart, blockStart + indented.length);
    }
  }

  async function saveCode() {
    if (saving) return;
    const id = state.selectedId;
    const lang = state.lang;
    if (!id || !state.detail || state.detail.shot.status !== 'done') return;
    const key = draftKey(id, lang);
    if (!drafts.has(key)) return;
    const content = els.code.value;
    if (!content.trim()) { WS.toast('内容为空，未保存', 'err'); return; }
    saving = true;
    updateDirtyUI();
    try {
      const data = await WS.postJSON('/api/shots/' + id + '/save',
                                     { lang: lang, content: content });
      if (drafts.get(key) === content) drafts.delete(key);  // 期间又改过则保留新草稿
      if (state.selectedId === id && state.detail) {
        state.detail[lang] = content;
        state.detail.shot = data.shot;
        state.detailSig = detailSigOf(data.shot);   // 防止轮询拿旧详情覆盖
        renderCode();
      }
      refreshList();               // snippet / 字符数变了，历史列表跟着更新
      WS.toast('已保存 ' + (lang === 'tex' ? 'TeX' : 'Markdown'), 'ok');
    } catch (err) {
      WS.toast('保存失败：' + err.message, 'err');
    } finally {
      saving = false;
      updateDirtyUI();
    }
  }

  function revertCode() {
    const key = draftKey();
    if (!drafts.has(key)) return;
    if (!WS.confirmAction('放弃当前语言的未保存修改？')) return;
    drafts.delete(key);
    renderCode();
  }

  function setLang(lang) {
    if (lang === 'tex' && !(state.detail && state.detail.tex)) return;
    if (lang === 'image' && !(state.detail && state.detail.tex)) return;
    state.lang = lang;
    applyTabState();
    renderCode();
  }

  function renderActions(shot) {
    els.actions.textContent = '';
    if (!shot) return;
    if (shot.status === 'done' && state.detail && (state.detail.md || state.detail.tex)) {
      const copy = WS.iconButton('i-copy', '复制当前内容');
      copy.addEventListener('click', function () {
        if (state.lang === 'image') copyImage();
        else copyCode();
      });
      els.actions.appendChild(copy);
    }
    if (isActive(shot)) {
      const cancel = WS.iconButton('i-x', '终止转换');
      cancel.addEventListener('click', function () { cancelShot(shot); });
      els.actions.appendChild(cancel);
    } else {
      const retry = WS.iconButton('i-retry', '重新转换');
      retry.addEventListener('click', function () { retryShot(shot); });
      els.actions.appendChild(retry);
    }
    const folder = WS.iconButton('i-folder', '打开任务文件夹');
    folder.addEventListener('click', function () { revealShot(shot); });
    els.actions.appendChild(folder);
    if (!isActive(shot)) {
      const del = WS.iconButton('i-trash', '删除记录与文件', 'danger');
      del.addEventListener('click', function () { deleteShot(shot); });
      els.actions.appendChild(del);
    }
  }

  function renderDetail(data) {
    const shot = data.shot;
    state.detail = data;
    state.detailSig = detailSigOf(shot);
    els.detail.classList.remove('is-empty');
    updateDetailHead(shot);
    els.image.src = '/api/shots/' + shot.id + '/image';
    els.image.alt = '截图 ' + fmtTime(shot.created_at, false);
    els.imageCaption.textContent = shot.input_name || '';
    const texTab = els.tabs.querySelector('[data-lang="tex"]');
    texTab.disabled = !data.tex;
    texTab.title = data.tex ? '' : (shot.tex_error || '本次未生成 TeX');
    const imgTab = imageTab();
    imgTab.disabled = !data.tex;
    imgTab.title = data.tex
      ? '把整段 TeX 编译成长图，可预览 / 复制 / 下载'
      : (shot.tex_error || '本次未生成 TeX');
    if ((state.lang === 'tex' || state.lang === 'image') && !data.tex) {
      state.lang = 'md';
    }
    applyTabState();
    renderCode();
    renderActions(shot);
  }

  async function loadDetail(id) {
    const seq = ++detailSeq;
    try {
      const data = await WS.api('/api/shots/' + id);
      if (seq !== detailSeq || state.selectedId !== id) return;  // 旧响应丢弃
      renderDetail(data);
    } catch (err) {
      if (seq !== detailSeq) return;
      WS.toast('加载详情失败：' + err.message, 'err');
    }
  }

  async function select(id) {
    if (pendingUrl) { uploadSeq += 1; dropPending(true); }
    state.selectedId = id;
    rows.forEach(function (row, rid) {
      row.classList.toggle('is-active', rid === id);
    });
    els.detail.classList.remove('is-empty');
    els.dot.className = 'dot dot-unknown';
    els.time.textContent = '—';
    els.status.textContent = '加载中…';
    els.actions.textContent = '';
    els.image.removeAttribute('src');
    els.imageCaption.textContent = '';
    resetEditor('');
    await loadDetail(id);
  }

  function clearDetail() {
    state.selectedId = null;
    state.detail = null;
    state.detailSig = '';
    state.lang = 'md';
    viewerClose();
    els.detail.classList.add('is-empty');
    els.dot.className = 'dot dot-unknown';
    els.time.textContent = '—';
    els.status.textContent = '';
    els.actions.textContent = '';
    els.image.removeAttribute('src');
    els.imageCaption.textContent = '';
    resetEditor('');
    els.tabs.querySelector('[data-lang="tex"]').disabled = true;
    const imgTab = imageTab();
    imgTab.disabled = true;
    imgTab.title = '';
    applyTabState();
    rows.forEach(function (row) { row.classList.remove('is-active'); });
  }

  /* ---------- 动作 ---------- */

  async function copyCode() {
    const text = els.code.value;   // 优先复制编辑器里的当前内容（含未保存修改）
    if (!text) { WS.toast('当前没有可复制的代码', 'err'); return; }
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        fallbackCopy(text);
      }
      WS.toast('已复制' + (state.lang === 'tex' ? ' TeX' : ' Markdown'), 'ok');
    } catch (err) {
      try { fallbackCopy(text); WS.toast('已复制', 'ok'); }
      catch (err2) { WS.toast('复制失败：' + err.message, 'err'); }
    }
  }

  function fallbackCopy(text) {
    const area = document.createElement('textarea');
    area.value = text;
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand('copy');
    area.remove();
    if (!ok) throw new Error('浏览器拒绝复制');
  }

  async function cancelShot(shot) {
    if (!WS.confirmAction('终止本次截图转换？')) return;
    try {
      await WS.postJSON('/api/tasks/' + shot.id + '/cancel', {});
      await loadDetail(shot.id);
      refreshList();
    } catch (err) { WS.toast(err.message, 'err'); }
  }

  async function retryShot(shot) {
    if (hasDrafts(shot.id)
        && !WS.confirmAction('重新转换会覆盖当前识别结果，未保存的修改将丢失。继续？')) {
      return;
    }
    try {
      dropDrafts(shot.id);
      await WS.postJSON('/api/tasks/' + shot.id + '/retry', {});
      await loadDetail(shot.id);
      refreshList();
    } catch (err) { WS.toast(err.message, 'err'); }
  }

  async function revealShot(shot) {
    try {
      await WS.postJSON('/api/tasks/' + shot.id + '/reveal', {});
    } catch (err) { WS.toast(err.message, 'err'); }
  }

  async function deleteShot(shot) {
    if (!WS.confirmAction('删除这条截图记录及其文件？')) return;
    try {
      await WS.postJSON('/api/shots/' + shot.id + '/delete', {});
      dropDrafts(shot.id);
      clearDetail();
      refreshList();
    } catch (err) { WS.toast(err.message, 'err'); }
  }

  /* ---------- 图片放大查看 ---------- */

  const viewer = {
    root: document.getElementById('image-viewer'),
    img: document.getElementById('viewer-image'),
    zoom: document.getElementById('viewer-zoom'),
    scale: 1,
    tx: 0,
    ty: 0,
    drag: null,
  };

  function viewerApply() {
    viewer.img.style.transform =
      'translate(-50%, -50%) translate(' + viewer.tx + 'px,' + viewer.ty + 'px)'
      + ' scale(' + viewer.scale + ')';
    viewer.zoom.textContent = Math.round(viewer.scale * 100) + '%';
  }

  function viewerOpen(src) {
    if (!src) return;
    viewer.img.src = src;
    viewer.scale = 1;
    viewer.tx = 0;
    viewer.ty = 0;
    viewerApply();
    viewer.root.classList.remove('hidden');
  }

  function viewerClose() {
    viewer.root.classList.add('hidden');
    viewer.img.removeAttribute('src');
    viewer.drag = null;
  }

  function viewerZoom(factor, clientX, clientY) {
    const rect = viewer.root.getBoundingClientRect();
    const mx = clientX - (rect.left + rect.width / 2);
    const my = clientY - (rect.top + rect.height / 2);
    const next = Math.min(8, Math.max(0.2, viewer.scale * factor));
    if (next === viewer.scale) return;
    const ratio = next / viewer.scale;
    viewer.tx = mx - (mx - viewer.tx) * ratio;
    viewer.ty = my - (my - viewer.ty) * ratio;
    viewer.scale = next;
    viewerApply();
  }

  function viewerReset() {
    viewer.scale = 1;
    viewer.tx = 0;
    viewer.ty = 0;
    viewerApply();
  }

  function bindViewer() {
    els.image.addEventListener('click', function () {
      viewerOpen(els.image.getAttribute('src'));
    });

    viewer.root.addEventListener('wheel', function (event) {
      event.preventDefault();
      viewerZoom(event.deltaY < 0 ? 1.15 : 1 / 1.15,
                 event.clientX, event.clientY);
    }, { passive: false });

    viewer.img.addEventListener('pointerdown', function (event) {
      event.preventDefault();
      viewer.drag = { x: event.clientX, y: event.clientY,
                      tx: viewer.tx, ty: viewer.ty };
      viewer.img.setPointerCapture(event.pointerId);
      viewer.img.classList.add('is-dragging');
    });
    viewer.img.addEventListener('pointermove', function (event) {
      if (!viewer.drag) return;
      viewer.tx = viewer.drag.tx + (event.clientX - viewer.drag.x);
      viewer.ty = viewer.drag.ty + (event.clientY - viewer.drag.y);
      viewerApply();
    });
    function endDrag(event) {
      if (!viewer.drag) return;
      viewer.drag = null;
      viewer.img.classList.remove('is-dragging');
      if (viewer.img.hasPointerCapture(event.pointerId)) {
        viewer.img.releasePointerCapture(event.pointerId);
      }
    }
    viewer.img.addEventListener('pointerup', endDrag);
    viewer.img.addEventListener('pointercancel', endDrag);
    viewer.img.addEventListener('dblclick', viewerReset);

    viewer.root.addEventListener('click', function (event) {
      if (event.target === viewer.root) viewerClose();
    });

    document.getElementById('viewer-in').addEventListener('click', function () {
      const rect = viewer.root.getBoundingClientRect();
      viewerZoom(1.25, rect.left + rect.width / 2, rect.top + rect.height / 2);
    });
    document.getElementById('viewer-out').addEventListener('click', function () {
      const rect = viewer.root.getBoundingClientRect();
      viewerZoom(1 / 1.25, rect.left + rect.width / 2, rect.top + rect.height / 2);
    });
    document.getElementById('viewer-reset').addEventListener('click', viewerReset);
    document.getElementById('viewer-close').addEventListener('click', viewerClose);

    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && !viewer.root.classList.contains('hidden')) {
        event.preventDefault();
        viewerClose();
      }
    });
  }

  /* ---------- 粘贴上传 ---------- */

  function dropPending(revoke) {
    if (revoke && pendingUrl) URL.revokeObjectURL(pendingUrl);
    pendingUrl = null;
  }

  function showPending(url) {
    dropPending(true);
    viewerClose();
    pendingUrl = url;
    state.selectedId = null;
    state.detail = null;       // 旧记录的代码不能盖住"上传中"提示
    state.detailSig = '';
    state.lang = 'md';
    rows.forEach(function (row) { row.classList.remove('is-active'); });
    els.detail.classList.remove('is-empty');
    els.dot.className = 'dot dot-run';
    els.time.textContent = '刚刚粘贴';
    els.status.textContent = '上传中…';
    els.actions.textContent = '';
    els.image.src = url;
    els.image.alt = '待转换截图';
    els.imageCaption.textContent = '待上传截图';
    resetEditor('上传完成后自动开始转换');
    els.tabs.querySelector('[data-lang="tex"]').disabled = true;
    const imgTab = imageTab();
    imgTab.disabled = true;
    imgTab.title = '';
    applyTabState();
  }

  function extFromType(type) {
    if (type === 'image/jpeg') return '.jpg';
    if (type === 'image/webp') return '.webp';
    return '.png';
  }

  async function uploadFile(file) {
    const seq = ++uploadSeq;
    const url = URL.createObjectURL(file);
    showPending(url);
    const form = new FormData();
    form.append('file', file, '截图' + extFromType(file.type));
    form.append('render_image', state.renderImage ? '1' : '0');
    try {
      const resp = await fetch('/api/shots', { method: 'POST', body: form });
      let data = null;
      try { data = await resp.json(); } catch (err) { /* 非 JSON */ }
      if (!resp.ok) {
        throw new Error((data && data.detail) || ('HTTP ' + resp.status));
      }
      if (seq !== uploadSeq) return;  // 已被更晚的粘贴或手动选择取代
      dropPending(false);
      await select(data.shot.id);
      refreshList();                  // 立刻把新记录画进历史（空闲轮询间隔较长）
      URL.revokeObjectURL(url);
    } catch (err) {
      if (seq !== uploadSeq) return;
      dropPending(true);
      clearDetail();
      WS.toast('截图上传失败：' + err.message, 'err');
    }
  }

  function imageFromClipboard(event) {
    const data = event.clipboardData;
    if (!data) return null;
    const items = data.items ? Array.from(data.items) : [];
    for (const item of items) {
      if (item.kind === 'file' && item.type && item.type.indexOf('image/') === 0) {
        const file = item.getAsFile();
        if (file) return file;
      }
    }
    const files = data.files ? Array.from(data.files) : [];
    for (const file of files) {
      if (file.type && file.type.indexOf('image/') === 0) return file;
    }
    return null;
  }

  /* ---------- 右键粘贴 ----------
     右键事件不携带剪贴板数据，浏览器也不允许事件里同步读取剪贴板；
     改由本机服务读取系统剪贴板（服务只绑 127.0.0.1，等价于用户自己 Ctrl+V）。 */
  let clipboardBusy = false;

  async function pasteClipboardImage() {
    if (clipboardBusy) return;           // 连续右键只处理一次
    clipboardBusy = true;
    try {
      const data = await WS.api('/api/shots/clipboard', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ render_image: state.renderImage }),
      });
      await select(data.shot.id);
      refreshList();                     // 立即把新记录画进历史
    } catch (err) {
      WS.toast('粘贴失败：' + err.message, 'err');
    } finally {
      clipboardBusy = false;
    }
  }

  /* ---------- 事件绑定 ---------- */

  document.addEventListener('paste', function (event) {
    const file = imageFromClipboard(event);
    if (!file) return;          // 纯文本等：保持浏览器默认粘贴
    event.preventDefault();
    uploadFile(file);
  });

  /* 页面任意处右键 = 粘贴剪贴板截图；放大看图时保留原生菜单（另存图片等） */
  document.addEventListener('contextmenu', function (event) {
    if (!viewer.root.classList.contains('hidden')) return;
    event.preventDefault();
    pasteClipboardImage();
  });

  els.pasteZone.addEventListener('click', function () { els.pasteZone.focus(); });

  els.tabs.addEventListener('click', function (event) {
    const tab = event.target.closest('.shot-tab');
    if (tab) setLang(tab.dataset.lang);
  });

  els.code.addEventListener('input', syncDraft);
  els.code.addEventListener('keydown', function (event) {
    if (event.key === 'Tab' && !event.ctrlKey && !event.altKey && !event.metaKey) {
      event.preventDefault();
      insertIndent();
      return;
    }
    if ((event.ctrlKey || event.metaKey) && !event.altKey
        && event.key.toLowerCase() === 's') {
      event.preventDefault();
      saveCode();
    }
  });
  els.saveBtn.addEventListener('click', saveCode);
  els.revertBtn.addEventListener('click', revertCode);

  els.renderInput.addEventListener('change', function () {
    state.renderImage = !!els.renderInput.checked;
    saveRenderImage(state.renderImage);
    WS.toast(state.renderImage
      ? '已开启：解析完成后自动编译 TeX 图片'
      : '已关闭：解析完成后不再自动编译图片', 'ok');
  });

  els.imageGenerate.addEventListener('click', generateImage);
  els.imageRegenerate.addEventListener('click', generateImage);
  els.imageCopy.addEventListener('click', copyImage);
  els.imageDownload.addEventListener('click', downloadImage);
  els.imageEl.addEventListener('click', function () {
    viewerOpen(els.imageEl.getAttribute('src'));
  });

  /* 页面隐藏时停掉高频轮询，回来立即刷新 */
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) refreshList();
  });

  /* 供浏览器端自测与调试使用 */
  window.WSShot = {
    state: state,
    drafts: drafts,
    select: select,
    refreshList: refreshList,
    uploadFile: uploadFile,
    setLang: setLang,
    saveCode: saveCode,
    revertCode: revertCode,
    viewerOpen: viewerOpen,
    viewerClose: viewerClose,
    generateImage: generateImage,
    copyImage: copyImage,
    downloadImage: downloadImage,
  };

  state.renderImage = loadRenderImage();
  els.renderInput.checked = state.renderImage;
  bindViewer();
  clearDetail();
  refreshList();
})();
