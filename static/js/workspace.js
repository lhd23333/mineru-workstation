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
    updateHint();
  }

  function isTexOutput() { return outputSelect.value === 'tex'; }

  function updateHint() {
    const tex = isTexOutput();
    submitHint.textContent = pending.length
      ? pending.length + (tex ? ' 个文件待 TeX 重排' : ' 个文件待解析')
      : (tex ? '先添加 PDF 文件' : '先添加文件');
    if (btnSubmitText) btnSubmitText.textContent = tex ? '开始重排' : '开始解析';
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

  /* 输出类型：TeX 重排时展开选项行（重排模式 / 目录栏数 / 书名 / 作者 / 封面图） */
  outputSelect.addEventListener('change', function () {
    texOptions.classList.toggle('hidden', !isTexOutput());
    updateHint();
  });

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
    const tex = isTexOutput();
    const base = { tier: tier, pages: pages };
    if (tex) {
      base.kind = 'tex';
      base.tex_mode = texModeSelect.value;
      base.toc_columns = parseInt(tocColumnsSelect.value, 10) || 1;
      base.title = texTitleInput.value.trim();
      base.author = texAuthorInput.value.trim();
      base.photo_scan = !!(photoScanCheck && photoScanCheck.checked);
      if (cover) base.cover_path = cover.path;
    }
    btnSubmit.disabled = true;
    let ok = 0;
    for (const item of pending.slice()) {
      if (tex && !/\.pdf$/i.test(item.name)) {
        WS.toast('跳过 ' + item.name + '：TeX 重排仅支持 PDF', 'err');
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
    if (ok) WS.toast('已提交 ' + ok + (tex ? ' 个 TeX 重排任务' : ' 个解析任务'), 'ok');
    if (window.WSTasks) window.WSTasks.refresh();
  });

  renderPending();
})();
