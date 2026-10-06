/* 工作台：拖拽 / 选择文件 -> 上传 -> 待提交列表 -> 按当前参数提交任务。 */
(function () {
  'use strict';

  const dropzone = document.getElementById('dropzone');
  const fileInput = document.getElementById('file-input');
  const pendingBox = document.getElementById('pending-box');
  const pendingList = document.getElementById('pending-list');
  const pendingCount = document.getElementById('pending-count');
  const btnChoose = document.getElementById('btn-choose');
  const btnClear = document.getElementById('btn-clear-pending');
  const btnSubmit = document.getElementById('btn-submit');
  const submitHint = document.getElementById('submit-hint');
  if (!dropzone) return;

  const pending = [];  // {path, name, size} —— 已上传、待在 inbox 里等待提交

  function formatSize(bytes) {
    if (bytes > 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + ' MB';
    if (bytes > 1024) return Math.round(bytes / 1024) + ' KB';
    return bytes + ' B';
  }

  function renderPending() {
    pendingList.innerHTML = '';
    pending.forEach(function (item) {
      const li = document.createElement('li');
      li.className = 'pending-item';
      const name = document.createElement('span');
      name.textContent = item.name;
      li.appendChild(name);
      const size = document.createElement('span');
      size.className = 'pending-size';
      size.textContent = formatSize(item.size);
      li.appendChild(size);
      pendingList.appendChild(li);
    });
    pendingCount.textContent = pending.length;
    pendingBox.classList.toggle('hidden', pending.length === 0);
    btnSubmit.disabled = pending.length === 0;
    submitHint.textContent = pending.length ? '' : '先拖入文件';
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

  /* 拖拽 */
  ['dragenter', 'dragover'].forEach(function (ev) {
    dropzone.addEventListener(ev, function (e) {
      e.preventDefault();
      dropzone.classList.add('drag-over');
    });
  });
  ['dragleave', 'drop'].forEach(function (ev) {
    dropzone.addEventListener(ev, function (e) {
      e.preventDefault();
      dropzone.classList.remove('drag-over');
    });
  });
  dropzone.addEventListener('drop', function (e) {
    const files = Array.from((e.dataTransfer && e.dataTransfer.files) || []);
    if (files.length) uploadFiles(files);
  });
  dropzone.addEventListener('click', function () { fileInput.click(); });
  btnChoose.addEventListener('click', function (e) {
    e.stopPropagation();  // 避免冒泡到 dropzone 触发两次
    fileInput.click();
  });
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
