# Windows MCP Personal

## v0.8.0 · r10

- Excel 粘贴支持核对原值、公式原文及计算结果。识别尺寸提示和明确拒绝，派发后只复核，不重放。
- 协作模式采用每次干预独立的等待预算，保留可视虚拟鼠标、实体 Esc 急停和 3、15、8 秒机制。
- 整窗截图排除提示层，窗口树、同帧及可选视觉缓存按会话隔离。安装包包含视觉向导，不包含凭据。
- 升级时重新导出客户端配置，重启服务。连续切窗后若应用停留在系统菜单中，请先核对焦点。

Excel can verify the previous value, formula text and calculated result. After dispatch, the service only checks the result. Shared control keeps a separate wait budget per intervention and a physical Esc stop. Full-window capture excludes overlays. Vision and frame caches are isolated by session. Export fresh client settings and restart after upgrading. Check focus if repeated Alt+Tab leaves a system menu active.

## Windows-MCP Custom history

## 1.0.0 · 首个独立发行版

[首版下载](https://github.com/MythrynOS/windows-mcp-custom/releases/download/custom-v1.0.0/Windows-MCP-Custom.zip) · [最新发行版](https://github.com/MythrynOS/windows-mcp-custom/releases/latest)

- 基于 CursorTouch/Windows-MCP 的 0.9.1 代码线，保留原作者署名和 MIT 许可。
- 新增 WindowState 与 Batch。支持增量状态、控件编号、窗口匹配、UIA 和系统 OCR、局部截图、步骤配方、焦点校验及 Esc 急停。
- 支持 DSH、通用 JSON、VS Code 和 Codex 的本机 stdio 配置导出，管理员模式由使用者主动选择。
- 提供 Install.cmd、AI 安装入口、版本信息与独立 SHA-256 校验文件。

下载包包含源码和安装脚本。Python、依赖包、uv、PowerShell 7 及可选的 gsudo 均不随包分发。
