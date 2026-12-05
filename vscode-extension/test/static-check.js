#!/usr/bin/env node
// 静态检查：面板 DOM 引用一致性 + 扩展激活（用 mock vscode，不打开 GUI）
const fs = require('fs');
const path = require('path');
const Module = require('module');

const ROOT = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(ROOT, 'media', 'panel.html'), 'utf8');
const panelJs = fs.readFileSync(path.join(ROOT, 'media', 'panel.js'), 'utf8');
const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, 'package.json'), 'utf8'));
const extensionJs = fs.readFileSync(path.join(ROOT, 'extension.js'), 'utf8');

let failures = 0;
function check(condition, message) {
  if (condition) {
    console.log('  ok  ' + message);
  } else {
    failures += 1;
    console.error('FAIL  ' + message);
  }
}

// ---------- 1. panel.js 引用的 DOM id 必须都在 panel.html 里 ----------
console.log('[1] 面板 DOM 引用');
const htmlIds = new Set();
for (const match of html.matchAll(/\bid="([^"]+)"/g)) htmlIds.add(match[1]);
const usedIds = new Set();
for (const match of panelJs.matchAll(/\$\('([^']+)'\)/g)) usedIds.add(match[1]);
for (const id of usedIds) {
  check(htmlIds.has(id), `panel.js 引用的 #${id} 存在于 panel.html`);
}

// ---------- 2. 模板占位符 ----------
console.log('[2] 模板占位符');
for (const token of ['__NONCE__', '__CSP_SOURCE__', '__CSS_URI__', '__JS_URI__']) {
  check(html.includes(token), `panel.html 含占位符 ${token}`);
}
const rendered = html
  .replace(/__NONCE__/g, 'x'.repeat(32))
  .replace(/__CSP_SOURCE__/g, 'vscode-webview://test')
  .replace(/__CSS_URI__/g, 'vscode-webview://test/panel.css')
  .replace(/__JS_URI__/g, 'vscode-webview://test/panel.js');
check(!/__[A-Z_]+__/.test(rendered), '渲染后不残留占位符');
check(/script-src 'nonce-x{32}'/.test(rendered), 'CSP 使用 nonce 限定脚本');
check(/<script nonce="x{32}" src="vscode-webview:\/\/test\/panel\.js">/.test(rendered),
  '脚本标签带同一个 nonce');
check(rendered.includes('http://127.0.0.1:*'), 'CSP 允许加载本机工作站图片');

// ---------- 3. 贡献点 vs 注册命令 ----------
console.log('[3] 命令注册');
const contributed = (pkg.contributes.commands || []).map((c) => c.command);
const registered = new Set(
  [...extensionJs.matchAll(/registerCommand\('([^']+)'/g)].map((m) => m[1]));
for (const command of contributed) {
  check(registered.has(command), `命令 ${command} 已注册`);
}
check(pkg.main && fs.existsSync(path.join(ROOT, pkg.main)), 'package.json main 文件存在');

// ---------- 4. 激活（mock vscode） ----------
console.log('[4] 扩展激活（mock vscode）');
const disposables = [];
const commands = new Map();
const settingValues = { renderImage: false };
const configUpdates = [];
const webviewMessages = [];
let messageHandler = null;
let panelCreations = 0;
let statusBar = null;
const fakePanel = {
  viewColumn: -2,
  webview: {
    html: '',
    cspSource: 'vscode-webview://test',
    asWebviewUri: (uri) => ({
      toString: () => 'vscode-webview://test/' + path.basename(uri.fsPath),
    }),
    postMessage: (message) => webviewMessages.push(message),
    onDidReceiveMessage: (fn) => { messageHandler = fn; },
  },
  reveal() {},
  onDidDispose() {},
  dispose() {},
};
const outputChannel = {
  appendLine() {},
  show() {},
  dispose() {},
};
const vscodeMock = {
  window: {
    createOutputChannel: () => outputChannel,
    createStatusBarItem: () => {
      statusBar = {
        text: '', tooltip: '', command: '', shown: false,
        show() { this.shown = true; },
        dispose() {},
      };
      return statusBar;
    },
    showErrorMessage: () => Promise.resolve(undefined),
    showWarningMessage: () => Promise.resolve(undefined),
    showInformationMessage: () => Promise.resolve(undefined),
    createWebviewPanel: () => {
      panelCreations += 1;
      return fakePanel;
    },
  },
  commands: {
    registerCommand: (name, fn) => {
      commands.set(name, fn);
      return { dispose() {} };
    },
    executeCommand: () => Promise.resolve(),
    getCommands: () => Promise.resolve([...commands.keys()]),
  },
  workspace: {
    getConfiguration: () => ({
      get: (key, fallback) =>
        key === 'renderImage' ? settingValues.renderImage : fallback,
      update: (key, value, target) => {
        settingValues[key] = value;
        configUpdates.push({ key, value, target });
        return Promise.resolve();
      },
    }),
    openTextDocument: () => Promise.resolve({}),
    workspaceFolders: undefined,
  },
  StatusBarAlignment: { Right: 2 },
  ConfigurationTarget: { Global: 1, Workspace: 2 },
  ProgressLocation: { Notification: 15, Window: 10 },
  ViewColumn: { Active: -1, Beside: -2 },
  Uri: {
    joinPath: (base, ...parts) => ({ fsPath: path.join(base.fsPath, ...parts) }),
    file: (p) => ({ fsPath: p }),
    parse: (p) => ({ fsPath: p, toString: () => p }),
  },
  env: { clipboard: { writeText: () => Promise.resolve() }, openExternal: () => Promise.resolve() },
  CancellationError: class CancellationError extends Error {},
};
vscodeMock.window.showTextDocument = () => Promise.resolve();

const originalLoad = Module._load;
Module._load = function (request, parent, isMain) {
  if (request === 'vscode') return vscodeMock;
  return originalLoad.call(this, request, parent, isMain);
};

(async () => {
  let shotPanelClass = null;
  try {
    const extension = require(path.join(ROOT, 'extension.js'));
    const context = {
      subscriptions: disposables,
      extensionUri: vscodeMock.Uri.file(ROOT),
      extensionPath: ROOT,
    };
    extension.activate(context);
    check(disposables.length >= 6, `激活后注册了 ${disposables.length} 个 disposable`);
    check(statusBar && statusBar.shown, '状态栏项已显示');
    check(statusBar.text.includes('截图转代码'), '状态栏文案正确');
    check(commands.has('mineruShot.fromClipboard'), '剪贴板命令可调用');
    check(commands.has('mineruShot.fromFile'), '文件命令可调用');
    check(commands.has('mineruShot.openPanel'), '面板命令可调用');
    check(panelCreations === 0, '激活阶段不创建面板');
    shotPanelClass = require(path.join(ROOT, 'shot-panel.js')).ShotPanel;
    extension.deactivate();
  } catch (error) {
    failures += 1;
    console.error('FAIL  激活异常：' + (error && error.stack ? error.stack : error));
  } finally {
    Module._load = originalLoad;
  }

  // ---------- 5. 面板「编译图片」开关 ----------
  console.log('[5] 编译图片开关');
  try {
    shotPanelClass.show({}, {
      client: { listShots: () => Promise.resolve([]) },
      baseUrl: 'http://127.0.0.1:8801',
      cfg: { renderImage: false },
      shotId: null,
    });
    check(panelCreations === 1, '打开面板时创建 webview');
    check(typeof messageHandler === 'function', '面板已挂载消息处理器');

    await messageHandler({ type: 'ready' });
    check(
      webviewMessages.some((m) => m.type === 'config' && m.renderImage === false),
      '初始开关状态回填为关闭');

    await messageHandler({ type: 'setRenderImage', value: true });
    check(settingValues.renderImage === true, '打开开关写入 renderImage=true');
    check(
      configUpdates.some((u) =>
        u.key === 'renderImage' && u.value === true && u.target === 1),
      '写入目标为 Global');
    check(
      webviewMessages.some((m) => m.type === 'config' && m.renderImage === true),
      '打开后回填开关状态');

    await messageHandler({ type: 'setRenderImage', value: false });
    check(settingValues.renderImage === false, '关闭开关写入 renderImage=false');
    check(
      webviewMessages.some((m) => m.type === 'config' && m.renderImage === false),
      '关闭后回填开关状态');
  } catch (error) {
    failures += 1;
    console.error('FAIL  开关测试异常：' +
      (error && error.stack ? error.stack : error));
  }

  console.log('');
  if (failures) {
    console.error(`FAIL：${failures} 项未通过`);
    process.exitCode = 1;
  } else {
    console.log('PASS：静态检查与 mock 激活全部通过');
  }
})();
