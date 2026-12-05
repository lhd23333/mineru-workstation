# MinerU 文件工作站（MinerU Workstation）

> 把 PDF 变成真正可读的电子书 —— 基于本地 MinerU 的文档转换工作台。
> 拖入 PDF，产出电纸书可读的 **EPUB / Markdown / TeX / 重排版**。

**开发状态：M1 核心闭环可用**（拖入 PDF → 队列解析 → 实时进度 → 预览/下载），并新增**电子书 TeX 重排**（整体/逐页成书 PDF + 自定义封面 + 目录单/双栏）、**EPUB → TeX/PDF 转换**（上传 .epub 自动识别、LaTeX 直排并编译成书）、**缩印**（横板课件 → A4 每面 2/4/6 页、行优先，省纸打印）、**HTML 阅读站 / 分章 Markdown**（分章阅读 + 侧栏目录，复制还原 Markdown）与**截图转代码**（Ctrl+V 或右键贴图 → Markdown + LaTeX 片段，原图对照、历史回看、代码可直接编辑保存，输出按个人排版习惯整理；右上角开关可让每次解析完成后自动把整段 TeX 编译成长图〔后台进行，MD/TeX 先显示，图片完成后自动出现〕，在「图片」标签里预览 / 复制 / 下载 PNG）。规划与设计见 `docs/`。

---

## 为什么需要它

直接把 PDF 丢给 Calibre 转 EPUB，质量是灾难性的 —— PDF 是排版格式，不是结构格式。正确的链路是：

```
PDF ──(MinerU 解析，保留结构/公式/表格)──▶ Markdown ──(Pandoc 等)──▶ EPUB / TeX / 重排 PDF
```

市面上每个环节的工具都存在（MinerU 解析、Pandoc 转换、Calibre 管理、k2pdfopt 重排），但**串成一条自动化流水线、面向电纸书阅读场景**的工具是空白。本项目就是这条流水线：

- **本地优先**：全程离线，数据不出本机；MinerU 跑在你自己的 GPU 上
- **电纸书友好**：EPUB 目录生成、公式保真、6-7 寸重排与 10 寸大屏规格预留
- **可编排**：任务队列 + 可排序步骤卡片，批量处理整个文件夹
- **监控到位**：MinerU 服务一键启停、GPU 显存、任务历史（解决"服务不常驻、重启要手动 start"的日常痛点）

## 功能路线

| 阶段 | 内容 | 状态 |
|---|---|---|
| M1 | 转换工作台：拖入文件 → 选档位 → 队列执行 → 实时进度 → 结果预览/下载 | ✅ 可用 |
| TeX 重排 | 上传 PDF → 电子书 TeX 重排（整体 / 逐页，默认整体）+ 目录栏数（单栏 / 双栏）+ 自定义封面（书名 / 作者 / 封面图）→ 成书 PDF | ✅ 可用（依赖 [scan2tex-tools](https://github.com/lhd23333/scan2tex-tools) 工具链） |
| EPUB 转换 | 上传 .epub → 自动识别并锁定输出模式（书名 / 作者可覆盖元数据，留空用 EPUB 自带；自带封面自动使用）→ LaTeX 直排成书 PDF + TeX 源码 | ✅ 可用（依赖 [scan2tex-tools](https://github.com/lhd23333/scan2tex-tools) 工具链） |
| 缩印 | 上传横板 PDF 课件 → 缩印为 A4 竖版（行优先、等比居中、内容不旋转，等高网格版式）→ 单 PDF，秒级完成；每面页数可选 2（1 列 × 2 行）/ 4（2×2）/ 6（2×3，默认）；可选「黑框」（每格描细黑线，默认不加） | ✅ 可用（依赖 [scan2tex-tools](https://github.com/lhd23333/scan2tex-tools) 工具链） |
| 阅读站 / 分章 Markdown | 上传 PDF → MinerU 解析 → 阅读友好版 Markdown → 分章静态阅读站（HTML，侧栏目录、公式/正文可复制还原为 Markdown）或分章 md（`00-目录` + 每章一页，MarkText 打开文件夹阅读）→ zip 下载；由 VSCode 插件「电子书重排」右键触发（工作站界面暂未提供入口） | ✅ 可用（依赖 [scan2tex-tools](https://github.com/lhd23333/scan2tex-tools) 工具链 + pandoc） |
| 截图转代码 | 在左侧粘贴框 Ctrl+V 贴图，或在页面任意处右键直接粘贴本机剪贴板截图（PNG / JPG / WebP，≤30 MB）→ 后台识别 → 右侧查看并直接编辑 Markdown 与 LaTeX 片段（原生文本编辑，Ctrl+S 保存）；原图与代码同屏，历史可回看 / 重试 / 删除；输出按习惯整理（行内公式统一 `\displaystyle`、微分 d 统一 `\mathrm{d}`）。**工具栏右上角「编译图片」开关**：开启后每次解析完成先把 Markdown / TeX 交给你看，图片在后台单独编译（状态显示「图片编译中」），完成后「图片」标签自动出现长图（多页自动竖向拼接、裁掉页边空白），可预览 / 复制图片 / 下载 PNG；编译失败只在图片标签里提示，不影响转换结果。开关关闭时可在图片标签里手动「生成图片」，改过 TeX 后点「重新生成」 | ✅ 可用（依赖 MinerU 服务；TeX 片段需 pandoc；编译图片需 xelatex + pdftoppm〔MiKTeX 自带〕；右键粘贴与复制图片仅 Windows，需 Pillow〔已随 requirements 安装〕） |
| M2 | 监控面板：MinerU 服务启停、GPU 显存、任务历史统计 | 规划 |
| M3 | 输出链路：md→EPUB（目录/公式/图片）、md→TeX、扫描书→EPUB、k2pdfopt 重排 | 规划 |
| M4 | 流水线与批量：步骤卡片管线、文件夹批量、监视目录 | 规划 |

## 依赖

- 核心：本地部署的 [MinerU](https://github.com/opendatalab/MinerU) 4.x（含本地 doclib 服务）
- TeX 重排 / EPUB 转换 / 缩印（可选）：xelatex（MiKTeX / TeX Live，TeX 与 EPUB 编译用）+ [scan2tex-tools](https://github.com/lhd23333/scan2tex-tools) 工具链仓库（工具脚本与自带 `.venv`；作者本机开发仓为「影印书处理」，接口一致）；未配置时提交会给出可操作报错（路径见环境变量表）
- 截图转代码（可选）：[pandoc](https://pandoc.org/) —— 生成 LaTeX 片段；未安装时只输出 Markdown，任务不会失败。**TeX 编译为长图**复用 TeX 重排的 xelatex，另加 MiKTeX 自带的 `pdftoppm`（PDF → PNG）与 Pillow（裁白边/拼接，已在 requirements 中）；缺少时只提示「未生成图片」，任务仍算完成。右键粘贴与复制图片由服务端读写本机系统剪贴板，目前仅 Windows 支持。阅读站生成同样依赖 pandoc（Markdown → 章节 HTML）
- M3 起可选外部工具：Pandoc、Calibre（`ebook-convert`）、k2pdfopt、[pdf-craft](https://github.com/oomol-lab/pdf-craft)

## 快速开始

> 运行形态（原型阶段）：**源码直跑，无构建步骤** —— 双击 `启动.cmd` / 桌面快捷方式，打开的是**独立桌面窗口**（pywebview + 系统 WebView2，无浏览器介入），永远运行本目录最新代码（改完 Python 重启即生效）。启动命令窗口一闪即退属正常（应用转入后台运行）；若启动失败会**弹出错误提示框**，明细见 `data/desktop.log`。应用已在运行时重复双击不会重复启动，只会唤起已有窗口。

### 前置条件

- Python 3.10+
- 本机已部署 [MinerU](https://github.com/opendatalab/MinerU) 4.x（提供 `mineru` 命令与本地 doclib 服务）

### 安装与启动（Windows）

1. 双击 `安装.cmd`：创建独立 `.venv`、安装依赖（含桌面窗口）、下载前端资源、创建桌面快捷方式
2. 双击桌面「MinerU 文件工作站」或 `启动.cmd`：独立应用窗口打开（不需要浏览器）
3. MinerU 服务无需手动预热：提交任意解析任务时若服务未运行，工作站会**自动静默拉起**（隐藏窗口，首次约 10 秒）；工具栏右侧的「启动服务 / 停止服务」仍可用于手动管理
4. 拖入 PDF → 选解析档位 → 提交 → 完成后预览或下载 Markdown
   （「输出」选「电子书 TeX 重排」可产出成书 PDF：整体重排 = 单本成书；逐页重排 = 每页 LaTeX 片段 + 组装 PDF；可自定义书名/作者/封面图/目录栏数〔单栏 = 每行一条；双栏 = 标题跨栏、条目两栏，更紧凑〕）
5. 拖入 .epub → 输出模式自动切换为「EPUB → TeX/PDF」（书名 / 作者可选，留空用 EPUB 自带元数据）→ 提交 → 完成后预览 PDF、下载 PDF 或 TeX 源码
6. 拖入横板课件 PDF → 输出选「缩印（横板课件）」→ 选项条选每面页数（2 / 4 / 6）→ 提交 → 秒级完成，产物 `<原名>_nupN.pdf`（A4 竖版、行优先、等高网格、内容不旋转，可直接打印）；「缩印 · 加黑框」档给每格描细黑线便于裁剪（产物 `_nupN_黑框.pdf`）
7. 工具栏切到「截图转代码」→ Ctrl+V 贴入截图，或在页面任意处右键（服务端读取本机剪贴板；右键菜单会被替换成粘贴操作）→ 后台自动识别；右侧默认显示 Markdown，切「TeX」看 LaTeX 片段；代码区可直接编辑（输入 / 选择 / 撤销 / Tab 缩进两空格），改完 Ctrl+S 或点「保存」写回结果文件，「还原」放弃当前语言的修改；切换 MD/TeX 或历史记录时未保存草稿保留（仅内存，刷新页面丢失）；MD 与 TeX 各自独立保存，编辑 MD 不会自动重生成 TeX；点击左侧原图可放大（滚轮缩放、拖拽平移、双击复位、Esc 关闭）；历史记录可重试或删除
8. 需要图片版公式/段落时：打开工具栏右上角「编译图片」开关（状态记在本机），之后每次截图解析完成会先显示 Markdown / TeX，图片在后台编译（多页竖向拼接、裁掉页边空白，约 2~5 秒），状态显示「图片编译中」，完成后切到「图片」标签即可预览（无需手动刷新），点「复制图片」写入系统剪贴板（可直接粘贴到 Word / Obsidian / PPT），「下载 PNG」保存文件。开关关闭时也可在图片标签里手动「生成图片」；修改并保存 TeX 后旧图会作废，点「重新生成」即可

> **解析档位默认用 `standard`，不要用 `flash`。** 2026-10-26 实测（511 页扫描教材前 50 页）：`flash` 约 0.8 s/页，但**所有公式都被裁成图片**（`![Formula block]`），行内符号也有识别错（`≡`→`=`），代码块行号混入、`endl`→`end|`；`standard` 约 19 s/页，公式转成可渲染的 LaTeX（32 块 + 165 处行内），代码块干净。需要公式可复制、可渲染（成书 / 阅读站 / 分章 md）时必须用 `standard`。`advanced` 质量更高但更慢，未实测。
> 同一文件会命中 MinerU 哈希缓存：换档位重试不会重复解析已完成的页段。

### VSCode 插件：截图转代码

除工作站内的截图页外，仓库里的 `vscode-extension/` 还提供同名 VSCode 扩展，把同一套截图识别能力搬进编辑器：

- `Ctrl+Alt+V`（macOS `Cmd+Alt+V`）读取系统剪贴板截图；也可在资源管理器右键 PNG / JPG / WebP
- 结果面板是普通编辑器标签页：可拖到任意编辑器组、拖成独立窗口，或点面板里的「新窗口」
- Markdown / TeX 可直接编辑、`Ctrl+S` 保存；「插入编辑器」写进当前光标
- 面板左侧可直接勾选「编译图片」：开启后新截图自动生成长图，关闭时在图片页手动生成
- 图片页可生成 TeX 长图、复制到系统剪贴板、下载 PNG
- 工作站未运行时自动拉起 headless 服务（端口 8801），优先复用已打开的桌面窗口（8802）

安装与配置见 [`vscode-extension/README.md`](vscode-extension/README.md)。快速安装：

```bat
cd vscode-extension
npx --yes @vscode/vsce package --allow-missing-repository
code --install-extension mineru-shot-1.0.0.vsix
```

### 其他平台 / 手动安装

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-desktop.txt   # Windows: .venv\Scripts\pip
.venv/bin/python tools/fetch_vendor.py              # 下载 marked / KaTeX，需要网络
.venv/bin/python desktop.py                         # 桌面窗口（Linux 需要系统 GTK/Qt 依赖）
```

纯浏览器 / 无界面服务模式（开发调试用，固定端口 8801）：

```bash
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m app.main    # 浏览器访问 http://127.0.0.1:8801
```

### 环境变量（可选）

| 变量 | 默认 | 说明 |
|---|---|---|
| `WORKSTATION_PORT` | `8801` | 服务/浏览器模式端口（`python -m app.main`） |
| `WORKSTATION_DESKTOP_PORT` | `8802` | 桌面窗口模式端口（固定端口，前端偏好按来源保存） |
| `WORKSTATION_HOST` | `127.0.0.1` | 监听地址（默认仅本机可访问） |
| `WORKSTATION_MINERU_URL` | `http://127.0.0.1:15980/api/v1` | MinerU doclib 服务地址 |
| `WORKSTATION_MINERU_EXE` | 自动探测 | `mineru` 可执行文件路径（一键启停用） |
| `WORKSTATION_MINERU_TIER` | `standard` | 默认解析档位 |
| `WORKSTATION_DATA_DIR` | `./data` | 数据库目录 |
| `WORKSTATION_WORKSPACE_DIR` | `./workspace` | 工作区（上传文件与产物） |
| `WORKSTATION_SCAN2TEX_DIR` | 自动探测（本机默认路径） | 工具链仓库根目录（[scan2tex-tools](https://github.com/lhd23333/scan2tex-tools) / 本机「影印书处理」仓），TeX 重排 / EPUB 转换 / 缩印用 |
| `WORKSTATION_XELATEX` | 自动探测 | `xelatex` 可执行文件路径（TeX 重排 / EPUB 转换编译 / 截图 TeX 出图用） |
| `WORKSTATION_PDFTOPPM` | 自动探测（xelatex 同目录） | `pdftoppm` 可执行文件路径（截图 TeX 出图：PDF → PNG） |
| `WORKSTATION_PANDOC` | 自动探测 | `pandoc` 可执行文件路径（截图转代码生成 LaTeX 片段；缺失时只输出 Markdown） |

### 测试 / 冒烟

```bash
.venv/Scripts/python -m pytest -q                      # 单元测试
.venv/Scripts/python tools/e2e_smoke.py 某文件.pdf standard   # 端到端冒烟：Markdown 解析（需服务已启动）
.venv/Scripts/python tools/e2e_tex_reflow.py 某文件.pdf        # 端到端冒烟：TeX 重排（需服务已启动）
.venv/Scripts/python tools/e2e_tex_reflow.py --epub 某书.epub  # 端到端冒烟：EPUB 转换
.venv/Scripts/python tools/e2e_nup.py 某课件.pdf --per-sheet 4  # 端到端冒烟：缩印（秒级，无需 MinerU 服务）
.venv/Scripts/python tools/e2e_shot.py 某截图.png              # 端到端冒烟：截图转代码（需服务已启动）
```

## 技术栈

- 后端：Python 3.12 · FastAPI · Jinja2 · SQLite（单机零运维）
- 桌面壳：pywebview + 系统 WebView2（不捆绑 Chromium；桌面壳只负责窗口与进程生命周期）
- 前端：原生 JS（零构建）· 单一样式表（`@layer` 分层 + 设计令牌）· 短轮询任务面板
- 交互与桌面化范式参考自作者的 [QuizForge](https://github.com/lhd23333/QuizForge) 项目

## License

[MIT](LICENSE)
