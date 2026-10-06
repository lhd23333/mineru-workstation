/* 状态条：MinerU 服务状态轮询（5s）与一键启停。 */
(function () {
  'use strict';

  const POLL_MS = 5000;
  const dot = document.getElementById('mineru-dot');
  const text = document.getElementById('mineru-status-text');
  const btnStart = document.getElementById('btn-server-start');
  const btnStop = document.getElementById('btn-server-stop');
  if (!dot) return;

  let busy = false;

  function render(status) {
    dot.className = 'dot ' + (status.available ? 'dot-ok' : 'dot-err');
    if (status.available) {
      text.textContent = '运行中' + (status.version ? ' · v' + status.version : '');
      text.title = 'MinerU 本地服务';
    } else {
      text.textContent = '未运行';
      text.title = status.error || 'MinerU 本地服务未运行';
    }
  }

  async function refresh() {
    if (busy) return;
    try {
      render(await WS.api('/api/mineru/status'));
    } catch (err) {
      dot.className = 'dot dot-unknown';
      text.textContent = 'MinerU 服务：状态未知';
    }
  }

  async function act(action) {
    if (busy) return;
    if (action === 'stop' && !WS.confirmAction(
        '停止本地 MinerU 服务？\n正在解析的任务会失败（重试可续用已完成的缓存）。')) {
      return;
    }
    busy = true;
    btnStart.disabled = btnStop.disabled = true;
    text.textContent = action === 'start' ? '正在启动服务…' : '正在停止服务…';
    try {
      const data = await WS.postJSON('/api/mineru/server', { action: action });
      WS.toast(data.detail || (data.ok ? '操作成功' : '操作失败'),
               data.ok ? 'ok' : 'err');
      render(data);
    } catch (err) {
      WS.toast('操作失败：' + err.message, 'err');
    } finally {
      busy = false;
      btnStart.disabled = btnStop.disabled = false;
    }
  }

  btnStart.addEventListener('click', function () { act('start'); });
  btnStop.addEventListener('click', function () { act('stop'); });

  refresh();
  setInterval(refresh, POLL_MS);
})();
