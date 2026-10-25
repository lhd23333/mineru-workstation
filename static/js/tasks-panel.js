/* 任务表格：2s 轮询 + 按行签名增量更新（借鉴 QuizForge）。
   设计要点：
   - 行内容签名不变则不重建 DOM（保留用户交互状态）
   - 顺序维护用 appendChild（已存在的节点会被移动到末尾，天然完成排序）
   - 事件用行内闭包绑定（行重建时旧监听随节点销毁，无泄漏）
   - 操作按钮为图标按钮（title 提示），密度对齐桌面工具惯例 */
(function () {
  'use strict';

  const POLL_MS = 2000;
  const GROUPS = ['active', 'done', 'stopped'];
  const rows = new Map();  // task_id -> <tr>

  function rowSignature(task, group) {
    const result = task.result || {};
    const params = task.params || {};
    return [
      group, task.kind || '', task.status, task.progress,
      task.stage || '', task.error || '',
      result.elapsed_s, result.image_count, result.pages,
      params.mode || '', params.tier || result.tier || '',
    ].join('|');
  }

  /* 档位列：解析任务显示档位；TeX 重排显示模式（整体 / 逐页）；EPUB 转换无档位；
     缩印显示 cols×rows 版式（旧任务无 per_sheet 时按 2×3 兜底） */
  function kindLabel(task) {
    const params = task.params || {};
    if (task.kind === 'tex') {
      return params.mode === 'perpage' ? 'TeX·逐页' : 'TeX·整体';
    }
    if (task.kind === 'epub') return 'EPUB 转换';
    if (task.kind === 'site') return '阅读站 HTML';
    if (task.kind === 'splitmd') return '分章 MD';
    if (task.kind === 'nup') {
      return (params.cols || 2) + '×' + (params.rows || 3) + ' 缩印';
    }
    return params.tier || (task.result || {}).tier || '—';
  }

  function shortError(text) {
    const first = (text || '').split('\n')[0];
    return first.length > 72 ? first.slice(0, 72) + '…' : first;
  }

  function td(cls, text, title) {
    const cell = document.createElement('td');
    if (cls) cell.className = cls;
    cell.textContent = text;
    if (title) cell.title = title;
    return cell;
  }

  async function removeTask(task) {
    if (!WS.confirmAction('删除任务记录「' + task.input_name + '」？\n产出的文件不会被删除。')) return;
    try {
      await WS.postJSON('/api/tasks/' + task.id + '/delete', {});
      refresh();
    } catch (err) { WS.toast(err.message, 'err'); }
  }

  async function revealTask(task) {
    try {
      await WS.postJSON('/api/tasks/' + task.id + '/reveal', {});
    } catch (err) { WS.toast(err.message, 'err'); }
  }

  function buildRow(task, group) {
    const tr = document.createElement('tr');
    tr.dataset.sig = rowSignature(task, group);

    tr.appendChild(td('cell-name', task.input_name, task.input_name));
    tr.appendChild(td('cell-mono', kindLabel(task)));

    const act = document.createElement('td');
    act.className = 'cell-act';

    if (group === 'active') {
      const prog = document.createElement('td');
      const bar = document.createElement('span');
      bar.className = 'pbar';
      const fill = document.createElement('span');
      fill.className = 'pbar-fill';
      fill.style.width = Math.max(2, Math.min(100, task.progress)) + '%';
      bar.appendChild(fill);
      prog.appendChild(bar);
      const pct = document.createElement('span');
      pct.className = 'pct';
      pct.textContent = task.progress + '%';
      prog.appendChild(pct);
      tr.appendChild(prog);

      tr.appendChild(td('cell-dim', task.stage || '排队中', task.stage || ''));

      const cancel = WS.iconButton('i-x', '终止任务');
      cancel.addEventListener('click', async function () {
        if (!WS.confirmAction('终止「' + task.input_name + '」？')) return;
        try {
          await WS.postJSON('/api/tasks/' + task.id + '/cancel', {});
          refresh();
        } catch (err) { WS.toast(err.message, 'err'); }
      });
      act.appendChild(cancel);
    } else if (group === 'done') {
      const r = task.result || {};
      /* tex / epub 均产出 book.tex + book.pdf，共用同一组按钮（zip 仅逐页重排）；
         缩印产出单个 PDF；site / splitmd 产出 zip（阅读站 / 分章 md） */
      const isBook = task.kind === 'tex' || task.kind === 'epub';
      const isSite = task.kind === 'site';
      const isSplit = task.kind === 'splitmd';
      const hasPdf = isBook || task.kind === 'nup';
      const perpage = task.kind === 'tex' &&
        (r.mode === 'perpage' || (task.params || {}).mode === 'perpage');
      tr.appendChild(td('cell-mono', r.elapsed_s != null ? r.elapsed_s + ' s' : '—'));
      tr.appendChild(td('cell-mono', hasPdf
        ? (r.pages != null ? r.pages + ' 页' : '—')
        : ((isSite || isSplit)
            ? (r.chapters != null ? r.chapters + ' 章' : '—')
            : ((r.image_count || 0) + ' 张'))));

      const preview = WS.iconButton('i-eye',
        hasPdf ? '预览 PDF（新窗口）' : isSite ? '预览阅读站（新窗口）' : '预览 Markdown');
      preview.addEventListener('click', function () {
        if (hasPdf && r.pdf) {
          window.open('/api/tasks/' + task.id + '/file/' + r.pdf, '_blank');
        } else if (isSite) {
          window.open('/api/tasks/' + task.id + '/file/site/index.html', '_blank');
        } else if (window.WSPreview) {
          window.WSPreview.open(task.id, task.input_name);
        }
      });
      const download = WS.iconButton('i-download',
        hasPdf ? '下载 PDF'
          : isSite ? '下载阅读站 zip'
            : isSplit ? '下载分章 Markdown zip' : '下载 Markdown');
      download.addEventListener('click', function () {
        window.location.href = '/api/tasks/' + task.id + '/download'
          + (hasPdf ? '?artifact=pdf'
            : (isSite || isSplit) ? '?artifact=zip' : '');
      });
      const folder = WS.iconButton('i-folder', '打开产物文件夹');
      folder.addEventListener('click', function () { revealTask(task); });
      const del = WS.iconButton('i-trash', '删除任务记录', 'danger');
      del.addEventListener('click', function () { removeTask(task); });
      if (!isSplit) act.append(preview);
      act.append(download);
      if (isBook) {
        const extra = WS.iconButton('i-file',
          perpage ? '下载逐页片段包（zip）' : '下载 TeX 源码');
        extra.addEventListener('click', function () {
          window.location.href = '/api/tasks/' + task.id + '/download?artifact='
            + (perpage ? 'zip' : 'tex');
        });
        act.appendChild(extra);
      }
      act.append(folder, del);
    } else {
      const reason = task.error ? shortError(task.error)
        : (task.status === 'cancelled'
            ? ((task.kind === 'epub' || task.kind === 'nup')
                ? '已取消'
                : '已终止（服务端可能仍在解析，重试可命中缓存）')
            : '已中断（重启前未完成，可重试）');
      tr.appendChild(td('cell-err', reason, task.error || reason));

      const retry = WS.iconButton('i-retry', '重试');
      retry.addEventListener('click', async function () {
        try {
          await WS.postJSON('/api/tasks/' + task.id + '/retry', {});
          refresh();
        } catch (err) { WS.toast(err.message, 'err'); }
      });
      const folder = WS.iconButton('i-folder', '打开产物文件夹');
      folder.addEventListener('click', function () { revealTask(task); });
      const del = WS.iconButton('i-trash', '删除任务记录', 'danger');
      del.addEventListener('click', function () { removeTask(task); });
      act.append(retry, folder, del);
    }
    tr.appendChild(act);
    return tr;
  }

  function apply(groups) {
    const seen = new Set();
    GROUPS.forEach(function (group) {
      const tasks = groups[group] || [];
      const body = document.getElementById('list-' + group);
      tasks.forEach(function (task) {
        seen.add(task.id);
        const sig = rowSignature(task, group);
        let row = rows.get(task.id);
        if (!row || row.dataset.sig !== sig) {
          const rebuilt = buildRow(task, group);
          if (row && row.parentElement) row.replaceWith(rebuilt);
          rows.set(task.id, rebuilt);
          row = rebuilt;
        }
        body.appendChild(row);  // 已存在节点被移动到末尾 -> 顺序与 tasks 一致
      });
      document.getElementById('block-' + group)
        .classList.toggle('is-empty', tasks.length === 0);
      document.getElementById('count-' + group).textContent = tasks.length;
    });
    rows.forEach(function (row, id) {
      if (!seen.has(id)) { row.remove(); rows.delete(id); }
    });
    /* 底部状态栏统计 */
    document.getElementById('sb-queue').textContent = (groups.active || []).length;
    document.getElementById('sb-done').textContent = (groups.done || []).length;
    document.getElementById('sb-stopped').textContent = (groups.stopped || []).length;
  }

  let polling = false;
  async function refresh() {
    if (polling) return;
    polling = true;
    try {
      const data = await WS.api('/api/tasks/status');
      apply({ active: data.active || [], done: data.done || [], stopped: data.stopped || [] });
    } catch (err) {
      /* 轮询失败静默，等下一次；不刷 toast */
    } finally {
      polling = false;
    }
  }

  window.WSTasks = { refresh: refresh };

  /* 首屏：Jinja 内联数据先画一屏，再交给轮询增量更新 */
  const boot = window.WORKSTATION_BOOTSTRAP_TASKS;
  if (Array.isArray(boot)) {
    apply({
      active: boot.filter(function (t) { return t.status === 'queued' || t.status === 'running'; }),
      done: boot.filter(function (t) { return t.status === 'done'; }),
      stopped: boot.filter(function (t) {
        return ['failed', 'cancelled', 'interrupted'].indexOf(t.status) >= 0;
      }),
    });
  }
  refresh();
  setInterval(refresh, POLL_MS);
})();
