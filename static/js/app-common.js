/* 公共工具：fetch 封装、toast、确认框。全局暴露 window.WS。
   约定：所有页面脚本以 IIFE 编写，跨文件引用走 window.WS / window.WSTasks 等显式挂载。 */
(function () {
  'use strict';

  /** fetch 封装：统一解析 {detail} 错误消息（FastAPI 风格）。 */
  async function api(path, options) {
    const resp = await fetch(path, options);
    let data = null;
    try { data = await resp.json(); } catch (err) { /* 非 JSON 响应 */ }
    if (!resp.ok) {
      const detail = data && (data.detail || data.message);
      throw new Error(detail || ('HTTP ' + resp.status));
    }
    return data;
  }

  function postJSON(path, body) {
    return api(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
  }

  /** 右上角浮出提示，2.5s 后淡出。kind: 'ok' | 'err' | 空 */
  function toast(message, kind) {
    const container = document.getElementById('toast-container');
    if (!container) return;
    const node = document.createElement('div');
    node.className = 'toast' + (kind ? ' toast-' + kind : '');
    node.textContent = message;
    container.appendChild(node);
    setTimeout(function () { node.classList.add('toast-out'); }, 2500);
    setTimeout(function () { node.remove(); }, 3000);
  }

  function confirmAction(text) {
    return window.confirm(text);
  }

  /** 生成图标按钮（引用 base.html 中的 SVG sprite；title 兼作 aria-label）。 */
  function iconButton(iconId, title, extraClass) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'icon-btn' + (extraClass ? ' ' + extraClass : '');
    b.title = title;
    b.setAttribute('aria-label', title);
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'icon');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#' + iconId);
    svg.appendChild(use);
    b.appendChild(svg);
    return b;
  }

  window.WS = { api: api, postJSON: postJSON, toast: toast,
                confirmAction: confirmAction, iconButton: iconButton };
})();
