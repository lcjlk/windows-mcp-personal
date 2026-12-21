# Windows MCP Personal

让支持 MCP 的 Windows 客户端查看窗口、识别中文控件，并按需执行桌面操作。个人发行版 **0.5.0**，基于 [Windows-MCP](https://github.com/CursorTouch/Windows-MCP) 和 [Windows-MCP Custom](https://github.com/MythrynOS/windows-mcp-custom)。保留原作者及贡献者的 [MIT 许可](LICENSE.md) 和[来源记录](NOTICE.md)。

[下载最新正式版本](https://github.com/lcjlk/windows-mcp-personal/releases/latest) · [自动测试与发布](https://github.com/lcjlk/windows-mcp-personal/actions/workflows/release.yml) · [发布说明](custom/README.md)

## 作者与项目来源

这是由 [lcjlk](https://github.com/lcjlk) 维护的非官方个人分支。感谢以下作者和贡献者。

| 来源 | 作者或维护者 | 主要贡献 |
| --- | --- | --- |
| [Windows-MCP 0.9.1](https://github.com/CursorTouch/Windows-MCP/tree/b4733e65edf49b401cb3dd507e6a8ef1daa4284d) | **Jeomon George** 和上游贡献者 | Windows 桌面操作、控件树和 MCP 服务 |
| [Windows-MCP Custom 1.0.1](https://github.com/MythrynOS/windows-mcp-custom/tree/d2f114cd810e6c19d8920141ce6f234263d999df) | **[MythrynOS](https://github.com/MythrynOS)** 和增强版贡献者 | WindowState、Batch、本地 OCR、操作配方与多客户端配置 |
| [Python-UIAutomation-for-Windows](https://github.com/yinkaisheng/Python-UIAutomation-for-Windows) | **yinkaisheng** 和贡献者 | 项目内随附的 UI Automation 组件 |

个人版加入精简回执、桌面进度窗、虚拟指针、失焦恢复与延迟返回。本分支独立发布和维护。问题请提交到[本仓库](https://github.com/lcjlk/windows-mcp-personal/issues)。

项目保留 [MIT 许可及版权声明](LICENSE.md)。随附的 UI Automation 组件适用 [Apache 2.0](LICENSES/Apache-2.0.txt)。详见[来源及修改记录](NOTICE.md)。本项目与文中提及的 AI 客户端厂商无官方关联。

**使用提醒**　桌面服务可以读取窗口、截屏及操作真实应用。仅连接可信的本机客户端。建议先使用观察模式，避免将客户端配置、截图和日志提交到 GitHub。参见[安全说明](SECURITY.md)。

## 0.5.0 超时最小化和延迟返回

使用虚拟指针时，建议把操作放入 Batch 并用 window 指定唯一的目标标题。MCP 在执行下一步前发现窗口失焦时暂停，顶部显示剩余时间。每 3 秒检查一次，单批累计最多等待 15 秒。等待在本机执行，不需要模型轮询。

- 最近 3 秒没有鼠标或键盘输入、鼠标键和常用修饰键均已松开时，才请求 Windows 恢复前台。Windows 的最后输入时间也可能受自动化按键影响。
- 继续前核对原窗口句柄、进程、标题、位置和权限。关闭、最小化、歧义或窗口变化会停止。只继续尚未执行的步骤，不重放已经发出的输入。单个工具、步骤执行中途的失败及结果不明的操作不自动重试。
- 按 Esc 或取消任务可以停止等待。超时返回 FOCUS_TIMEOUT，剩余动作不再执行，也不会稍后唤醒。
- 默认在批次完成或超时后返回调用客户端。连续多个批次时，中间批次用 return_to_client=false，最后一批用默认值。MCP 无法读取聊天中的完整任务计划。
- 失焦累计达 15 秒时，终止本批并请求最小化原任务窗口，不关闭文件。若原窗口已被替换、已变更、重新处于前台或是客户端本身，会跳过最小化。超时视为任务终止，即使该批是中间批次也会尝试返回，除非设置了 off。
- 超时后如果你还在操作，返回 RETURN_PENDING。后台只保留原客户端标识，检测到连续 3 秒没有键鼠输入后请求返回，不重放任务。无需模型轮询。按 Esc、手动返回、启动新的桌面操作或结束本地服务会取消待返回请求。
- 正常完成时用户仍忙，或 Windows 拒绝切换时，只请求闪烁客户端任务栏按钮。未找到唯一客户端或窗口已变化时返回 RETURN_SKIPPED。不会通过移动鼠标、模拟 Alt 或切换浏览器标签页强制激活应用。

### 客户端选择

默认 WINDOWS_MCP_CLIENT 为 auto，优先查找启动 MCP 的父进程窗口，再参考客户端名称和开始时的前台窗口。可在本机配置中指定 chatgpt、codex、deepseek-harness、gemini、claude、cursor、vscode、antigravity 或 off。off 关闭返回功能。已开启 0.3.0 虚拟模式的用户更新源码并重连即可使用默认策略。

导出器增加 chatgpt.mcp.json、deepseek-harness.mcp.json 和 gemini.mcp.json 三份本地 stdio 配置示例。仅供支持相应格式的本机宿主使用。浏览器或 PWA 只在可见窗口标题能匹配当前 AI 页面时识别。配置文件并不会为网页添加本地 MCP 支持。DSH 的 YAML 片段默认选择 DeepSeek Harness。

## 0.3.0 虚拟指针

个人版导出的配置默认启用虚拟指针。升级时重新导出并替换原有配置，或在服务的 env 中增加 WINDOWS_MCP_POINTER = "virtual"，然后重新连接。旧实例继续使用启动时的配置。直接运行上游 serve 命令时需要显式设置该变量。

- 你的物理鼠标照常使用。MCP 在目标附近短暂显示青绿色 AI 标记，标记允许鼠标穿透。关闭进度窗会同时隐藏标记，指针隔离仍然有效。
- Move 只标记位置。单击、滚动和填值通过 Windows UI Automation 操作支持相应接口的前台控件。滚动省略坐标时使用上次虚拟位置，不读取物理鼠标位置。
- 拖拽、真实悬停、右键、中键、连击和管理员物理指针通道在此模式下不可用。遇到不支持的控件，请使用应用提供的键盘导航或请用户处理。不要自动切回系统鼠标或重复提交结果不明确的操作。
- 两个指针仍共用一个桌面、前台焦点、键盘和剪贴板。用 Batch 的 window 参数绑定目标，切换窗口后重新观察。检测到用户按住鼠标键时会拒绝新的指针操作。不能保证两个人同时编辑同一控件时互不影响。
- 仅在你愿意共享真实鼠标时，将 WINDOWS_MCP_POINTER 设为 "system" 并重连。不要同时运行旧版和新版操作同一个桌面。

## 0.2.0 顶部进度和精简回执

默认导出的配置开启这两项功能。升级用户请重新导出并替换旧的客户端条目，然后重启连接。仅更新代码不会给旧配置添加开关。

- **桌面进度**　调用本服务时，在主屏工作区顶部显示当前动作。单次操作显示活动条，Batch 按已成功执行的顶层步骤计数，条件分支和循环显示当前子动作。结束后约 2.5 秒收起，暂停、中止或异常保留约 5 秒。进度表示本次调用，无法获知其他工具或整个对话的计划。
- **不打扰输入**　悬浮窗不主动获取焦点，允许点击穿透。它只接收预设动作名称、计数和状态，不展示输入值或窗口标题。Windows 上请求从截图中排除进度窗，第三方捕获方式可能有差异。进度窗只用于显示，不提供接管按钮。执行 Batch 时可按 Esc 急停。
- **减少上下文**　保留工具列表、窗口控件编号、坐标、状态和图像设置。连续同类控件共用一行类型和能力标记。成功批次省略重复的基础操作回执和计时，保留定位、读取、跳过和异常信息。需要逐步排查时关闭精简模式。

### 本地测量

按 o200k_base 对以下纯文本分段统计。使用默认简体中文配置，不含工具 schema、协议封装、图片或模型思考。差异不能直接换算成一次任务的总费用。

| 测量项 | 原输出 token | 精简后 token |
| --- | ---: | ---: |
| 服务端操作说明 | 373 | 119 |
| 连续执行 10 次 0.25 秒等待的成功回执 | 118 | 7 |
| 60 个连续 Button 控件的模拟数据行 | 960 | 727 |

要单独关闭功能，在 custom/settings.local.json 合并下列设置（1 开启，0 关闭），重新导出并重连。也可以直接修改对应客户端条目的 env。

~~~json
{"env":{"WINDOWS_MCP_COMPACT":"0","WINDOWS_MCP_PROGRESS":"0"}}
~~~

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

| 项目 | 原版 0.9.1 | Custom 1.0.1 | Personal 0.5.0 |
| --- | --- | --- | --- |
| 核心工具 | 通用桌面、文件、进程和系统工具 | 增加 WindowState 和 Batch，支持窗口增量、本地 OCR、连续操作 | 保留 Custom 能力，提供观察和操作两套工具清单 |
| 启动 | 原生 CLI 可筛选工具 | 默认请求管理员权限，可选普通模式 | 默认当前权限，管理员需明确指定 |
| 配置 | 通用 MCP 服务 | 导出四种格式，旧入口还能写客户端 | 只导出，支持握手自检，独立名称 windows-mcp-personal |
| 窗口缓存 | 无此扩展 | 按句柄持续保存 | 最多保存最近更新的 32 个窗口，淘汰后再读返回完整控件表 |

通过 Git 核对的[原版基线](https://github.com/CursorTouch/Windows-MCP/tree/b4733e65edf49b401cb3dd507e6a8ef1daa4284d)是 [Custom 基线](https://github.com/MythrynOS/windows-mcp-custom/tree/d2f114cd810e6c19d8920141ce6f234263d999df)的祖先。Custom 多 16 个提交，src 和 tests 合计改动 22 个文件，新增 3925 行、删除 8 行。该比较只适用于这两个提交。

## 操作提示

先用 WindowState 确认标题和控件，再用 Batch 操作。窗口变化、索引失效时重新读取。收到 ESC_ABORT 立即停止，避免自动重试。开始菜单和任务栏可能忽略模拟拖拽。Drag is not supported on XAML shell surfaces such as Start menu tiles and pinned taskbar buttons.

更多信息见[本机设置与发布](custom/README.md)和[操作示例](custom/skill/windows-desktop-fast/SKILL.md)。
