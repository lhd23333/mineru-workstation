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
  if (!pendingBody) return;

  const pending = [];  // {path, name, size} —— 已上传、待在 inbox 里等待提交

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
    submitHint.textContent = pending.length
      ? pending.length + ' 个文件待解析' : '先添加文件';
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

  /* 提交：逐个建任务；失败的留在待提交列表 */
  btnSubmit.addEventListener('click', async function () {
    const checked = document.querySelector('input[name="tier"]:checked');
    const tier = checked ? checked.value : 'standard';
    const pages = (document.getElementById('pages-input').value.trim() || 'all');
    btnSubmit.disabled = true;
    let ok = 0;
    for (const item of pending.slice()) {
      try {
        await WS.postJSON('/api/tasks', {
          input_path: item.path, tier: tier, pages: pages,
        });
        ok += 1;
        pending.splice(pending.indexOf(item), 1);
        renderPending();
      } catch (err) {
        WS.toast('提交失败 ' + item.name + '：' + err.message, 'err');
      }
    }
    btnSubmit.disabled = pending.length === 0;
    if (ok) WS.toast('已提交 ' + ok + ' 个解析任务', 'ok');
    if (window.WSTasks) window.WSTasks.refresh();
  });

  renderPending();
})();
