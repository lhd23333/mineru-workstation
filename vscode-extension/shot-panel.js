// 截图转代码 —— VSCode 结果面板（Webview）
//
// 面板只做展示与收集输入；所有 HTTP、文件落盘、剪贴板与编辑器操作都在扩展
// 主进程完成（webview 不直接访问工作站，避免 CORS 与权限问题）。
const vscode = require('vscode');
const fs = require('fs');
const os = require('os');
const path = require('path');

const ACTIVE_STATUSES = new Set(['queued', 'running']);
const SETTLED_STATUSES = new Set(['done', 'failed', 'cancelled', 'interrupted']);
const HISTORY_LIMIT = 50;

let logger = () => {};
let extensionUri = null;
let panel = null;
let client = null;
let baseUrl = '';
let cfg = null;
let currentShotId = null;
let pendingShotId = null;
let pollTimer = null;
let tickBusy = false;
let tickCount = 0;
let lastPushedDetail = null;
let detailSeq = 0;   // 显式切换记录的序号：慢请求返回时丢弃过期结果

function log(message) {
  logger(message);
}

function post(message) {
  if (panel) panel.webview.postMessage(message);
}

function toast(text, kind = 'info') {
  post({ type: 'toast', text, kind });
}

// 面板左侧「编译图片」开关：以 VSCode 设置为准，实时回填到 webview
function postConfig() {
  const renderImage = !!vscode.workspace
    .getConfiguration('mineruShot').get('renderImage', false);
  post({ type: 'config', renderImage });
}

function statusText(status) {
  return {
    queued: '排队中',
    running: '识别中',
    done: '完成',
    failed: '失败',
    cancelled: '已取消',
    interrupted: '已中断',
  }[status] || status || '';
}

function detailPayload(data) {
  const shot = data.shot || {};
  const id = shot.id;
  return {
    shot,
    md: data.md || '',
    tex: data.tex || '',
    image: data.image || null,
    baseUrl,
    texImageUrl: data.image
      ? `${baseUrl}/api/shots/${encodeURIComponent(id)}/tex-image?t=${Date.now()}`
      : '',
    sourceUrl: `${baseUrl}/api/shots/${encodeURIComponent(id)}/image?t=${Date.now()}`,
  };
}

async function pushHistory() {
  if (!client || !panel) return;
  try {
    const shots = await client.listShots(HISTORY_LIMIT);
    post({ type: 'history', shots });
  } catch (error) {
    log(`[面板] 读取历史失败：${error.message}`);
    post({ type: 'toast', text: `读取历史失败：${error.message}`, kind: 'error' });
  }
}

function shouldPoll(detail) {
  const shot = detail && detail.shot;
  if (!shot) return false;
  return ACTIVE_STATUSES.has(shot.status) || !!shot.image_pending;
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function startPolling() {
  if (pollTimer) return;
  tickCount = 0;
  pollTimer = setInterval(() => { tick(); }, 1500);
}

// mode:
//   select  —— 用户显式选中一条记录（切换详情页，序号递增）
//   refresh —— 当前记录的操作回读（保存 / 生成图片 / 重试）；用户切走后丢弃
//   poll    —— 定时轮询；用户切走后丢弃
async function pushDetail(id, { quiet = false, mode = 'select' } = {}) {
  if (!client || !panel || !id) return null;
  if (mode === 'select') {
    currentShotId = id;
    detailSeq += 1;
  }
  const seq = detailSeq;
  try {
    const data = await client.getShot(id);
    if (!panel) return null;
    // 慢请求返回时用户可能已经切走：只认最新一次显式选择
    if (seq !== detailSeq) return null;
    if (mode !== 'select' && currentShotId !== id) return null;
    currentShotId = id;
    lastPushedDetail = detailPayload(data);
    post({ type: 'detail', detail: lastPushedDetail });
    if (shouldPoll(lastPushedDetail)) startPolling();
    else stopPolling();
    return lastPushedDetail;
  } catch (error) {
    if (!quiet) {
      log(`[面板] 读取记录失败：${error.message}`);
      post({ type: 'toast', text: error.message, kind: 'error' });
    }
    if (error && error.status === 404 && seq === detailSeq) {
      currentShotId = null;
      lastPushedDetail = null;
      stopPolling();
      post({ type: 'cleared' });
      await pushHistory();
    }
    return null;
  }
}

async function tick() {
  if (tickBusy || !panel || !currentShotId) return;
  tickBusy = true;
  try {
    const detail = await pushDetail(currentShotId, { quiet: true, mode: 'poll' });
    if (detail && !shouldPoll(detail)) stopPolling();
    tickCount += 1;
    if (tickCount % 4 === 0) await pushHistory();
  } finally {
    tickBusy = false;
  }
}

async function saveImage(id) {
  const detail = lastPushedDetail;
  const shot = detail && detail.shot && detail.shot.id === id ? detail.shot : null;
  const stem = shot && shot.input_name
    ? path.basename(shot.input_name, path.extname(shot.input_name))
    : 'mineru-shot';
  const stamp = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14);
  const defaultUri = vscode.Uri.file(
    path.join(os.homedir(), `${stem}-tex-${stamp}.png`));
  const picked = await vscode.window.showSaveDialog({
    title: '保存 TeX 长图',
    saveLabel: '保存 PNG',
    defaultUri,
    filters: { 'PNG 图片': ['png'] },
  });
  if (!picked) return;

  const buffer = await client.downloadShotImage(id, 'tex');
  const part = picked.fsPath + '.part';
  fs.writeFileSync(part, buffer);
  fs.renameSync(part, picked.fsPath);
  toast('PNG 已保存');
  const action = await vscode.window.showInformationMessage(
    `已保存：${picked.fsPath}`, '打开图片');
  if (action === '打开图片') {
    vscode.commands.executeCommand('vscode.open', picked);
  }
}

async function deleteShot(id) {
  const answer = await vscode.window.showWarningMessage(
    '删除这条截图记录？任务目录里的原图与结果文件也会一起删除。',
    { modal: true }, '删除');
  if (answer !== '删除') return;
  await client.deleteShot(id);
  if (currentShotId === id) {
    currentShotId = null;
    lastPushedDetail = null;
    stopPolling();
    post({ type: 'cleared' });
  }
  toast('已删除');
  await pushHistory();
}

async function handleMessage(message) {
  if (!message || !message.type) return;
  try {
    switch (message.type) {
      case 'ready':
        postConfig();
        await pushHistory();
        if (pendingShotId) {
          const id = pendingShotId;
          pendingShotId = null;
          await pushDetail(id);
        } else if (currentShotId) {
          await pushDetail(currentShotId);
        }
        break;

      case 'refresh':
        postConfig();
        await pushHistory();
        if (currentShotId) await pushDetail(currentShotId, { mode: 'refresh' });
        break;

      case 'setRenderImage': {
        const value = !!message.value;
        try {
          await vscode.workspace.getConfiguration('mineruShot')
            .update('renderImage', value, vscode.ConfigurationTarget.Global);
        } catch (error) {
          postConfig(); // 写设置失败：把开关拨回真实状态
          throw error;
        }
        if (cfg) cfg.renderImage = value;
        post({ type: 'config', renderImage: value });
        toast(value
          ? '已开启：新截图完成后自动编译长图'
          : '已关闭：解析完成后不再自动编译图片');
        break;
      }

      case 'select':
        await pushDetail(message.id);
        break;

      case 'createClipboard':
        vscode.commands.executeCommand('mineruShot.fromClipboard');
        break;

      case 'createFile':
        vscode.commands.executeCommand('mineruShot.fromFile');
        break;

      case 'save': {
        const lang = message.lang === 'tex' ? 'tex' : 'md';
        const content = message.content || '';
        await client.saveShot(message.id, lang, content);
        post({ type: 'saved', id: message.id, lang, content });
        toast('已保存');
        await pushDetail(message.id, { mode: 'refresh' });
        await pushHistory();
        break;
      }

      case 'revert':
        await pushDetail(message.id);
        break;

      case 'generateImage':
        toast('正在编译长图…');
        await client.generateTexImage(message.id);
        toast('长图已生成');
        await pushDetail(message.id, { mode: 'refresh' });
        await pushHistory();
        break;

      case 'copyImage':
        await client.copyTexImage(message.id);
        toast('图片已写入系统剪贴板');
        break;

      case 'downloadImage':
        await saveImage(message.id);
        break;

      case 'insert':
        await vscode.commands.executeCommand(
          'mineruShot.insertText',
          message.text || '', message.lang, message.mode || 'insert');
        toast(message.mode === 'newDoc' ? '已打开新文档' : '已插入编辑器');
        break;

      case 'copyText':
        await vscode.env.clipboard.writeText(message.text || '');
        toast('已复制');
        break;

      case 'cancel':
        await client.cancelShot(message.id);
        toast('已请求终止，等待引擎到达轮询点');
        await pushDetail(message.id, { mode: 'refresh' });
        break;

      case 'retry':
        await client.retryShot(message.id);
        toast('已重新提交');
        await pushDetail(message.id, { mode: 'refresh' });
        if (lastPushedDetail && shouldPoll(lastPushedDetail)) startPolling();
        break;

      case 'delete':
        await deleteShot(message.id);
        break;

      case 'openWorkstation':
        vscode.env.openExternal(vscode.Uri.parse(`${baseUrl}/shot`));
        break;

      case 'newWindow':
        try {
          await vscode.commands.executeCommand('workbench.action.moveEditorToNewWindow');
        } catch {
          toast('当前 VSCode 版本不支持「移到新窗口」；也可以直接拖动面板标签。');
        }
        break;

      case 'revealSettings':
        await vscode.commands.executeCommand(
          'workbench.action.openSettings', 'mineruShot');
        break;

      case 'showLog':
        vscode.commands.executeCommand('mineruShot.showLog');
        break;

      default:
        break;
    }
  } catch (error) {
    log(`[面板] 操作失败：${error.message}`);
    post({ type: 'toast', text: error.message || String(error), kind: 'error' });
  }
}

function nonce() {
  const chars = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789';
  let text = '';
  for (let i = 0; i < 32; i += 1) {
    text += chars.charAt(Math.floor(Math.random() * chars.length));
  }
  return text;
}

function renderHtml(webview) {
  const mediaRoot = vscode.Uri.joinPath(extensionUri, 'media');
  const template = fs.readFileSync(
    path.join(extensionUri.fsPath, 'media', 'panel.html'), 'utf8');
  return template
    .replace(/__NONCE__/g, nonce())
    .replace(/__CSP_SOURCE__/g, webview.cspSource)
    .replace(/__CSS_URI__/g, String(
      webview.asWebviewUri(vscode.Uri.joinPath(mediaRoot, 'panel.css'))))
    .replace(/__JS_URI__/g, String(
      webview.asWebviewUri(vscode.Uri.joinPath(mediaRoot, 'panel.js'))));
}

class ShotPanel {
  static init({ extensionUri: uri, log: logFn }) {
    extensionUri = uri;
    logger = logFn || (() => {});
  }

  static show(context, options) {
    const { client: c, baseUrl: base, cfg: configuration, shotId } = options;
    client = c;
    baseUrl = base;
    cfg = configuration;

    if (panel) {
      panel.reveal(panel.viewColumn || vscode.ViewColumn.Active, true);
      postConfig();
      if (shotId) {
        pendingShotId = null;
        pushDetail(shotId);
        pushHistory();
      } else {
        pushHistory();
      }
      return;
    }

    pendingShotId = shotId || null;
    // 默认开在当前编辑器右侧（不覆盖用户文件），随后可像普通标签页一样
    // 拖到任意编辑器组、拖成独立窗口，或点面板里的「新窗口」。
    panel = vscode.window.createWebviewPanel(
      'mineruShot.panel',
      '截图转代码',
      { viewColumn: vscode.ViewColumn.Beside, preserveFocus: true },
      {
        enableScripts: true,
        retainContextWhenHidden: true,
        localResourceRoots: [vscode.Uri.joinPath(extensionUri, 'media')],
      }
    );
    panel.webview.html = renderHtml(panel.webview);
    panel.webview.onDidReceiveMessage(handleMessage);
    panel.onDidDispose(() => {
      stopPolling();
      panel = null;
      pendingShotId = null;
    });
  }

  static dispose() {
    if (panel) panel.dispose();
  }
}

module.exports = { ShotPanel };
