/* 任务面板：2s 轮询 + 按行签名增量更新。
   设计要点（借鉴 QuizForge）：
   - 行内容签名不变则不重建 DOM（保留用户交互状态）
   - 顺序维护用 appendChild（已存在的节点会被移动到末尾，天然完成排序）
   - 事件用行内闭包绑定（行重建时旧监听随节点销毁，无泄漏） */
(function () {
  'use strict';

  const POLL_MS = 2000;
  const GROUPS = ['active', 'done', 'stopped'];
  const rows = new Map();  // task_id -> HTMLElement

  function rowSignature(task, group) {
    const result = task.result || {};
    return [
      group, task.status, task.progress, task.stage || '', task.error || '',
      result.elapsed_s, result.image_count,
    ].join('|');
  }

  function shortError(text) {
    const first = (text || '').split('\n')[0];
    return first.length > 64 ? first.slice(0, 64) + '…' : first;
  }

  function addButton(actions, label, cls, handler) {
    const b = document.createElement('button');
    b.className = 'btn btn-ghost btn-xs ' + (cls || '');
    b.textContent = label;
    b.addEventListener('click', handler);
    actions.appendChild(b);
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
    const li = document.createElement('li');
    li.className = 'task-item';
    li.dataset.sig = rowSignature(task, group);

    const name = document.createElement('div');
    name.className = 'task-name';
    name.textContent = task.input_name;
    name.title = task.input_name;
    li.appendChild(name);

    if (group === 'active') {
      const stage = document.createElement('div');
      stage.className = 'task-stage';
      stage.textContent = task.stage || '…';
      stage.title = task.stage || '';
      li.appendChild(stage);

      const bar = document.createElement('div');
      bar.className = 'progress';
      const fill = document.createElement('div');
      fill.className = 'progress-fill';
      fill.style.width = Math.max(2, Math.min(100, task.progress)) + '%';
      bar.appendChild(fill);
      li.appendChild(bar);

      const pct = document.createElement('span');
      pct.className = 'task-pct';
      pct.textContent = task.progress + '%';
      li.appendChild(pct);
    } else if (group === 'done') {
      const r = task.result || {};
      const meta = document.createElement('div');
      meta.className = 'task-stage';
      meta.textContent = (r.elapsed_s != null ? r.elapsed_s + 's' : '') +
        ' · ' + (r.image_count || 0) + ' 张图 · ' + (r.tier || '');
      li.appendChild(meta);
    } else {
      const stage = document.createElement('div');
      stage.className = 'task-stage task-error';
      stage.textContent = task.error ? shortError(task.error)
                                     : (task.stage || task.status);
      stage.title = task.error || task.stage || '';
      li.appendChild(stage);
    }

    const actions = document.createElement('div');
    actions.className = 'task-actions';
    if (group === 'active') {
      addButton(actions, '终止', '', async function () {
        if (!WS.confirmAction('终止「' + task.input_name + '」？')) return;
        try {
          await WS.postJSON('/api/tasks/' + task.id + '/cancel', {});
          refresh();
        } catch (err) { WS.toast(err.message, 'err'); }
      });
    } else if (group === 'done') {
      addButton(actions, '预览', 'btn-accent', function () {
        if (window.WSPreview) window.WSPreview.open(task.id, task.input_name);
      });
      addButton(actions, '下载', '', function () {
        window.location.href = '/api/tasks/' + task.id + '/download';
      });
      addButton(actions, '文件夹', '', function () { revealTask(task); });
      addButton(actions, '删除', 'btn-danger', function () { removeTask(task); });
    } else {
      addButton(actions, '重试', 'btn-accent', async function () {
        try {
          await WS.postJSON('/api/tasks/' + task.id + '/retry', {});
          refresh();
        } catch (err) { WS.toast(err.message, 'err'); }
      });
      addButton(actions, '文件夹', '', function () { revealTask(task); });
      addButton(actions, '删除', 'btn-danger', function () { removeTask(task); });
    }
    li.appendChild(actions);
    return li;
  }

  function apply(groups) {
    const seen = new Set();
    GROUPS.forEach(function (group) {
      const tasks = groups[group] || [];
      const list = document.getElementById('list-' + group);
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
        list.appendChild(row);  // 已存在节点被移动到末尾 -> 顺序与 tasks 一致
      });
      document.getElementById('empty-' + group)
        .classList.toggle('hidden', tasks.length > 0);
      document.getElementById('count-' + group).textContent = tasks.length;
    });
    rows.forEach(function (row, id) {
      if (!seen.has(id)) { row.remove(); rows.delete(id); }
    });
    const total = GROUPS.reduce(function (n, g) { return n + (groups[g] || []).length; }, 0);
    document.getElementById('tasks-counts').textContent = total ? total + ' 条' : '';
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
