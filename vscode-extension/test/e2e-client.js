#!/usr/bin/env node
// 截图转代码扩展 —— 脱离 VSCode 的全链路烟测
//
// 用法：node test/e2e-client.js [图片路径]
// 默认用仓库 tmp/e2e/clipboard-backup.png（含中文、公式的截图）。
//
// 覆盖：探测/拉起工作站 → 上传截图 → 轮询 → MD/TeX → 手动编译长图 →
//       PNG 下载 → 保存修改 → 历史列表 → 删除记录。
// 需要本机 MinerU 服务、pandoc、xelatex + pdftoppm（与工作站截图链路一致）。
const fs = require('fs');
const path = require('path');
const { WorkstationClient } = require('../workstation-client');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const DEFAULT_IMAGE = path.join(REPO_ROOT, 'tmp', 'e2e', 'clipboard-backup.png');
const IMAGE = path.resolve(process.argv[2] || DEFAULT_IMAGE);
const PORT = Number(process.env.WORKSTATION_PORT_TEST || 8801);
const POLL_MS = 1500;
const TIMEOUT_MS = 5 * 60 * 1000;

function say(text) {
  console.log(text);
}

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function main() {
  assert(fs.existsSync(IMAGE), `测试图片不存在：${IMAGE}`);

  say(`[1/8] 探测工作站（端口 8802 / ${PORT}）…`);
  let hit = await WorkstationClient.detect([8802, PORT], 800);
  if (!hit) {
    say('      未发现运行中的实例，拉起 headless 服务…');
    const spawned = WorkstationClient.spawnHeadless({
      workstationDir: REPO_ROOT, port: PORT,
    });
    const ready = await WorkstationClient.waitForPing([PORT], 30000, spawned.child);
    if (!ready.hit) {
      throw new Error(
        `服务启动失败（code=${ready.exited}），日志尾部：\n` +
        WorkstationClient.tailLog(spawned.logPath, 30));
    }
    hit = ready.hit;
  }
  const client = new WorkstationClient(hit.baseUrl);
  say(`      使用 ${client.baseUrl}`);

  say('[2/8] 上传截图并建任务…');
  const shot = await client.createShotFromFile(IMAGE, false);
  assert(shot && shot.id, '建任务失败：缺少 shot.id');
  say(`      shot.id=${shot.id}  input=${shot.input_name}`);

  say('[3/8] 轮询识别进度…');
  const started = Date.now();
  let detail = null;
  let lastLine = '';
  while (Date.now() - started < TIMEOUT_MS) {
    detail = await client.getShot(shot.id);
    const s = detail.shot;
    const line = `${s.status} ${s.progress || 0}% ${s.stage || ''}`;
    if (line !== lastLine) {
      say(`      ${line}`);
      lastLine = line;
    }
    if (s.status === 'done') break;
    if (['failed', 'cancelled', 'interrupted'].includes(s.status)) {
      throw new Error(`任务${s.status}：${s.error || s.stage || '未知原因'}`);
    }
    await sleep(POLL_MS);
  }
  assert(detail && detail.shot.status === 'done', '等待识别超时');
  assert(detail.md && detail.md.trim().length > 0, 'Markdown 为空');
  assert(detail.tex && detail.tex.trim().length > 0,
    `TeX 为空：${detail.shot.tex_error || '未返回原因'}`);
  say(`      MD ${detail.md.length} 字符；TeX ${detail.tex.length} 字符`);

  say('[4/8] 手动编译 TeX 长图…');
  const generated = await client.generateTexImage(shot.id);
  assert(generated && generated.image, '长图生成失败：响应缺少 image');
  assert(generated.image.pages >= 1, '长图页数异常');
  say(`      ${generated.image.pages} 页，` +
    `${generated.image.width}×${generated.image.height} px`);

  say('[5/8] 下载长图并校验 PNG…');
  const png = await client.downloadShotImage(shot.id, 'tex');
  assert(png.length > 1000, '长图字节数异常');
  assert(png.slice(0, 8).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10])),
    '长图不是合法 PNG');
  say(`      PNG ${png.length} 字节`);

  say('[6/8] 保存 Markdown 修改…');
  const marker = '\n\n<!-- e2e-client marker -->\n';
  const saved = await client.saveShot(shot.id, 'md', detail.md + marker);
  assert(saved && saved.shot, '保存响应异常');
  const afterSave = await client.getShot(shot.id);
  assert(afterSave.md.endsWith(marker), '保存后的 Markdown 与写入内容不一致');
  say('      保存成功，读回一致');

  say('[7/8] 历史列表包含该记录…');
  const shots = await client.listShots(50);
  assert(shots.some((s) => s.id === shot.id), '历史列表缺少该记录');
  say(`      历史共 ${shots.length} 条`);

  say('[8/8] 删除测试记录…');
  await client.deleteShot(shot.id);
  const afterDelete = await client.listShots(50);
  assert(!afterDelete.some((s) => s.id === shot.id), '删除后记录仍存在');
  say('      已删除');

  say('\nPASS：截图 → MD/TeX → 长图 → 保存 → 删除 全链路通过');
}

main().catch((error) => {
  console.error('\nFAIL：' + (error && error.message ? error.message : error));
  process.exitCode = 1;
});
