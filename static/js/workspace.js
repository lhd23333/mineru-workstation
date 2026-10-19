/* 工作台：整窗拖拽 / 选择文件 -> 上传 -> 待提交表格 -> 按选项条参数提交任务。 */
(function () {
  'use strict';

  const fileInput = document.getElementById('file-input');
  const pendingBlock = document.getElementById('pending-block');
  const pendingBody = document.getElementById('pending-body');
  const pendingCount = document.getElementById('pending-count');
  const btnChoose = document.getElementById('btn-choose');
  const btnSubmit = document.getElementById('btn-submit');
  const btnClear = document.getElementById('btn-clear-pending');
  const submitHint = document.getElementById('submit-hint');
  const dropOverlay = document.getElementById('drop-overlay');
  const outputSelect = document.getElementById('output-select');
  const texOptions = document.getElementById('tex-options');
  const texModeSelect = document.getElementById('tex-mode-select');
  const tocColumnsSelect = document.getElementById('toc-columns-select');
  const photoScanCheck = document.getElementById('photo-scan-check');
  const texTitleInput = document.getElementById('tex-title-input');
  const texAuthorInput = document.getElementById('tex-author-input');
  const epubOptions = document.getElementById('epub-options');
  const epubTitleInput = document.getElementById('epub-title-input');
  const epubAuthorInput = document.getElementById('epub-author-input');
  const nupOptions = document.getElementById('nup-options');
  const nupPerSheetSelect = document.getElementById('nup-per-sheet-select');
  const nupLayoutHint = document.getElementById('nup-layout-hint');
  const coverInput = document.getElementById('cover-input');
  const btnCover = document.getElementById('btn-cover');
  const btnCoverClear = document.getElementById('btn-cover-clear');
  const coverHint = document.getElementById('cover-hint');
  const btnSubmitText = document.getElementById('btn-submit-text');
  if (!pendingBody) return;

  const pending = [];  // {path, name, size} —— 已上传、待在 inbox 里等待提交
  let cover = null;    // {path, name} —— 已上传到 inbox 的封面图（TeX 重排用）

  function formatSize(bytes) {
    if (bytes > 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + ' MB';
    if (bytes > 1024) return Math.round(bytes / 1024) + ' KB';
    return bytes + ' B';
  }

  function renderPending() {
    pendingBody.innerHTML = '';
    pending.forEach(function (item) {
      const tr = document.createElement('tr');

      const name = document.createElement('td');
      name.className = 'cell-name';
      name.textContent = item.name;
      name.title = item.name;
      tr.appendChild(name);

      const size = document.createElement('td');
      size.className = 'cell-mono';
      size.textContent = formatSize(item.size);
      tr.appendChild(size);

      const act = document.createElement('td');
      act.className = 'cell-act';
      const rm = WS.iconButton('i-x', '从待提交列表移除');
      rm.addEventListener('click', function () {
        pending.splice(pending.indexOf(item), 1);
        renderPending();
      });
      act.appendChild(rm);
      tr.appendChild(act);

      pendingBody.appendChild(tr);
    });
    pendingCount.textContent = pending.length;
    pendingBlock.classList.toggle('hidden', pending.length === 0);
    btnSubmit.disabled = pending.length === 0;
    syncOutputMode();
  }

  function isTexOutput() { return outputSelect.value === 'tex'; }
  function isEpubOutput() { return outputSelect.value === 'epub'; }
  /* 缩印两档同级：nup = 无框；nup-frame = 加黑框（产物 _nupN_黑框.pdf）；
     每面页数（2/4/6）在同级选项条里选 */
  function isNupOutput() { return outputSelect.value === 'nup' || outputSelect.value === 'nup-frame'; }
  function isNupFramed() { return outputSelect.value === 'nup-frame'; }

  const NUP_LAYOUTS = {
    2: '1 列 × 2 行（上下）',
    4: '2 列 × 2 行',
    6: '2 列 × 3 行'
  };

  function nupPerSheet() {
    return parseInt(nupPerSheetSelect.value, 10) || 6;
  }

  function updateNupHint() {
    if (!nupPerSheetSelect || !nupLayoutHint) return;
    const per = nupPerSheet();
    nupLayoutHint.textContent = 'A4 竖版 · ' + (NUP_LAYOUTS[per] || '') +
      ' · 行优先 · 等比居中不旋转 · 「加黑框」给每格描细黑线，便于看清边界与裁剪' +
      ' · 产物名：无框 _nup' + per + '.pdf / 黑框 _nup' + per + '_黑框.pdf';
  }

  function hasEpubPending() {
    return pending.some(function (item) { return /\.epub$/i.test(item.name); });
  }

  /* 输出模式自动识别：待提交列表含 .epub 时自动切到「EPUB → TeX/PDF」并
     锁定（其余输出模式禁用）；列表中没有 .epub 时解锁还原。顺序要紧：
     先切 value 再动 disabled——若当前选中项先被 disable，浏览器可能把
     选中项弹走。 */
  function syncOutputMode() {
    const epubPending = hasEpubPending();
    document.getElementById('output-epub-opt').hidden = !epubPending;
    if (epubPending) outputSelect.value = 'epub';
    else if (outputSelect.value === 'epub') outputSelect.value = 'parse';
    for (let i = 0; i < outputSelect.options.length; i += 1) {
      const opt = outputSelect.options[i];
      if (opt.value !== 'epub') opt.disabled = epubPending;
    }
    texOptions.classList.toggle('hidden', !isTexOutput());
    epubOptions.classList.toggle('hidden', !isEpubOutput());
    nupOptions.classList.toggle('hidden', !isNupOutput());
    updateNupHint();
    updateHint();
  }

  function updateHint() {
    const mode = outputSelect.value;
    const nup = isNupOutput();
    const suffix = mode === 'tex' ? ' 个文件待 TeX 重排'
      : (mode === 'epub' ? ' 个文件待 EPUB 转换'
        : (nup ? ' 个文件待缩印' : ' 个文件待解析'));
    const emptyHint = mode === 'tex' ? '先添加 PDF 文件'
      : (mode === 'epub' ? '先添加 EPUB 文件'
        : (nup ? '先添加 PDF 文件（横板课件）' : '先添加文件'));
    submitHint.textContent = pending.length ? pending.length + suffix : emptyHint;
    if (btnSubmitText) {
      btnSubmitText.textContent = mode === 'tex' ? '开始重排'
        : (mode === 'epub' ? '开始转换'
          : (nup ? '开始缩印' : '开始解析'));
    }
  }

  async function uploadFiles(files) {
    for (const file of files) {
      const fd = new FormData();
      fd.append('file', file);
      try {
        const data = await WS.api('/api/upload', { method: 'POST', body: fd });
        pending.push({ path: data.path, name: data.name, size: data.size });
        renderPending();
      } catch (err) {
        WS.toast('上传失败 ' + file.name + '：' + err.message, 'err');
      }
    }
  }

  /* 整窗拖拽：文件拖到窗口任意位置即可（桌面工具惯例）。
     dragenter/leave 成对计数，避免子元素间移动时提示层闪烁。 */
  function hasFiles(e) {
    return e.dataTransfer &&
      Array.prototype.indexOf.call(e.dataTransfer.types || [], 'Files') >= 0;
  }
  let dragDepth = 0;
  document.addEventListener('dragenter', function (e) {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepth += 1;
    dropOverlay.classList.remove('hidden');
  });
  document.addEventListener('dragover', function (e) {
    if (hasFiles(e)) e.preventDefault();
  });
  document.addEventListener('dragleave', function (e) {
    if (!hasFiles(e)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) dropOverlay.classList.add('hidden');
  });
  document.addEventListener('drop', function (e) {
    if (!hasFiles(e)) return;
    e.preventDefault();
    dragDepth = 0;
    dropOverlay.classList.add('hidden');
    const files = Array.from(e.dataTransfer.files || []);
    if (files.length) uploadFiles(files);
  });

  btnChoose.addEventListener('click', function () { fileInput.click(); });
  fileInput.addEventListener('change', function () {
    uploadFiles(Array.from(fileInput.files || []));
    fileInput.value = '';
  });

  btnClear.addEventListener('click', function () {
    pending.length = 0;
    renderPending();
  });

  /* 输出类型：TeX 重排展开重排选项行；EPUB 展开书名/作者行（手动切换同样
     走 syncOutputMode，保证选项行显隐与锁定状态一致） */
  outputSelect.addEventListener('change', function () {
    syncOutputMode();
  });
  nupPerSheetSelect.addEventListener('change', updateNupHint);

  /* 封面图：即时上传到 inbox，提交时把路径带给任务（后端校验归属与格式） */
  btnCover.addEventListener('click', function () { coverInput.click(); });
  coverInput.addEventListener('change', async function () {
    const file = (coverInput.files || [])[0];
    coverInput.value = '';
    if (!file) return;
    const dot = file.name.lastIndexOf('.');
    const ext = dot >= 0 ? file.name.slice(dot).toLowerCase() : '';
    if (['.png', '.jpg', '.jpeg', '.pdf'].indexOf(ext) < 0) {
      WS.toast('封面图仅支持 png / jpg / pdf：' + file.name, 'err');
      return;
    }
    const fd = new FormData();
    fd.append('file', file);
    try {
      const data = await WS.api('/api/upload', { method: 'POST', body: fd });
      cover = { path: data.path, name: data.name };
      coverHint.textContent = '已选封面：' + data.name;
      btnCover.textContent = '更换封面图…';
      btnCoverClear.classList.remove('hidden');
    } catch (err) {
      WS.toast('封面图上传失败：' + err.message, 'err');
    }
  });
  btnCoverClear.addEventListener('click', function () {
    cover = null;
    coverHint.textContent = '未选择封面（书名 / 作者将排为文字封面）';
    btnCover.textContent = '选择封面图…';
    btnCoverClear.classList.add('hidden');
  });

  /* 提交：逐个建任务；失败的留在待提交列表 */
  btnSubmit.addEventListener('click', async function () {
    const checked = document.querySelector('input[name="tier"]:checked');
    const tier = checked ? checked.value : 'standard';
    const pages = (document.getElementById('pages-input').value.trim() || 'all');
    /* 循环外捕获一次：循环内 renderPending() 会在最后一个 .epub 提交走后
       自动解锁并弹回模式，不能影响本次提交的类型判定 */
    const tex = isTexOutput();
    const epub = isEpubOutput();
    const nup = isNupOutput();
    const nupFramed = isNupFramed();
    const nupPer = nupPerSheet();
    const base = { tier: tier, pages: pages };
    if (tex) {
      base.kind = 'tex';
      base.tex_mode = texModeSelect.value;
      base.toc_columns = parseInt(tocColumnsSelect.value, 10) || 1;
      base.title = texTitleInput.value.trim();
      base.author = texAuthorInput.value.trim();
      base.photo_scan = !!(photoScanCheck && photoScanCheck.checked);
      if (cover) base.cover_path = cover.path;
    } else if (epub) {
      base.kind = 'epub';
      base.title = epubTitleInput.value.trim();
      base.author = epubAuthorInput.value.trim();
    } else if (nup) {
      base.kind = 'nup';
      base.frame = nupFramed;   // 「缩印 · 加黑框」模式（同级下拉项）
      base.per_sheet = nupPer;  // 每面页数 2 / 4 / 6（选项条下拉）
    }
    btnSubmit.disabled = true;
    let ok = 0;
    for (const item of pending.slice()) {
      if (tex && !/\.pdf$/i.test(item.name)) {
        WS.toast('跳过 ' + item.name + '：TeX 重排仅支持 PDF', 'err');
        continue;
      }
      if (epub && !/\.epub$/i.test(item.name)) {
        WS.toast('跳过 ' + item.name + '：EPUB 转换仅支持 .epub 文件', 'err');
        continue;
      }
      if (nup && !/\.pdf$/i.test(item.name)) {
        WS.toast('跳过 ' + item.name + '：缩印仅支持 PDF', 'err');
        continue;
      }
      try {
        await WS.postJSON('/api/tasks',
          Object.assign({ input_path: item.path }, base));
        ok += 1;
        pending.splice(pending.indexOf(item), 1);
        renderPending();
      } catch (err) {
        WS.toast('提交失败 ' + item.name + '：' + err.message, 'err');
      }
    }
    btnSubmit.disabled = pending.length === 0;
    if (ok) {
      const what = tex ? ' 个 TeX 重排任务'
        : (epub ? ' 个 EPUB 转换任务'
          : (nup ? ' 个缩印任务' : ' 个解析任务'));
      WS.toast('已提交 ' + ok + what, 'ok');
    }
    if (window.WSTasks) window.WSTasks.refresh();
  });

  renderPending();
})();
