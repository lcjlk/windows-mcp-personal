# Windows MCP Personal

让支持 MCP 的 Windows 客户端查看窗口、识别中文控件，并按需执行桌面操作。个人发行版 **0.1.0**，基于 [Windows-MCP](https://github.com/CursorTouch/Windows-MCP) 和 [Windows-MCP Custom](https://github.com/MythrynOS/windows-mcp-custom)。保留原作者及贡献者的 [MIT 许可](LICENSE.md) 和[来源记录](NOTICE.md)。

## 第一次使用

需要 Windows x64、[PowerShell 7](https://aka.ms/powershell) 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。解压到固定目录，在此目录打开终端。首次运行会联网下载 Python 和锁定的依赖。建议先试观察模式。

~~~powershell
.\Install.cmd --observe --check
~~~

自检通过后，终端会列出工具和导出目录。将其中一份配置合并到客户端并重启连接。Codex 用 codex.toml，VS Code 用 vscode.mcp.json，Cursor 和 Claude Desktop 用 mcp.json。DSH 使用 dsh.cordis.patch.yml，保留原有授权限制。脚本不写入客户端。更换目录或模式后重新导出并替换旧条目。

在客户端试试“只调用 WindowState 读取前台窗口，列出可见的按钮，不要截图”。窗口内容可能包含敏感信息，使用前请关闭不希望模型看到的窗口。

| 运行命令 | 可用能力 |
| --- | --- |
| Install.cmd --observe --check | 查看窗口和显示器。WindowState 仍能读取文字、截取窗口。 |
| Install.cmd --check | 当前权限，增加 Batch、点击、输入、截图、等待等操作。双击安装默认使用此模式，省略自检。 |
| Install.cmd --admin | 显式选择管理员模式，连接时通过 gsudo 请求授权。只给可信客户端使用。 |

所有模式均保留 ControlStatus。观察模式限制工具列表，不提供系统隔离。标准模式仍能借助键鼠操作其他应用。如果终端本身已提权，子进程会继承权限。管理员模式可能下载经校验的 gsudo，不支持 --check。自检使用本机 stdio 连接核对工具列表，不操作桌面。配置默认关闭匿名遥测。直接运行原生 serve 命令不套用以上限制。

## 三个版本有什么区别

| 项目 | 原版 0.9.1 | Custom 1.0.1 | Personal 0.1.0 |
| --- | --- | --- | --- |
| 核心工具 | 通用桌面、文件、进程和系统工具 | 增加 WindowState 和 Batch，支持窗口增量、本地 OCR、连续操作 | 保留 Custom 能力，提供观察和操作两套工具清单 |
| 启动 | 原生 CLI 可筛选工具 | 默认请求管理员权限，可选普通模式 | 默认当前权限，管理员需明确指定 |
| 配置 | 通用 MCP 服务 | 导出四种格式，旧入口还能写客户端 | 只导出，支持握手自检，独立名称 windows-mcp-personal |
| 窗口缓存 | 无此扩展 | 按句柄持续保存 | 最多保存最近更新的 32 个窗口，淘汰后再读返回完整控件表 |

通过 Git 核对的[原版基线](https://github.com/CursorTouch/Windows-MCP/tree/b4733e65edf49b401cb3dd507e6a8ef1daa4284d)是 [Custom 基线](https://github.com/MythrynOS/windows-mcp-custom/tree/d2f114cd810e6c19d8920141ce6f234263d999df)的祖先。Custom 多 16 个提交，src 和 tests 合计改动 22 个文件，新增 3925 行、删除 8 行。该比较只适用于这两个提交。

## 操作提示

先用 WindowState 确认标题和控件，再用 Batch 操作。窗口变化、索引失效时重新读取。收到 ESC_ABORT 立即停止，避免自动重试。开始菜单和任务栏可能忽略模拟拖拽。Drag is not supported on XAML shell surfaces such as Start menu tiles and pinned taskbar buttons.

更多信息见[本机设置与发布](custom/README.md)和[操作示例](custom/skill/windows-desktop-fast/SKILL.md)。
