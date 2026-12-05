// 截图转代码 —— VSCode 扩展主进程
//
// 流程：Ctrl+Alt+V 读系统剪贴板（或右键图片文件）→ 上传给本地 MinerU 工作站
//       → 轮询识别进度 → 打开结果面板（Markdown / TeX / 长图 / 原图）。
//
// 分工：本文件只做 VSCode 粘合（命令 / 进度 / 插入编辑器 / 服务就绪）；
//       HTTP 与进程拉起在 workstation-client.js（纯 Node，可脱离 VSCode 测试），
//       结果面板在 shot-panel.js。
const vscode = require('vscode');
const path = require('path');
const fs = require('fs');
const { WorkstationClient, WorkstationError } = require('./workstation-client');
const { ShotPanel } = require('./shot-panel');

const STATUS_TEXT = {
  queued: '排队中',
  running: '识别中',
  done: '完成',
  failed: '失败',
  cancelled: '已取消',
  interrupted: '已中断',
};

const SHOT_EXTS = new Set(['.png', '.jpg', '.jpeg', '.webp']);
const POLL_INTERVAL_MS = 1000;
const TRACK_TIMEOUT_MS = 10 * 60 * 1000;

let output;
let statusBar;
let extensionContext;
let ensurePromise = null;

function log(message) {
  if (output) output.appendLine(`[${new Date().toLocaleTimeString()}] ${message}`);
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function readCfg() {
  const c = vscode.workspace.getConfiguration('mineruShot');
  return {
    workstationDir: String(c.get('workstationDir', '') || '').trim(),
    serverPort: Number(c.get('serverPort', 8801)) || 8801,
    desktopPort: Number(c.get('desktopPort', 8802)) || 8802,
    startMode: c.get('startMode', 'headless'),
    renderImage: !!c.get('renderImage', false),
  };
}

// 工作站目录：配置 > 环境变量 > 扩展目录上两级（开发态）> 配置默认值。
// 从 VSIX 安装时扩展目录在 ~/.vscode/extensions 下，上两级不是仓库，
// 因此以配置（默认值已写成本机仓库路径）为准。
function resolveWorkstationDir(cfg) {
  if (cfg.workstationDir) return cfg.workstationDir;
  const env = String(process.env.MINERU_WORKSTATION_DIR || '').trim();
  if (env) return env;
  const dev = path.resolve(extensionContext.extensionPath, '..', '..');
  if (fs.existsSync(path.join(dev, 'app', 'main.py'))) return dev;
  return extensionContext.extensionPath; // 让后续错误提示指明「目录未配置」
}

function workstationReadyOnDir(dir) {
  return fs.existsSync(path.join(dir, 'app', 'main.py')) &&
    fs.existsSync(path.join(dir, '.venv'));
}

async function ensureClient(cfg) {
  // 并发命令（例如连续按键）共用同一次探测/拉起，避免起两个服务
  if (ensurePromise) return ensurePromise;
  ensurePromise = (async () => {
    const hit = await WorkstationClient.detect([cfg.desktopPort, cfg.serverPort], 800);
    if (hit) {
      log(`复用已运行的实例：${hit.baseUrl}` +
        (hit.port === cfg.desktopPort ? '（桌面窗口）' : '（headless 服务）'));
      return { client: new WorkstationClient(hit.baseUrl), baseUrl: hit.baseUrl, spawned: false };
    }

    if (cfg.startMode === 'never') {
      throw new WorkstationError(
        '工作站未运行，且 mineruShot.startMode = never（不自动启动）。请先打开 MinerU 文件工作站。');
    }
    const dir = resolveWorkstationDir(cfg);
    if (!workstationReadyOnDir(dir)) {
      throw new WorkstationError(
        `工作站目录无效：${dir}\n该目录应包含 app/main.py 与 .venv。请修改 mineruShot.workstationDir。`);
    }

    let spawnInfo;
    if (cfg.startMode === 'desktop') {
      log('启动工作站桌面窗口…');
      spawnInfo = WorkstationClient.spawnDesktop({ workstationDir: dir });
    } else {
      log(`启动 headless 服务（端口 ${cfg.serverPort}）…`);
      spawnInfo = WorkstationClient.spawnHeadless({
        workstationDir: dir, port: cfg.serverPort,
      });
    }

    const { hit: ready, exited, elapsedMs } = await WorkstationClient.waitForPing(
      [cfg.serverPort, cfg.desktopPort], 30000, spawnInfo.child);
    if (!ready) {
      if (spawnInfo.logPath) {
        log('--- 启动日志尾部 ---\n' + WorkstationClient.tailLog(spawnInfo.logPath, 25));
      }
      throw new WorkstationError(
        `工作站启动失败（${exited !== null ? `进程提前退出，code=${exited}` : '30 秒内未就绪'}）。` +
        `端口 ${cfg.serverPort} 可能被其他程序占用，可修改 mineruShot.serverPort。` +
        (spawnInfo.logPath ? `\n日志：${spawnInfo.logPath}` : ''));
    }
    log(`服务已就绪：${ready.baseUrl}（${elapsedMs} ms）`);
    return { client: new WorkstationClient(ready.baseUrl), baseUrl: ready.baseUrl, spawned: true };
  })().finally(() => { ensurePromise = null; });
  return ensurePromise;
}

function flashStatus(text, ms = 4000) {
  if (!statusBar) return;
  statusBar.text = text;
  setTimeout(() => {
    if (statusBar) statusBar.text = '$(device-camera) 截图转代码';
  }, ms);
}

function handleError(error, title) {
  if (error instanceof vscode.CancellationError ||
      (error && error.name === 'CancellationError')) {
    log(`已取消：${title}`);
    flashStatus('$(circle-slash) 截图转代码：已取消');
    return;
  }
  const message = error && error.message ? error.message : String(error);
  log(`${title}：${message}`);
  if (error && error.stack) log(error.stack);
  vscode.window.showErrorMessage(`${title}：${message}`, '显示日志', '打开设置').then((pick) => {
    if (pick === '显示日志') output.show();
    else if (pick === '打开设置') {
      vscode.commands.executeCommand('workbench.action.openSettings', 'mineruShot');
    }
  });
}

// 轮询任务直到 done；进度写进通知进度条。返回 GET /api/shots/{id} 的完整结果。
async function trackShot(client, shotId, progress, token) {
  const started = Date.now();
  let lastPercent = 0;
  while (true) {
    if (token && token.isCancellationRequested) {
      try {
        await client.cancelShot(shotId);
        log(`已请求终止任务 ${shotId}`);
      } catch (e) {
        log(`终止请求失败：${e.message}`);
      }
      throw new vscode.CancellationError();
    }

    const data = await client.getShot(shotId);
    const shot = data.shot || {};
    const percent = Math.max(0, Math.min(100, Number(shot.progress) || 0));
    const stage = shot.stage || STATUS_TEXT[shot.status] || '';
    progress.report({
      increment: Math.max(0, percent - lastPercent),
      message: stage ? `${stage}（${percent}%）` : `${percent}%`,
    });
    lastPercent = Math.max(lastPercent, percent);

    if (shot.status === 'done') return data;
    if (['failed', 'cancelled', 'interrupted'].includes(shot.status)) {
      throw new Error(
        `任务${STATUS_TEXT[shot.status] || shot.status}：${shot.error || shot.stage || '未返回原因'}`);
    }
    if (Date.now() - started > TRACK_TIMEOUT_MS) {
      throw new Error('等待识别超时（10 分钟）；任务仍可能在工作站继续运行，可稍后在面板里刷新。');
    }
    await sleep(POLL_INTERVAL_MS);
  }
}

async function insertText(text, lang, mode) {
  if (!text) {
    vscode.window.showWarningMessage('内容为空，没有可插入的文本。');
    return;
  }
  const language = lang === 'tex' ? 'latex' : 'markdown';
  const editor = vscode.window.activeTextEditor;
  if (mode === 'newDoc' || !editor) {
    const doc = await vscode.workspace.openTextDocument({ content: text, language });
    await vscode.window.showTextDocument(doc, { preview: false });
    return;
  }
  const ok = await editor.edit((builder) => {
    builder.insert(editor.selection.active, text);
  });
  if (!ok) vscode.window.showWarningMessage('插入失败：编辑器当前不可写。');
}

function allowedImage(uri) {
  return uri && uri.fsPath && SHOT_EXTS.has(path.extname(uri.fsPath).toLowerCase());
}

async function runShot(source, fileUri) {
  const cfg = readCfg();
  const baseTitle = source === 'clipboard'
    ? '截图转代码：识别剪贴板截图'
    : `截图转代码：识别 ${path.basename(fileUri.fsPath)}`;

  try {
    await vscode.window.withProgress(
      {
        location: vscode.ProgressLocation.Notification,
        title: baseTitle,
        cancellable: true,
      },
      async (progress, token) => {
        progress.report({ message: '连接工作站…' });
        const { client, baseUrl } = await ensureClient(cfg);

        let shot;
        if (source === 'clipboard') {
          progress.report({ message: '读取系统剪贴板…' });
          shot = await client.createShotFromClipboard(cfg.renderImage);
        } else {
          progress.report({ message: '上传图片…' });
          shot = await client.createShotFromFile(
            fileUri.fsPath, cfg.renderImage,
            (sent, total) => {
              const pct = total ? Math.round((sent / total) * 100) : 0;
              progress.report({ message: `上传图片 ${pct}%` });
            });
        }
        log(`建任务 ${shot.id}（${shot.input_name || ''}）`);

        const detail = await trackShot(client, shot.id, progress, token);
        const res = (detail.shot && detail.shot.result) || {};
        log(`完成 ${shot.id}：MD ${res.md_chars || 0} 字，` +
          `TeX ${res.tex_ok ? '已生成' : '未生成'}，耗时 ${res.elapsed_s || '?'} s`);
        flashStatus('$(check) 截图识别完成');

        ShotPanel.show(extensionContext, {
          client, baseUrl, cfg, shotId: shot.id,
        });
      }
    );
  } catch (error) {
    handleError(error, '截图转代码');
  }
}

async function commandFromClipboard() {
  await runShot('clipboard', null);
}

async function commandFromFile(uri) {
  let target = uri;
  if (!allowedImage(target)) {
    const picked = await vscode.window.showOpenDialog({
      title: '选择要识别的截图',
      canSelectMany: false,
      openLabel: '识别这张图片',
      filters: { '图片': ['png', 'jpg', 'jpeg', 'webp'] },
    });
    if (!picked || !picked.length) return;
    target = picked[0];
  }
  if (!allowedImage(target)) {
    vscode.window.showWarningMessage('仅支持 PNG / JPG / WebP 图片。');
    return;
  }
  await runShot('file', target);
}

async function commandOpenPanel() {
  const cfg = readCfg();
  try {
    const { client, baseUrl } = await vscode.window.withProgress(
      {
        location: vscode.ProgressLocation.Window,
        title: '连接 MinerU 工作站…',
        cancellable: false,
      },
      () => ensureClient(cfg)
    );
    ShotPanel.show(extensionContext, { client, baseUrl, cfg, shotId: null });
  } catch (error) {
    handleError(error, '打开截图转代码面板');
  }
}

function activate(context) {
  extensionContext = context;
  output = vscode.window.createOutputChannel('截图转代码');

  statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
  statusBar.text = '$(device-camera) 截图转代码';
  statusBar.tooltip = '打开截图转代码面板（Ctrl+Alt+V 直接识别剪贴板截图）';
  statusBar.command = 'mineruShot.openPanel';
  statusBar.show();

  ShotPanel.init({ extensionUri: context.extensionUri, log });

  context.subscriptions.push(
    output,
    statusBar,
    vscode.commands.registerCommand('mineruShot.fromClipboard', commandFromClipboard),
    vscode.commands.registerCommand('mineruShot.fromFile', commandFromFile),
    vscode.commands.registerCommand('mineruShot.openPanel', commandOpenPanel),
    vscode.commands.registerCommand('mineruShot.showLog', () => output.show()),
    // 面板里的「插入」经由这里执行，保证 activeTextEditor 是用户当前编辑器
    vscode.commands.registerCommand('mineruShot.insertText',
      (text, lang, mode) => insertText(text, lang, mode)),
    vscode.commands.registerCommand('mineruShot.revealSettings', () =>
      vscode.commands.executeCommand('workbench.action.openSettings', 'mineruShot'))
  );

  log('扩展已激活。Ctrl+Alt+V 识别剪贴板截图。');
}

function deactivate() {
  /* 面板与定时器由 ShotPanel 自行释放 */
}

module.exports = { activate, deactivate };
