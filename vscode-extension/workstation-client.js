// 截图转代码 —— MinerU 工作站 HTTP 客户端（纯 Node，不依赖 vscode）
//
// 职责：服务探测 / 未运行时拉起 / 截图上传建任务 / 轮询 / 读结果 / 保存 /
//       TeX 长图编译与下载。独立成模块，test/e2e-client.js 可脱离 VSCode 跑全链路。
//
// 工作站截图 API（见 app/routes/shots.py）：
//   POST /api/shots                 multipart: file + render_image → 建任务
//   POST /api/shots/clipboard       { render_image } → 直接读本机剪贴板建任务
//   GET  /api/shots?limit=50        历史（最新在前）
//   GET  /api/shots/{id}            { shot, md, tex, image }
//   POST /api/shots/{id}/save       { lang: md|tex, content }
//   POST /api/shots/{id}/tex-image  把当前 result.tex 编译为长图 PNG
//   POST /api/shots/{id}/tex-image/copy  把长图写入系统剪贴板
//   GET  /api/shots/{id}/image      原始截图
//   GET  /api/shots/{id}/tex-image  编译好的长图
//   POST /api/shots/{id}/delete     删除记录与任务目录
//   POST /api/tasks/{id}/cancel|retry   复用任务队列的取消/重试
const http = require('http');
const fs = require('fs');
const path = require('path');
const { spawn } = require('child_process');

const APP_FINGERPRINT = 'mineru-workstation';
const MAX_SHOT_MB = 30;
const MAX_JSON_BYTES = 4 * 1024 * 1024;
const MAX_IMAGE_BYTES = 64 * 1024 * 1024;

class WorkstationError extends Error {
  constructor(message, { code, status } = {}) {
    super(message);
    this.name = 'WorkstationError';
    this.code = code;     // 网络层错误码（ECONNREFUSED 等）
    this.status = status; // HTTP 状态码
  }
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function readBody(stream, limit = MAX_JSON_BYTES) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    stream.on('data', (chunk) => {
      total += chunk.length;
      if (total <= limit) chunks.push(chunk);
    });
    stream.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    stream.on('error', reject);
  });
}

function readBodyBuffer(stream, limit = MAX_IMAGE_BYTES) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    stream.on('data', (chunk) => {
      total += chunk.length;
      if (total > limit) {
        reject(new WorkstationError('返回内容过大（超过 64 MB）'));
        stream.destroy();
        return;
      }
      chunks.push(chunk);
    });
    stream.on('end', () => resolve(Buffer.concat(chunks)));
    stream.on('error', reject);
  });
}

function detailText(text) {
  const raw = String(text || '').trim();
  if (!raw) return '';
  try {
    const data = JSON.parse(raw);
    if (data && data.detail) return String(data.detail);
  } catch {
    /* 非 JSON：原样截断 */
  }
  return raw.slice(0, 300);
}

function httpErrorText(code, detail) {
  const d = detail && String(detail).trim();
  if (code === 400) return d || '工作站拒绝了请求（400）';
  if (code === 404) return d || '记录或产物不存在（可能已在工作站里删除）';
  if (code === 413) return d || `截图超过 ${MAX_SHOT_MB} MB 上限`;
  if (code >= 500) return '工作站内部错误：' + (d || `HTTP ${code}`);
  return `HTTP ${code}：` + (d || '请求失败');
}

function mapNetError(error, baseUrl) {
  if (error instanceof WorkstationError) return error;
  switch (error && error.code) {
    case 'ECONNREFUSED':
      return new WorkstationError(`工作站未运行（${baseUrl} 拒绝连接）`, { code: error.code });
    case 'ECONNRESET':
    case 'EPIPE':
      return new WorkstationError('与工作站的连接中断（服务可能已退出）', { code: error.code });
    case 'ENOENT':
      return new WorkstationError(`文件不存在或已被移动：${error.path || ''}`, { code: error.code });
    case 'ETIMEDOUT':
      return new WorkstationError(`请求超时（${baseUrl}）`, { code: error.code });
    default:
      return new WorkstationError(error && error.message ? error.message : String(error));
  }
}

function venvPython(workstationDir, windowless = false) {
  if (process.platform === 'win32') {
    return path.join(
      workstationDir, '.venv', 'Scripts', windowless ? 'pythonw.exe' : 'python.exe');
  }
  return path.join(workstationDir, '.venv', 'bin', 'python');
}

class WorkstationClient {
  constructor(baseUrl, opts = {}) {
    this.baseUrl = String(baseUrl).replace(/\/+$/, '');
    this.requestTimeoutMs = opts.requestTimeoutMs != null ? opts.requestTimeoutMs : 20000;
    this.ioIdleTimeoutMs = opts.ioIdleTimeoutMs != null ? opts.ioIdleTimeoutMs : 120000;
  }

  get _addr() {
    const url = new URL(this.baseUrl);
    return { host: url.hostname, port: Number(url.port || 80) };
  }

  // ---------- 底层请求 ----------

  _request(method, reqPath, { json = null, idle = false } = {}) {
    return new Promise((resolve, reject) => {
      const { host, port } = this._addr;
      const body = json === null ? null : Buffer.from(JSON.stringify(json), 'utf8');
      const req = http.request(
        {
          host,
          port,
          method,
          path: reqPath,
          headers: body
            ? { 'Content-Type': 'application/json', 'Content-Length': body.length }
            : {},
        },
        (res) => resolve({ statusCode: res.statusCode, headers: res.headers, res })
      );
      req.setTimeout(idle ? this.ioIdleTimeoutMs : this.requestTimeoutMs, () => {
        req.destroy(new WorkstationError(`请求超时（${this.baseUrl}${reqPath}）`, { code: 'ETIMEDOUT' }));
      });
      req.on('error', (e) => reject(mapNetError(e, this.baseUrl)));
      if (body) req.write(body);
      req.end();
    });
  }

  async _json(method, reqPath, opts = {}) {
    const { statusCode, res } = await this._request(method, reqPath, opts);
    const text = await readBody(res).catch(() => '');
    let data = null;
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      /* 交给下面按状态码报错 */
    }
    if (statusCode < 200 || statusCode >= 300) {
      throw new WorkstationError(
        httpErrorText(statusCode, detailText(text)), { status: statusCode });
    }
    return data;
  }

  async _image(reqPath) {
    const { statusCode, res } = await this._request('GET', reqPath, { idle: true });
    if (statusCode < 200 || statusCode >= 300) {
      const text = await readBody(res, 64 * 1024).catch(() => '');
      throw new WorkstationError(
        httpErrorText(statusCode, detailText(text)), { status: statusCode });
    }
    return readBodyBuffer(res);
  }

  // ---------- 服务探测与拉起 ----------

  // 探测某端口是否为 MinerU 工作站（静默：任何失败都返回 null）
  static async probe(port, timeoutMs = 800) {
    return new Promise((resolve) => {
      const req = http.request(
        { host: '127.0.0.1', port, path: '/api/ping', method: 'GET', timeout: timeoutMs },
        (res) => {
          readBody(res, 4096).then((text) => {
            try {
              const data = JSON.parse(text);
              resolve(
                data && data.app === APP_FINGERPRINT
                  ? { baseUrl: `http://127.0.0.1:${port}`, port, app: data.app }
                  : null
              );
            } catch {
              resolve(null);
            }
          }).catch(() => resolve(null));
        }
      );
      req.on('timeout', () => { req.destroy(); resolve(null); });
      req.on('error', () => resolve(null));
      req.end();
    });
  }

  static async detect(ports, timeoutMs = 800) {
    for (const port of ports) {
      const hit = await WorkstationClient.probe(port, timeoutMs);
      if (hit) return hit;
    }
    return null;
  }

  static headlessLogPath(workstationDir) {
    return path.join(workstationDir, 'data', 'vscode-headless.log');
  }

  // 拉起 headless 服务（无窗口、不弹浏览器）；detached：VSCode 退出后服务继续跑
  static spawnHeadless({ workstationDir, port }) {
    const python = venvPython(workstationDir, false);
    if (!fs.existsSync(python)) {
      throw new WorkstationError(
        `未找到工作站解释器：${python}\n请先在工作站目录运行 安装.cmd（或修改 mineruShot.workstationDir）。`
      );
    }
    const logPath = WorkstationClient.headlessLogPath(workstationDir);
    fs.mkdirSync(path.dirname(logPath), { recursive: true });
    fs.appendFileSync(
      logPath,
      `\n=== ${new Date().toLocaleString()} 由「截图转代码」扩展拉起（端口 ${port}）===\n`,
      'utf8'
    );
    const fd = fs.openSync(logPath, 'a');
    const child = spawn(python, ['-m', 'app.main'], {
      cwd: workstationDir, // -m app.main 依赖 cwd 可被 import
      detached: true,
      windowsHide: true,
      stdio: ['ignore', fd, fd], // 日志落盘；不用 pipe（宿主断开会 EPIPE）
      env: {
        ...process.env,
        WORKSTATION_NO_BROWSER: '1',
        WORKSTATION_PORT: String(port),
        PYTHONUTF8: '1',
        PYTHONIOENCODING: 'utf-8',
      },
    });
    child.unref();
    fs.closeSync(fd);
    return { pid: child.pid, logPath, child };
  }

  // 拉起桌面窗口（与 启动.cmd 一致：pythonw + desktop.py）
  static spawnDesktop({ workstationDir }) {
    const python = venvPython(workstationDir, process.platform === 'win32');
    if (!fs.existsSync(python)) {
      throw new WorkstationError(
        `未找到工作站解释器：${python}\n请先在工作站目录运行 安装.cmd（或修改 mineruShot.workstationDir）。`
      );
    }
    const child = spawn(python, ['desktop.py'], {
      cwd: workstationDir,
      detached: true,
      windowsHide: true,
      stdio: 'ignore',
    });
    child.unref();
    return { pid: child.pid, child };
  }

  static async waitForPing(ports, timeoutMs = 30000, child = null) {
    const started = Date.now();
    let exited = null;
    if (child) child.once('exit', (code) => { exited = code; });
    while (Date.now() - started < timeoutMs) {
      if (exited !== null) return { hit: null, exited, elapsedMs: Date.now() - started };
      const hit = await WorkstationClient.detect(ports, 800);
      if (hit) return { hit, exited: null, elapsedMs: Date.now() - started };
      await sleep(500);
    }
    return { hit: null, exited, elapsedMs: Date.now() - started };
  }

  static tailLog(logPath, lines = 20) {
    try {
      const size = fs.statSync(logPath).size;
      const start = Math.max(0, size - 16384);
      const fd = fs.openSync(logPath, 'r');
      const buffer = Buffer.alloc(size - start);
      fs.readSync(fd, buffer, 0, buffer.length, start);
      fs.closeSync(fd);
      return buffer.toString('utf8').split(/\r?\n/).slice(-lines).join('\n');
    } catch {
      return '';
    }
  }

  // ---------- 截图业务 ----------

  // 剪贴板截图：由服务端读取系统剪贴板（扩展端读图片不可靠）
  async createShotFromClipboard(renderImage = false) {
    const data = await this._json('POST', '/api/shots/clipboard', {
      json: { render_image: !!renderImage },
    });
    if (!data || !data.shot || !data.shot.id) {
      throw new WorkstationError('建任务响应异常（缺少 shot.id）');
    }
    return data.shot;
  }

  // 上传图片文件建任务（流式 multipart，不整读进内存）
  async createShotFromFile(localPath, renderImage = false, onBytes) {
    let stat;
    try {
      stat = fs.statSync(localPath);
    } catch {
      throw new WorkstationError(`图片不存在：${localPath}`);
    }
    if (!stat.isFile()) throw new WorkstationError(`不是文件：${localPath}`);
    if (stat.size > MAX_SHOT_MB * 1024 * 1024) {
      throw new WorkstationError(
        `图片超过 ${MAX_SHOT_MB} MB 上限：${path.basename(localPath)}`);
    }

    const size = stat.size;
    const boundary = '----mineruShot' + Date.now().toString(16) +
      Math.random().toString(16).slice(2, 8);
    const filename = path.basename(localPath).replace(/["\r\n]/g, '_');
    const head = Buffer.from(
      `--${boundary}\r\n` +
      'Content-Disposition: form-data; name="render_image"\r\n\r\n' +
      `${renderImage ? 'true' : 'false'}\r\n` +
      `--${boundary}\r\n` +
      `Content-Disposition: form-data; name="file"; filename="${filename}"\r\n` +
      'Content-Type: application/octet-stream\r\n\r\n',
      'utf8'
    );
    const tail = Buffer.from(`\r\n--${boundary}--\r\n`, 'utf8');

    const data = await new Promise((resolve, reject) => {
      const { host, port } = this._addr;
      const req = http.request(
        {
          host,
          port,
          method: 'POST',
          path: '/api/shots',
          headers: {
            'Content-Type': `multipart/form-data; boundary=${boundary}`,
            'Content-Length': head.length + size + tail.length,
          },
        },
        (res) => {
          readBody(res)
            .then((text) => {
              let parsed = null;
              try {
                parsed = text ? JSON.parse(text) : null;
              } catch {
                /* 下面按状态码报错 */
              }
              if (res.statusCode < 200 || res.statusCode >= 300) {
                reject(new WorkstationError(
                  httpErrorText(res.statusCode, detailText(text)),
                  { status: res.statusCode }));
                return;
              }
              if (!parsed || !parsed.shot || !parsed.shot.id) {
                reject(new WorkstationError('建任务响应异常（缺少 shot.id）'));
                return;
              }
              resolve(parsed);
            })
            .catch((e) => reject(mapNetError(e, this.baseUrl)));
        }
      );
      req.setTimeout(this.ioIdleTimeoutMs, () => {
        req.destroy(new WorkstationError(
          '上传超时（与工作站的连接长时间无响应）', { code: 'ETIMEDOUT' }));
      });
      req.on('error', (e) => reject(mapNetError(e, this.baseUrl)));
      req.write(head);
      let sent = 0;
      const stream = fs.createReadStream(localPath, { highWaterMark: 1 << 20 });
      stream.on('data', (chunk) => {
        sent += chunk.length;
        if (onBytes) onBytes(sent, size);
      });
      stream.on('error', (e) => {
        req.destroy();
        reject(new WorkstationError(`读取图片失败：${e.message}`));
      });
      stream.on('end', () => req.end(tail));
      stream.pipe(req, { end: false });
    });
    return data.shot;
  }

  async listShots(limit = 50) {
    const data = await this._json('GET', `/api/shots?limit=${encodeURIComponent(limit)}`);
    return (data && data.shots) || [];
  }

  // 详情：{ shot, md, tex, image }；image 为 null 表示长图尚未生成
  async getShot(id) {
    return this._json('GET', `/api/shots/${encodeURIComponent(id)}`);
  }

  async saveShot(id, lang, content) {
    return this._json('POST', `/api/shots/${encodeURIComponent(id)}/save`, {
      json: { lang, content },
    });
  }

  async generateTexImage(id) {
    return this._json('POST', `/api/shots/${encodeURIComponent(id)}/tex-image`);
  }

  async copyTexImage(id) {
    return this._json('POST', `/api/shots/${encodeURIComponent(id)}/tex-image/copy`);
  }

  async deleteShot(id) {
    return this._json('POST', `/api/shots/${encodeURIComponent(id)}/delete`);
  }

  async cancelShot(id) {
    return this._json('POST', `/api/tasks/${encodeURIComponent(id)}/cancel`);
  }

  async retryShot(id) {
    return this._json('POST', `/api/tasks/${encodeURIComponent(id)}/retry`);
  }

  // kind: input = 原始截图；tex = 编译后的长图
  async downloadShotImage(id, kind = 'tex') {
    const tail = kind === 'tex' ? 'tex-image' : 'image';
    return this._image(`/api/shots/${encodeURIComponent(id)}/${tail}`);
  }

  // webview 里 <img src> 直接用的地址（带时间戳绕过缓存）
  shotImageUrl(id, kind = 'tex') {
    const tail = kind === 'tex' ? 'tex-image' : 'image';
    return `${this.baseUrl}/api/shots/${encodeURIComponent(id)}/${tail}?t=${Date.now()}`;
  }
}

module.exports = {
  WorkstationClient,
  WorkstationError,
  APP_FINGERPRINT,
  MAX_SHOT_MB,
};
