# 截图转代码（MinerU 工作站）

把截图交给本机 [MinerU 文件工作站](../../README.md)，识别为 **Markdown**，再生成可编译的 **LaTeX 片段** 与 **长图 PNG**——全程不出本机。

结果面板是**普通编辑器标签页**：可以拖到任意编辑器组、拖成独立窗口，或点面板里的「新窗口」按钮，按自己的工作流摆放。

## 功能

- **剪贴板截图**：`Ctrl+Alt+V`（macOS `Cmd+Alt+V`）读取系统剪贴板图片，自动识别
- **右键图片文件**：资源管理器里右键 PNG / JPG / WebP →「截图转代码：选择图片文件…」
- **Markdown + TeX 双产物**：识别结果可原地编辑、保存；MD 与 TeX 各自独立
- **插入编辑器**：把当前编辑器光标处插入 Markdown / LaTeX；没有活动编辑器时打开新文档
- **TeX 长图**：一键把当前 TeX 编译成长图（多页竖向拼接、裁掉页边空白），可预览、复制到系统剪贴板、下载 PNG
- **编译图片开关**：面板左侧可直接勾选「编译图片」，开启后新截图识别完成会自动在后台生成长图；关闭时可随时在「图片」页手动生成
- **历史回看**：左侧列表保留最近 50 条记录，可重试、终止、删除
- **自动拉起工作站**：工作站没开时插件会自动拉起 headless 服务（端口 8801），无需先手动打开

## 安装

在本仓库根目录执行（先把扩展目录打包成 VSIX，再安装）：

```bat
cd vscode-extension
npx --yes @vscode/vsce package --allow-missing-repository
code --install-extension mineru-shot-1.0.0.vsix
```

安装后在扩展列表里能看到「截图转代码（MinerU 工作站）」。重新打包用 `--force` 覆盖安装即可。

## 使用

1. 截图到剪贴板（QQ / 微信 / Win+Shift+S 都可以）
2. 在 VSCode 里按 `Ctrl+Alt+V`
3. 通知区显示识别进度；完成后右侧打开结果面板
4. 在 **Markdown / TeX** 页编辑，`Ctrl+S` 保存；点「插入编辑器」写进当前光标
5. 在 **图片** 页点「生成图片」，预览长图后「复制图片」或「下载 PNG」

面板拖动方式：

- 拖动标签页到左右/上下的编辑器组 → 分屏
- 拖动标签页到窗口外 → 独立窗口（VSCode 1.85+）
- 点面板右上角「新窗口」→ 直接把面板移到新窗口
- 面板左上角 `☰` → 显示/隐藏历史栏，窗口窄时更好用

## 前置条件

- 本机已部署 **MinerU 文件工作站**（含 `.venv`、`app/main.py`）
- 截图识别依赖工作站里的 MinerU 本地服务；TeX 片段依赖 **pandoc**；长图依赖 **xelatex + pdftoppm**（MiKTeX 自带）
- 右键粘贴与「复制图片」走服务端系统剪贴板，目前仅 Windows

## 配置

| 配置 | 默认值 | 说明 |
|---|---|---|
| `mineruShot.workstationDir` | 本机仓库路径 | 工作站仓库根目录（含 `app/main.py` 与 `.venv`） |
| `mineruShot.serverPort` | `8801` | headless 服务端口；未运行时就拉起到这个端口 |
| `mineruShot.desktopPort` | `8802` | 桌面窗口端口；探测时优先复用已打开的桌面窗口 |
| `mineruShot.startMode` | `headless` | 未运行时的策略：`headless` 后台服务 / `desktop` 桌面窗口 / `never` 只提示 |
| `mineruShot.renderImage` | `false` | 转换完成后自动编译长图（后台进行，约多花 2~5 秒）；也可在面板左侧「编译图片」开关切换，关闭时在图片页手动生成 |

`mineruShot.workstationDir` 留空时依次尝试：环境变量 `MINERU_WORKSTATION_DIR` → 扩展目录上两级（开发态）→ 报错提示。

## 常见问题

**提示「工作站未运行」**：确认 `mineruShot.workstationDir` 指向的目录里有 `app/main.py` 与 `.venv`；或把 `mineruShot.startMode` 设为 `never` 后先手动打开工作站。

**剪贴板里没有图片**：先截图（Win+Shift+S / QQ 截图）再按 `Ctrl+Alt+V`；剪贴板里是文字或文件路径时服务端会报 400。

**TeX 未生成**：多为未安装 pandoc，或 pandoc 不在 PATH / 默认路径。安装后重启工作站即可；Markdown 仍会正常输出。

**长图生成失败**：检查 xelatex 与 pdftoppm 是否可用（MiKTeX / TeX Live）。失败只影响图片，不影响 MD/TeX。

**改了 TeX，旧图还在**：保存 TeX 后旧图会自动作废；在图片页点「生成图片」重新编译。

**插入编辑器没反应**：面板打开时焦点可能不在文本编辑器上；点一下目标编辑器再回到面板点「插入编辑器」，或先用「新文档」打开结果再复制。

## 开发与测试

```bat
REM 语法检查
node --check extension.js
node --check shot-panel.js
node --check workstation-client.js

REM 全链路烟测（会真实调用 MinerU + pandoc + xelatex，首次约 30~90 秒）
node test/e2e-client.js
```

烟测默认使用仓库里的 `tmp/e2e/clipboard-backup.png`（含中文与公式的截图），也可传入其他图片路径。测试结束会删除自己创建的记录。

文件分工：

- `extension.js`：命令、进度、服务就绪、插入编辑器
- `shot-panel.js`：结果面板（Webview）与主进程消息
- `workstation-client.js`：纯 Node HTTP 客户端（可脱离 VSCode 测试）
- `media/`：面板 HTML / CSS / 前端脚本

## 工作站接口

本插件只调用截图相关接口（实现见仓库 `app/routes/shots.py`）：

```
POST /api/shots                     multipart: file + render_image
POST /api/shots/clipboard           { render_image }  → 读服务端系统剪贴板
GET  /api/shots?limit=50
GET  /api/shots/{id}                { shot, md, tex, image }
POST /api/shots/{id}/save           { lang: md|tex, content }
POST /api/shots/{id}/tex-image      编译长图
POST /api/shots/{id}/tex-image/copy 长图写入系统剪贴板
GET  /api/shots/{id}/image          原始截图
GET  /api/shots/{id}/tex-image      长图
POST /api/shots/{id}/delete
POST /api/tasks/{id}/cancel|retry   取消 / 重试（复用任务队列）
```

## License

MIT（与主仓库一致）。
