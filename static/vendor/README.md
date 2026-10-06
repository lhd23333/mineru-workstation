# 第三方前端资源（vendor）

由 `tools/fetch_vendor.py` 从 jsDelivr CDN 下载。随仓库分发以保证克隆后离线可用。

| 文件 | 来源 | 许可证 |
|---|---|---|
| `marked.min.js` | [marked](https://github.com/markedjs/marked)（Markdown 渲染） | MIT |
| `katex/*` | [KaTeX](https://github.com/KaTeX/KaTeX) 0.16.21（含 `fonts/` 下的 SIL OFL 字体） | MIT / 字体 SIL OFL 1.1 |

升级版本：修改 `tools/fetch_vendor.py` 中的版本号后重跑该脚本。
