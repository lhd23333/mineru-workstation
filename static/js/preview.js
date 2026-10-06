/* 结果预览：渲染 markdown（marked + KaTeX 可选，缺失时降级为纯文本）。
   图片相对引用 images/ 重写为任务文件 API 路径。 */
(function () {
  'use strict';

  const overlay = document.getElementById('preview-overlay');
  const body = document.getElementById('preview-body');
  const title = document.getElementById('preview-title');
  const btnClose = document.getElementById('preview-close');
  const btnDownload = document.getElementById('preview-download');
  if (!overlay) return;

  let currentTaskId = null;

  function mdToHtml(md, taskId) {
    const withAbs = md.replace(/\]\(images\//g,
      '](/api/tasks/' + taskId + '/file/images/');
    if (window.marked) {
      try {
        return window.marked.parse(withAbs, { gfm: true });
      } catch (err) { /* 降级为纯文本 */ }
    }
    const pre = document.createElement('pre');
    pre.className = 'md-raw';
    pre.textContent = md;
    return pre.outerHTML;
  }

  function renderMath() {
    if (!window.renderMathInElement) return;
    try {
      window.renderMathInElement(body, {
        delimiters: [
          { left: '$$', right: '$$', display: true },
          { left: '$', right: '$', display: false },
          { left: '\\[', right: '\\]', display: true },
          { left: '\\(', right: '\\)', display: false },
        ],
        throwOnError: false,
      });
    } catch (err) { /* 公式渲染失败不影响正文 */ }
  }

  async function open(taskId, name) {
    currentTaskId = taskId;
    title.textContent = '预览：' + (name || taskId);
    body.innerHTML = '<p class="preview-loading">加载中…</p>';
    overlay.classList.remove('hidden');
    try {
      const data = await WS.api('/api/tasks/' + taskId + '/preview');
      body.innerHTML = mdToHtml(data.md || '', taskId);
      renderMath();
    } catch (err) {
      body.innerHTML = '';
      const p = document.createElement('p');
      p.className = 'preview-loading';
      p.textContent = '预览失败：' + err.message;
      body.appendChild(p);
    }
  }

  function close() {
    overlay.classList.add('hidden');
    body.innerHTML = '';
    currentTaskId = null;
  }

  btnClose.addEventListener('click', close);
  overlay.addEventListener('click', function (e) {
    if (e.target === overlay) close();
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && !overlay.classList.contains('hidden')) close();
  });
  btnDownload.addEventListener('click', function () {
    if (currentTaskId) {
      window.location.href = '/api/tasks/' + currentTaskId + '/download';
    }
  });

  window.WSPreview = { open: open };
})();
