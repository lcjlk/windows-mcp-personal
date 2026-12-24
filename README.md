# Windows MCP Personal

[简体中文](#zh) · [English](#en) · [Download ZIP](https://github.com/lcjlk/windows-mcp-personal/releases/latest/download/Windows-MCP-Personal.zip) · [Releases](https://github.com/lcjlk/windows-mcp-personal/releases/latest) · [CI](https://github.com/lcjlk/windows-mcp-personal/actions/workflows/release.yml)

**v0.8.0 · Excel 粘贴回读、协作恢复与整窗视觉**

**Verified Excel pastes, cooperative focus recovery and full-window vision**

Codex · DeepSeek Harness · VS Code · Antigravity

Windows x64 · Local MCP over stdio

<a id="zh"></a>

## 简体中文

让 AI 在 Windows 上查看控件、填写表单、操作应用。**默认不移动你的鼠标**，屏幕顶部显示当前动作和批次进度。切到别的窗口时，绑定目标的批次会在下一步前暂停。精简回执默认开启。

[本次更新](#new-zh) · [版本对比](#compare-zh) · [安装](#install-zh) · [接入客户端](#clients-zh) · [实测与排错](#test-zh) · [署名与许可](#credits)

<a id="new-zh"></a>

### v0.8.0 更新与实测

本版基于 r10。升级后重新导出并替换客户端配置，重启 MCP 服务。在新会话中调用 `ControlStatus(details=true)`，核对 `build=coop-3.15.8-r10`、`cooperative=true`、`pointer_mode=virtual` 和 `capture_policy=explicit_full_window_only`。个人版发行号见 `VERSION`，Python 包沿用上游版本号。

| 场景 | 如何使用 | 单机测试结果 |
|---|---|---|
| Excel 粘贴 | 用 `expected_sheet`、`expected_cell` 和 `expected_before` 指定起点。核对原文用 `strict_formulas=true`，核对计算结果用 `expected_results` | 100 次双格粘贴全部回读，每 10 次平均 1.394 秒。40 个公式的原文和结果均匹配，含 10 次同结果替换 |
| 图表和同名窗口 | 用 `exit_chart` 退出图表焦点，用 `hwnd:编号` 区分同名窗口 | 6 张图表完成 30 次关联改写。两个同名测试窗之间 20 次切换加 20 次按键平均 1.064 秒 |
| 协作操作 | 移动鼠标不会退出控制。点击、滚轮、按键后等待静默。实体 Esc 急停 | 6 轮切窗后，最后一次共享输入至恢复为 3.001～3.025 秒。持续干预 15 秒停止当前批次，两个空闲返回样本为 8.010 和 8.007 秒 |
| 精简回执 | 连续动作合并进 `Batch`，重复读取用 `WindowState(diff=true)`，详情用 `details=true` | 对比 r9，10 次双格粘贴的合并回执从 61 降至 45 字节。仅比较响应文本，整轮用量取决于请求和诊断内容 |

**粘贴边界**　公式栏只能给当前活动起点提供原文。收到 `DISPATCHED_ONCE` 时先核对现场，禁止自动重放。Excel 明确拒绝和选区大小提示分别保留为 `EXCEL_PASTE_REJECTED` 和 `EXCEL_PASTE_PROMPT`。已知限制包括其他程序竞争剪贴板、公式栏隐藏和连续 Alt+Tab 后窗口仍处于系统菜单模式。见[协作与回读](COOPERATIVE.md)。

**可选视觉**　安装后运行 `Setup-Vision.cmd` 配置魔搭等服务，凭据保存在本机用户目录的 `.windows-mcp/vision.toml`。未配置时仍可使用桌面功能。只有用户授权发送指定窗口时才给 `Screenshot` 传入窗口句柄、精确的 `vision_title` 和 `vision_query`。服务商会收到完整窗口图像和问题。发送前关闭敏感信息，模型回答仅用于核对。

#### v0.7.0 历史实测

单个客户端即可使用以下功能。多个客户端共用安装时，仍按顺序操作桌面。升级后重启各客户端的 MCP 服务，在新会话中检查 `WindowState` 是否提供可选参数 `query`。

| 改进 | 如何使用 | 本机实测 |
| --- | --- | --- |
| **减少 Token 消耗** | 默认精简工具说明和成功回执。已知控件名称时用 `WindowState(query="Grid")` 筛选，连续操作合并为 `Batch`。 | 同一 Excel 窗口，返回 67 项用 1,164 Token，只返回 Grid 用 55，再读无变化用 15。 |
| **提高点击准确度** | 优先用最新的控件编号和 `rev` 执行 `click_idx`。虚拟指针在原窗口内重新核对移动过的控件。无法确认身份时停止，文字重名时可指定匹配序号。 | Excel 在工作表缩放 100% 时，16 次网格坐标点击和 4 次按编号切换工作表均命中。另测原生按钮互换位置后仍点中原目标，未指定序号的同名按钮均未触发。 |
| **任务结束自动返回** | 最后一批保留默认返回。若仍设为 `return_to_client=false`，本机在桌面工具静默 8 秒且键鼠已空闲 3 秒后尝试返回原客户端，无需模型轮询。 | Codex 操作 Excel 后正常返回两次。另一次关闭主动返回，最后一次读窗口后 8.09 秒切回原 ChatGPT 窗口。 |

**点击提示**　`click_idx` 的编号来自窗口中的 `#` 标记，文字匹配的 `index` 从 0 开始，两个编号不能混用。筛选无结果时去掉 `query`，用 `diff=false` 刷新。若应用未公开控件，可用指定软件的整窗截图定位。上述点击记录仅覆盖测试布局。

**返回提示**　静默时间只能估计任务是否结束。较长的思考间隔也可能触发返回，详见[返回规则和环境变量](#return-zh)。

### 四模型共存版怎么用

**安装一份，四个客户端分别启动自己的服务。** 将 Codex、DeepSeek Harness、VS Code 和 Antigravity 的 `command` 指向同一个安装目录中的 `.venv\Scripts\windows-mcp.exe`，分别保留各自的参数和环境变量。排队由本机 MCP 服务处理，客户端可以自由选择模型。

**升级后先验证。** 在每个客户端的新会话中调用一次 `ControlStatus`，确认 `desktop_queue.policy` 为 `fifo`。如果缺少 `desktop_queue`，先核对启动路径，再重启相应的 MCP 服务。仍无变化时，保存工作并完全退出客户端及后台进程后再打开。确认所有参与方都已接入队列，再并发操作桌面。

从 0.6.0 起，同一 Windows 登录会话内的 Personal stdio 进程默认按先后顺序排队。每次点击、输入、快捷键或整次 `Batch` 独占一轮，连续操作应合并到一个绑定唯一窗口的批次。不同调用之间会交接，模型思考期间不会长期占用桌面。观察、截图、状态查询无需排队。只有使用新版服务的客户端参与，旧进程需重启，其他软件和物理鼠标不受锁限制。

顶部进度窗显示当前客户端和等待数。`ControlStatus` 的 `desktop_queue` 返回当前执行方、等待数和本进程排位（0 表示未排队）。顶层 `state: disabled` 只表示人机接管协调关闭。等待由本机处理，无需模型轮询。排队默认最多 45 秒，可在各客户端的环境变量中设置 `WINDOWS_MCP_QUEUE_TIMEOUT`（1–90 秒，给实际执行留出客户端超时时间）。超时或目标变化时不执行过期操作。按 Esc 急停，遇 `ESC_ABORT` 立即停止。进程退出会释放队列位置，新的操作会取消较早的延迟返回。

<a id="compare-zh"></a>

### 选哪个版本？

下面比较的是本分支采用的两个固定版本。各项目独立编号，版本号不能跨项目比较。

| 需求 | [原版 0.9.1](https://github.com/CursorTouch/Windows-MCP/tree/b4733e65edf49b401cb3dd507e6a8ef1daa4284d) | [增强版 Custom 1.0.1](https://github.com/MythrynOS/windows-mcp-custom/tree/d2f114cd810e6c19d8920141ce6f234263d999df) | 个人版 Personal 0.8.0 |
| --- | --- | --- | --- |
| 看窗口、执行操作 | 桌面快照、键鼠、文件和系统工具 | 增加 `WindowState` 增量读取、本地 OCR、`Batch` 和操作配方 | 沿用增强版窗口和批处理能力，默认只开放选定桌面工具 |
| 减少模型上下文 | 可筛选工具 | 按窗口返回差异，合并连续动作 | 再压缩重复控件和成功回执，保留定位、读取和错误信息，窗口缓存上限 32 个 |
| 人和 AI 共用电脑 | 使用系统指针 | 使用系统指针 | 默认通过 UI Automation 操作支持的控件，显示独立指针标记和顶部进度窗 |
| 中途切走 | 无下述恢复流程 | 无下述恢复流程 | 每次干预等待静默 3 秒，输入等待和焦点恢复共用 15 秒，超时放弃剩余步骤 |
| 多个 AI 同时发出操作 | 无 Personal 队列 | 无 Personal 队列 | 按到达顺序执行，整个 `Batch` 占一轮，进度窗显示等待数 |
| 权限与配置 | 原生 CLI 选择工具 | 安装默认请求提权，可选普通模式，导出 4 种格式 | 默认当前权限，可先观察，导出 7 份片段，只做自检和导出，不写客户端 |

#### 工具回执能省多少 Token？

在同一个 Windows 原生测试窗口里，对比本次回执优化前后的实际返回文本。以下数据和上方 Excel 回执均用 `o200k_base` 计数，仅涵盖工具返回的文本。请求、工具定义、图片、模型输出和推理另计，整次对话的用量与费用会因客户端和上下文而异。

| 操作 | 优化前 | v0.7.0 | 降幅 |
| --- | ---: | ---: | ---: |
| 首次读取 8 个控件 | 161 | 153 | 5.0% |
| 再读，窗口无变化 | 47 | 13 | 72.3% |
| 一批成功点击 5 次 | 78 | 7 | 91.0% |
| **三条回执合计** | **286** | **173** | **39.5%** |

<a id="install-zh"></a>

### 安装并验证

**DeepSeek Harness Desktop 0.3.x** 用户完成下方第 1、2 步后，解压到固定目录，直接跳到 [DSH 快速接入](#dsh-zh)，无需依次安装两种模式。请确认包内 `VERSION` 至少为 0.5.1。旧版 ZIP 不含这个入口。

1. 在 Windows x64 上用普通权限安装 [PowerShell 7](https://aka.ms/powershell) 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。安装后重新打开终端，运行 `pwsh --version` 和 `uv --version`。只有 Windows PowerShell 5.1 时需要另装 PowerShell 7。
2. 从[同一次发布](https://github.com/lcjlk/windows-mcp-personal/releases/latest)下载 `Windows-MCP-Personal.zip` 和 `SHA256SUMS.txt`，放在同一目录。在该目录打开 PowerShell，核对哈希。输出为 `False` 时停止，重新下载核对。

~~~powershell
$expected = ((Get-Content .\SHA256SUMS.txt -First 1) -split '\s+')[0]
(Get-FileHash .\Windows-MCP-Personal.zip -Algorithm SHA256).Hash -eq $expected
~~~


3. 把 ZIP 完整解压到固定位置。在包含 `Install.cmd` 的目录打开终端，先运行观察模式。首次安装会联网准备 Python 和锁定的依赖，自检通过本机 stdio 列出工具，不操作桌面。

~~~powershell
.\Install.cmd --observe --check
~~~

4. 看到 `OK: stdio` 和 3 个工具（`ControlStatus`、`DisplayInventory`、`WindowState`）后，记下末尾打印的目录。首次默认是 `client-config`，已有目录时会生成带随机后缀的新目录。按下方教程接入，用观察提示词验证。
5. 确认需要点击和输入时，再运行下面的标准模式命令。默认应看到 13 个工具。**用新目录里的同名条目替换观察配置并重启客户端**，否则仍是观察模式。

~~~powershell
.\Install.cmd --check
~~~

双击安装默认使用标准模式并跳过自检。仅在可信客户端必须操作高权限窗口时考虑 `.\Install.cmd --admin`，连接时通过 gsudo 请求授权，不能与 `--check` 同用。已提权的终端会把权限传给子进程。观察模式仍能读取屏幕文字和窗口图像，使用前请关闭敏感窗口。

<a id="clients-zh"></a>

### 接入客户端

[Codex](#codex-zh) · [VS Code](#vs-code-zh) · [Antigravity](#antigravity-zh) · [Cursor](#cursor-zh) · [Claude Desktop](#claude-desktop-zh) · [Gemini CLI](#gemini-cli-zh) · [DSH](#dsh-zh) · [ChatGPT](#chatgpt-zh)

以下步骤适用于能在同一 Windows 桌面启动本地进程的客户端。**每个客户端选择一份对应片段**，先备份目标文件。JSON 文件不存在时可复制整份并改为目标文件名。已有文件时只合并对应节点下的 `windows-mcp-personal`，完整保留 `command`、`args`、`env` 和其他服务。不要拼接两个 JSON 根对象。片段含本机绝对路径，请勿提交。

<a id="codex-zh"></a>

#### [Codex 桌面端与 CLI](https://developers.openai.com/codex/mcp/)

1. 用 PowerShell 运行 `notepad "$HOME\.codex\config.toml"`。自定义了 `CODEX_HOME` 时，打开该目录的 `config.toml`。
2. 将 `codex.toml` 中的 `[mcp_servers.windows-mcp-personal]` 和 `[mcp_servers.windows-mcp-personal.env]` 两段完整复制到末尾。已有同名段时替换这两段，保留其余设置。
3. 完全退出并重开 Codex，新建会话。安装了 CLI 时可用 `codex mcp list` 检查服务，再执行下方观察测试。

<a id="vs-code-zh"></a>

#### [VS Code](https://code.visualstudio.com/docs/agents/reference/mcp-configuration)

1. 在本机窗口按 `Ctrl+Shift+P`，执行 `MCP: Open User Configuration`。仅当前项目使用时也可以编辑 `.vscode/mcp.json`，不要提交本机路径。
2. 从 `vscode.mcp.json` 合并到 **`servers`**，保留 `"type": "stdio"`。用 `MCP: List Servers` 选择服务并启动或重启，确认信任后在聊天工具列表检查 `WindowState`。

<a id="antigravity-zh"></a>

#### [Antigravity](https://antigravity.google/docs/mcp/?tab=ide)

1. 从 Antigravity 的 MCP 管理页打开配置文件。若使用全局配置，可检查 `%USERPROFILE%\.gemini\config\mcp_config.json`。以客户端实际打开的文件为准。
2. 将导出目录中 `mcp.json` 的 `windows-mcp-personal` 条目合并到 **`mcpServers`** 下。在该条目的 `env` 中设置 `"WINDOWS_MCP_CLIENT": "antigravity"`，保留其他设置。
3. 保存并刷新服务列表，必要时重启客户端。新建会话，调用 `ControlStatus` 确认 `desktop_queue.policy` 为 `fifo`。

<a id="cursor-zh"></a>

#### [Cursor](https://cursor.com/docs/mcp)

1. 全局使用时编辑 `%USERPROFILE%\.cursor\mcp.json`，仅当前项目使用时编辑 `.cursor/mcp.json`。从 `mcp.json` 合并到 `mcpServers`。
2. 在 Cursor 的 MCP 设置里启用服务，重载窗口，在 Agent 中运行观察测试。

<a id="claude-desktop-zh"></a>

#### [Claude Desktop](https://modelcontextprotocol.io/docs/develop/connect-local-servers)

1. 打开设置中的 Developer → Edit Config，或编辑 `%APPDATA%\Claude\claude_desktop_config.json`。从 `mcp.json` 合并到 `mcpServers`。
2. 从系统托盘彻底退出 Claude，再启动并在新对话的工具菜单检查服务。此方法适用于支持本地配置的桌面版。

<a id="gemini-cli-zh"></a>

#### [Gemini CLI](https://geminicli.com/docs/tools/mcp-server/)

1. 编辑 `%USERPROFILE%\.gemini\settings.json`，从 `gemini.mcp.json` 合并到 `mcpServers`，保留现有登录与模型设置。
2. 重启 CLI 并输入 `/mcp` 检查工具。若要返回承载 CLI 的终端窗口，可试用 `WINDOWS_MCP_CLIENT=auto`。此文件不会给 Gemini 网页增加本地工具。

<a id="dsh-zh"></a>

#### DeepSeek Harness（DSH）

**桌面版 0.3.x 快速接入**　打开 DSH，使用默认 desktop 配置。在包含 `Install.cmd` 的文件夹运行以下命令。它会安装锁定的依赖、检查 stdio 工具、按需加载工具并预览配置变更。预检不会写入 DSH。

~~~powershell
.\Install.cmd --dsh
~~~

输出 `add` 表示新增，`switch path` 表示只切换原有 Personal 的程序和工作目录，`unchanged` 表示已匹配。确认后运行下面这一条命令即可完成接入，也可直接用它进行首次安装。

~~~powershell
.\Install.cmd --dsh --apply
~~~

- 默认标准模式。仅观察时在命令中追加 `--observe`。不支持管理员模式。检测到自定义权限、不同工具清单、旧桥或同名服务时会停止，请手动核对导出的 `dsh.manager.patch.yml`，不要覆盖整个配置。
- 需要写入时，脚本先将原文件备份到 `%LOCALAPPDATA%\Windows-MCP-Personal\dsh-backup`。配置已在安装期间改变时请重新预检。退出码 2 表示配置已保存，尚未确认进程启动。重启 DSH，不要反复安装。
- 新开对话，发送「只调用一次 `mcp__windows__ControlStatus`，必要时先用 `mcp__windows__load_tools` 加载它，返回原始状态」。展开工具记录核对实际调用。返回 `state: disabled` 表示控制协调开关关闭，工具仍然可用。
- 使用离线缓存、便携版工具或需要恢复旧配置时，见[快速部署说明](custom/README.md)。旧版或第三方桥按下面的手工步骤操作。

1. 已装 `dsh-windows-mcp` 时，先备份活动 profile 的 `cordis.patch.yml`，找到 `id: windows-mcp-bridge`。将 `dsh.cordis.patch.yml` 中的启动命令、参数、工作目录、超时和环境变量按原缩进合并到现有 `config`，保留原名称与授权限制。不要重复添加桥。
2. 重启对应 profile，在桥接日志检查 `windows` 服务并运行观察测试。插件更新后复查配置。仅当宿主支持 `mcpServers` JSON 时才改用 `deepseek-harness.mcp.json`，不要同时加载两份。

<a id="chatgpt-zh"></a>

#### [ChatGPT](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) 与其他本地宿主

ChatGPT 网页的远程 MCP 连接器无法直接运行本机 EXE。不要把桌面控制服务暴露到公网。若有可信的本机宿主明确支持 stdio 和 `mcpServers`，可在该宿主中合并 `chatgpt.mcp.json`，重启后检查工具。没有此类宿主时建议使用上面的 Codex 方式。`chatgpt` 只提示返回哪个窗口，不能建立连接或切换浏览器标签。


<a id="test-zh"></a>

### 第一次实测与排错

**v0.6.0 排队实测**　按 Codex、DeepSeek Harness、VS Code、Antigravity 的顺序编号 1–4。测试程序读取四份客户端配置，启动四个独立的 stdio 服务，每个批次在同一个 Windows 测试窗口触发两次自己的按钮。窗口依次收到 `11 → 22 → 33 → 44`。第二轮取消等待中的 2 号，收到 `11 → 33 → 44`。测试覆盖 MCP 服务和原生控件，未向四个模型发送对话。开发者可在空闲的 Windows 桌面从源码运行 [排队测试](https://github.com/lcjlk/windows-mcp-personal/blob/v0.6.0/scripts/check_desktop_queue.py)，脚本使用内置测试配置，请保持测试窗口在前台。

**观察模式**　先关掉敏感窗口，在客户端发送下面这句话。

> 只调用 windows-mcp-personal 的 WindowState，列出前台窗口标题和三个可见控件。不要截图、点击或输入。

**标准模式**　手动打开一个空白记事本，确保能唯一识别它，再试下面的任务。若应用不支持安全填值，请让 AI 停下。

> 先用 WindowState 确认空白记事本，若不唯一就停止。用绑定该窗口的 Batch 在编辑区输入 MCP test，然后读回验证。不要保存、关闭或改用系统鼠标。

| 现象 | 处理方法 |
| --- | --- |
| 找不到 uv 或 pwsh | 新开终端，用 `where.exe uv` 和 `where.exe pwsh` 检查 PATH。确认两个命令都能定位到可执行文件。 |
| 只有 3 个工具，或服务无法启动 | 检查是否选错导出目录、重复注册或移动过安装目录。重新安装并替换对应条目，彻底重启宿主。 |
| 顶部进度窗很快消失 | 它显示本次调用或批次已完成的顶层步骤，成功后约 2.5 秒收起，不代表整段对话进度。 |
| 无法点击或拖动 | 虚拟模式支持兼容前台控件的单击、左键双击、滚动和填值。`Move` 仅标记位置。右键、中键、真实悬停和拖动不可用。开始菜单磁贴等 XAML 系统界面不支持拖动。可尝试键盘导航。 |
| 没有恢复或返回 | 单纯移动鼠标不一定失焦。切走窗口才会触发相应检查。Windows 可能拒绝激活，窗口不唯一或已变化时可能返回 `RETURN_SKIPPED`。 |

<a id="return-zh"></a>

**暂停和返回规则**　为 `Batch` 指定唯一窗口。点击、滚轮或按键松开后，等待连续 3 秒无新的共享输入。单纯移动鼠标不会延长同窗口等待。失焦时核验窗口身份、权限和空闲情况，满足条件才继续。仅实体 **Esc** 触发协作急停。遇 `ESC_ABORT` 或用户接管立即停止，禁止重试。焦点、键盘和剪贴板仍由双方共享。

- 默认每次独立干预有 15 秒预算，输入等待和焦点恢复共用。只有成功恢复后，下一次干预才重新计时。超时返回 `FOCUS_TIMEOUT`，放弃剩余步骤，符合条件时尝试最小化。
- 最后一批默认尝试返回。中间批可设 `return_to_client=false`。正常兜底要求最后一次写操作结束满 8 秒且键鼠空闲至少 3 秒，两段时间可重叠。读窗口、截图和独立等待不会重新开始写操作计时。读窗口期间不会切走。
- MCP 无法直接获知对话结束。若模型思考时间较长，可调大静默间隔。切到别的窗口、按 Esc、接管任务或原窗口失效会取消本次兜底。系统拒绝切换时可能只闪烁任务栏。失焦超时的延迟返回仍按上面的独立规则处理。

### 个性化与更新

在客户端服务的 `env` 中修改下表的字符串值并重连，或把覆盖项写进 `custom/settings.local.json`，重新导出并替换条目。更新时解压到新目录并重复安装流程，验证后再移除旧配置。不要让两个服务同时操作桌面。直接运行原生 `serve` 不会自动应用这些导出设置。

| 变量 | 默认值及选择 |
| --- | --- |
| `WINDOWS_MCP_COMPACT` | `1` 默认精简，排查逐步回执用 `0` |
| `WINDOWS_MCP_PROGRESS` | `1` 显示进度窗，`0` 同时隐藏指针标记，仍保留指针隔离 |
| `WINDOWS_MCP_POINTER` | `virtual` 使用虚拟指针，仅在愿意共享真实鼠标时改为 `system` |
| `WINDOWS_MCP_CLIENT` | 通用配置为 `auto`，可指定 `codex`、`chatgpt`、`deepseek-harness`、`gemini`、`claude`、`cursor`、`vscode`、`antigravity`，用 `off` 禁用返回 |
| `WINDOWS_MCP_WAIT_MODE` | 默认 `intervention`，设为 `batch` 使用整批累计的旧规则 |
| `WINDOWS_MCP_RETURN_AFTER` | 兜底静默间隔，默认 8 秒，范围 1–120 秒。设为 0 可关闭兜底，保留默认完成返回和失焦超时返回 |

---

<a id="en"></a>

## English

Let an AI client inspect Windows controls, fill forms and operate apps. **The default profile leaves your physical pointer in place.** A click-through strip shows the current action and batch progress. If you switch away, a window-bound batch pauses before the next step. Compact replies are on by default.

[What's new](#new-en) · [Compare editions](#compare-en) · [Install](#install-en) · [Connect a client](#clients-en) · [Test and troubleshoot](#test-en) · [Credits](#credits)

<a id="new-en"></a>

### What's new in v0.8.0

This release packages r10. Export fresh profiles, replace the previous server entry and restart each host. Run `ControlStatus(details=true)` in a new session and check for `build=coop-3.15.8-r10`, `cooperative=true`, `pointer_mode=virtual` and `capture_policy=explicit_full_window_only`. The Personal version is in `VERSION`. The Python package keeps its upstream version.

| Task | Usage | Results on one Windows machine |
|---|---|---|
| Excel pastes | Check the anchor with `expected_sheet`, `expected_cell` and `expected_before`. Use `strict_formulas=true` for formula text and `expected_results` for computed values | All 100 two-cell pastes verified, averaging 1.394 seconds per ten. All 40 expressions and their results matched, including 10 replacements with identical results |
| Charts and duplicate titles | Use `exit_chart` and bind windows by `hwnd:number` | 30 linked edits across six charts. Twenty switches and twenty keys between two same-title test windows averaged 1.064 seconds |
| Shared control | Movement alone keeps the session active. Clicks, scrolling and keys trigger a pause. Physical Esc stops control | Six rounds resumed in 3.001–3.025 seconds after the last shared input. Continuous input stopped the batch at 15 seconds. Two idle returns took 8.010 and 8.007 seconds |
| Compact replies | Group sequential steps in `Batch`, use `WindowState(diff=true)` for repeated reads, request `details=true` for diagnostics | The receipt for ten two-cell pastes fell from 61 bytes in r9 to 45 bytes. This measures response text only. Total usage varies |

**Verification limits.** The formula bar can confirm only the active anchor. On `DISPATCHED_ONCE`, inspect the original target and never replay automatically. Excel rejection and size prompts remain open with `EXCEL_PASTE_REJECTED` or `EXCEL_PASTE_PROMPT`. Clipboard contention, a hidden formula bar or an active system menu after repeated Alt+Tab can interrupt an operation. See [control and verification](COOPERATIVE.md).

**Optional vision.** Run `Setup-Vision.cmd` after installation to configure ModelScope or another provider. Credentials stay in your user profile under `.windows-mcp/vision.toml`. Desktop automation also works without a provider. Only with user authorization, supply a window handle, exact `vision_title` and `vision_query` to `Screenshot`. This sends the entire window and the question to the provider. Close sensitive content first and verify any model observations.

#### Historical results for v0.7.0

All three features work with a single client. Clients sharing one installation still queue desktop actions. After upgrading, restart each client's MCP server and check that `WindowState` offers the optional `query` parameter in a new session.

| Improvement | How to use it | Local test |
| --- | --- | --- |
| **Lower token usage** | Compact tool descriptions and success messages are on by default. Filter by control name with `WindowState(query="Grid")` and group related actions in a `Batch`. | Reading 67 items in Excel took 1,164 tokens. Filtering to Grid took 55. Reading the same unchanged selection took 15. |
| **More accurate clicks** | Use the latest control number and `rev` with `click_idx`. The virtual pointer checks the identity of a moved control in the original window and stops if it cannot confirm the target. Specify a match index for duplicate labels. | At 100% worksheet zoom, all 16 coordinate clicks and 4 sheet tab clicks by ID reached the intended Excel targets. In a separate native window, swapping two buttons preserved the intended target. Neither duplicate was activated without a match index. |
| **Automatic return** | Keep the default on the last batch. If it still has `return_to_client=false`, the server tries to return after 8 seconds without desktop calls and 3 seconds of input inactivity. No model polling is required. | Codex returned from Excel twice with the default settings. With immediate return disabled, the same ChatGPT window regained focus 8.09 seconds after the last window read. |

**Choosing a target.** Use the window's `#` number with `click_idx`. A text match uses a separate zero-based `index`. If a filter returns nothing, remove `query` and refresh with `diff=false`. A screenshot of the entire specified window can help when the app does not expose a control. The click results apply only to the layouts tested.

**When to return.** The server estimates task completion from inactivity. Long pauses while a model thinks may also trigger a return. See [focus rules and settings](#return-en).

### Using the Four-Client Coexistence Edition

**Install once and let each client start its own server.** Point `command` in Codex, DeepSeek Harness, VS Code and Antigravity to the same `.venv\Scripts\windows-mcp.exe` in the installation directory. Keep each client's arguments and environment settings. The local MCP servers coordinate input independently of model choice.

**Check each client after upgrading.** Call `ControlStatus` once in a new session and look for `desktop_queue.policy` set to `fifo`. If `desktop_queue` is missing, check the launch path and restart that MCP server. If needed, save your work and fully exit the client and its background processes before reopening it. Verify every participant before running desktop actions concurrently.

Starting with 0.6.0, Personal stdio servers in the same Windows login session queue desktop input in arrival order. Each click, keystroke or entire `Batch` takes one turn. Group related steps into a single window-bound batch. Separate calls can interleave while models think. Observation, screenshots and status queries can proceed independently. Restart older servers to participate. Physical input and unrelated programs remain outside this queue.

The progress strip shows the active client and waiting count. `ControlStatus.desktop_queue` reports the active client, number waiting and this server's first position (0 if absent). Top-level `state: disabled` refers only to human takeover coordination. No model polling is needed. The default queue timeout is 45 seconds. Set `WINDOWS_MCP_QUEUE_TIMEOUT` to 1–90 seconds, leaving time for execution within the client timeout. Expired requests and changed targets are rejected. Stop on Esc or `ESC_ABORT`. Process exit releases its tickets. Newer operations supersede stale delayed focus returns.

<a id="compare-en"></a>

### Which edition fits your workflow?

These are the exact revisions used by this fork. Each project numbers its releases independently.

| Need | [Original 0.9.1](https://github.com/CursorTouch/Windows-MCP/tree/b4733e65edf49b401cb3dd507e6a8ef1daa4284d) | [Custom 1.0.1](https://github.com/MythrynOS/windows-mcp-custom/tree/d2f114cd810e6c19d8920141ce6f234263d999df) | Personal 0.8.0 |
| --- | --- | --- | --- |
| Inspect and act | Desktop snapshots, input, file and system tools | Adds incremental `WindowState`, local OCR, `Batch` and recipes | Keeps window and batch features with a smaller default desktop tool list |
| Context usage | Select tools | Requests window changes and groups actions | Also condenses repeated controls and success messages, retains reads and errors, caches up to 32 windows |
| Share the desktop | System pointer | System pointer | Uses UI Automation on supported controls, with a separate target marker and top progress strip |
| Switch apps mid-task | No recovery sequence described here | No recovery sequence described here | Waits for 3 quiet seconds. Each intervention has a shared 15-second budget for input and focus recovery |
| Concurrent AI requests | No Personal queue | No Personal queue | FIFO input, one turn per `Batch`, waiting count on the progress strip |
| Setup | Native CLI tool selection | Requests elevation by default, supports standard privileges and four export formats | Runs at current privileges, offers observation mode and a local self-test, exports seven snippets without editing clients |

#### How many tokens did the tool replies save?

We compared replies from the same native Windows test window before and after the reply changes. Both this comparison and the Excel counts above use `o200k_base` for returned text only. Requests, tool definitions, images, model output and reasoning are excluded. Total conversation usage and cost depend on the client and context.

| Operation | Before | v0.7.0 | Reduction |
| --- | ---: | ---: | ---: |
| Read 8 controls for the first time | 161 | 153 | 5.0% |
| Read the same unchanged window | 47 | 13 | 72.3% |
| Run 5 successful clicks in one batch | 78 | 7 | 91.0% |
| **Three replies in total** | **286** | **173** | **39.5%** |

<a id="install-en"></a>

### Install and verify

**DeepSeek Harness Desktop 0.3.x** users can finish steps 1 and 2, extract to a permanent folder and skip to [DSH quick setup](#dsh-en). Check that the archive's `VERSION` is 0.5.1 or later. Earlier archives lack this option.

1. Install [PowerShell 7](https://aka.ms/powershell) and [uv](https://docs.astral.sh/uv/getting-started/installation/) on Windows x64. Open a fresh, non-elevated terminal and run `pwsh --version` and `uv --version`. Windows PowerShell 5.1 alone is insufficient.
2. Download `Windows-MCP-Personal.zip` and `SHA256SUMS.txt` from the [same release](https://github.com/lcjlk/windows-mcp-personal/releases/latest). Run this in their directory. If it prints `False`, stop and download both files again.

~~~powershell
$expected = ((Get-Content .\SHA256SUMS.txt -First 1) -split '\s+')[0]
(Get-FileHash .\Windows-MCP-Personal.zip -Algorithm SHA256).Hash -eq $expected
~~~


3. Extract the entire ZIP to a permanent folder. For English tool descriptions, create `custom/settings.local.json` containing `{"language":"en"}` before installation, or merge that field into your existing file. The default is Simplified Chinese. Open a terminal beside `Install.cmd` and start with observation mode.

~~~powershell
.\Install.cmd --observe --check
~~~

4. The first run downloads Python and locked dependencies as needed. The stdio check lists tools without operating the desktop. Look for `OK: stdio` and three tools (`ControlStatus`, `DisplayInventory`, `WindowState`). Use the output directory printed at the end. It starts as `client-config` and gets a random suffix if already present. Connect one client below and try the observation prompt.
5. When ready to allow clicks and typing, run the standard profile below. Expect 13 tools with default settings. **Replace the observation entry with the entry from the new directory and restart the client.**

~~~powershell
.\Install.cmd --check
~~~

Double-clicking installs the standard profile without a self-test. An elevated terminal passes privileges to child processes. Reserve `.\Install.cmd --admin` for trusted clients that must interact with elevated windows. It requests elevation through gsudo on connection and cannot be combined with `--check`. Observation mode can still read window text and images. Close sensitive windows first.

<a id="clients-en"></a>

### Connect a client

[Codex](#codex-en) · [VS Code](#vs-code-en) · [Antigravity](#antigravity-en) · [Cursor](#cursor-en) · [Claude Desktop](#claude-desktop-en) · [Gemini CLI](#gemini-cli-en) · [DSH](#dsh-en) · [ChatGPT](#chatgpt-en)

Use a host that can start a local process on the same Windows desktop. Back up the destination and **choose one matching snippet per client**. For a new JSON file, copy the whole snippet under the destination filename. For an existing file, merge only `windows-mcp-personal` under the indicated key. Keep its full `command`, `args` and `env` along with other servers. Never append two JSON roots. Keep exported absolute paths out of Git.

<a id="codex-en"></a>

#### [Codex desktop and CLI](https://developers.openai.com/codex/mcp/)

1. Run `notepad "$HOME\.codex\config.toml"` in PowerShell. If you set `CODEX_HOME`, use the `config.toml` in that directory.
2. Append both sections from `codex.toml`, including `[mcp_servers.windows-mcp-personal]` and `[mcp_servers.windows-mcp-personal.env]`. Replace existing sections of the same name instead of duplicating them.
3. Quit and reopen Codex, then start a new session. If the CLI is installed, run `codex mcp list` and try the observation prompt below.

<a id="vs-code-en"></a>

#### [VS Code](https://code.visualstudio.com/docs/agents/reference/mcp-configuration)

1. In a local window, press `Ctrl+Shift+P` and run `MCP: Open User Configuration`. For a single project, use `.vscode/mcp.json` and keep local paths out of commits.
2. Merge `vscode.mcp.json` under **`servers`**, keeping `"type": "stdio"`. Run `MCP: List Servers`, select the server and start or restart it. Review the trust prompt and look for `WindowState` in chat tools.

<a id="antigravity-en"></a>

#### [Antigravity](https://antigravity.google/docs/mcp/?tab=ide)

1. Open the configuration file from Antigravity's MCP manager. For a global setup, check `%USERPROFILE%\.gemini\config\mcp_config.json`. Use the file opened by your client.
2. Merge the `windows-mcp-personal` entry from the exported `mcp.json` under **`mcpServers`**. Set `"WINDOWS_MCP_CLIENT": "antigravity"` in that entry's `env`, preserving its other settings.
3. Save and refresh the server list. Restart the client if necessary. In a new session, call `ControlStatus` and check that `desktop_queue.policy` is `fifo`.

<a id="cursor-en"></a>

#### [Cursor](https://cursor.com/docs/mcp)

1. Edit `%USERPROFILE%\.cursor\mcp.json` globally or `.cursor/mcp.json` for the current project. Merge `mcp.json` under `mcpServers`.
2. Enable the server in Cursor's MCP settings, reload the window and run the observation prompt in Agent.

<a id="claude-desktop-en"></a>

#### [Claude Desktop](https://modelcontextprotocol.io/docs/develop/connect-local-servers)

1. In Settings, use Developer → Edit Config or edit `%APPDATA%\Claude\claude_desktop_config.json`. Merge `mcp.json` under `mcpServers`.
2. Quit Claude from the system tray, relaunch and check the tools menu in a new chat. This requires a desktop build with local server configuration.

<a id="gemini-cli-en"></a>

#### [Gemini CLI](https://geminicli.com/docs/tools/mcp-server/)

1. Merge `gemini.mcp.json` under `mcpServers` in `%USERPROFILE%\.gemini\settings.json`. Keep existing authentication and model settings.
2. Restart the CLI and enter `/mcp` to inspect tools. Try `WINDOWS_MCP_CLIENT=auto` if you want to return to the terminal hosting the CLI. This file does not add local tools to Gemini web.

<a id="dsh-en"></a>

#### DeepSeek Harness (DSH)

**Desktop 0.3.x quick setup** — Open DSH with its default desktop profile. From the directory containing `Install.cmd`, run the preview below. It installs locked dependencies and checks stdio tools without modifying DSH.

~~~powershell
.\Install.cmd --dsh
~~~

The plan shows `add`, `switch path` (only the executable and working directory change) or `unchanged`. To connect, run the following command. It can also be used alone on first install.

~~~powershell
.\Install.cmd --dsh --apply
~~~

- Standard mode is the default. Append `--observe` for observation only. Elevation is unavailable. If the script detects custom permissions, a different tool list, a legacy bridge or a name conflict, review the generated `dsh.manager.patch.yml` manually. Keep the rest of your profile intact.
- Changes are backed up under `%LOCALAPPDATA%\Windows-MCP-Personal\dsh-backup`. Repeat the preview if the profile changed during setup. Exit code 2 means the profile was saved but activation is pending. Restart DSH instead of reinstalling.
- In a fresh chat, ask the model to call `mcp__windows__ControlStatus` once, loading it via `mcp__windows__load_tools` if needed. Expand the tool history to verify the call. A `disabled` state refers to control coordination.
- See [setup notes](custom/README.md) for cache reuse, portable tools and rollback. For older third-party bridges, follow the manual steps below.

1. With `dsh-windows-mcp` installed, back up the active profile's `cordis.patch.yml`. Find `id: windows-mcp-bridge` and merge the command, arguments, working directory, timeouts and environment from `dsh.cordis.patch.yml` into its existing `config`. Preserve indentation, names and authorization limits. Keep a single bridge.
2. Restart that profile, check the bridge logs for the `windows` server and run the observation prompt. Recheck after plugin upgrades. Use `deepseek-harness.mcp.json` instead only for a host accepting `mcpServers` JSON.

<a id="chatgpt-en"></a>

#### [ChatGPT](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) and other local hosts

ChatGPT's remote web connector cannot launch a local EXE directly. Keep this desktop service off the public internet. If a trusted local host explicitly supports stdio and `mcpServers`, merge `chatgpt.mcp.json` there, restart and check its tools. Otherwise use the Codex instructions above. The `chatgpt` hint selects a return window. It cannot establish a connection or switch browser tabs.

<a id="test-en"></a>

### First test and troubleshooting

**v0.6.0 queue test** — The harness launched four separate stdio servers from the client configurations for Codex (1), DeepSeek Harness (2), VS Code (3) and Antigravity (4). Each batch invoked its native button twice in a shared Windows test window. The window recorded `11 → 22 → 33 → 44`, then `11 → 33 → 44` when the second request was cancelled while waiting. This exercises the servers and native controls without sending chat requests to models. To reproduce the behavior from source, run the [queue test](https://github.com/lcjlk/windows-mcp-personal/blob/v0.6.0/scripts/check_desktop_queue.py) on an idle Windows desktop with the test window focused. The script uses built-in test profiles.

**Observation** — Close sensitive windows and send this prompt.

> Use only WindowState from windows-mcp-personal. List the foreground window title and three visible controls. Do not capture images, click or type.

**Standard** — Open a single blank Notepad window. Stop if the editor cannot accept input safely.

> Use WindowState to identify the blank Notepad window. Stop if ambiguous. Bind Batch to that window, enter MCP test in the editor and read it back. Do not save, close or switch to the system pointer.

| Symptom | What to check |
| --- | --- |
| uv or pwsh missing | Open a fresh terminal and check that `where.exe uv` and `where.exe pwsh` both resolve an executable on PATH. |
| Only three tools or startup fails | Check for the wrong export, duplicate entries or a moved installation. Reinstall, replace the entry and fully restart the host. |
| Progress disappears quickly | The strip tracks one call or completed top-level batch steps. It hides about 2.5 seconds after success. It cannot track the entire conversation. |
| Clicks or drags fail | Supported foreground controls accept virtual single clicks, left double clicks, scrolling and value entry. `Move` only marks a location. Right clicks, middle clicks, true hover and dragging are unavailable in virtual mode. Drag is not supported on XAML shell surfaces such as Start menu tiles. |
| No resume or return | Moving the mouse alone may leave focus unchanged. Windows can deny activation. An ambiguous or changed client can yield `RETURN_SKIPPED`. |

<a id="return-en"></a>

**Focus and return.** Bind each `Batch` to a unique target. The service waits for 3 quiet seconds after clicks, scrolling or key releases. Mouse movement alone does not extend a pause in the same window. When focus changes, the service verifies the original window and permissions before resuming. Physical **Esc** stops shared control. Stop immediately on `ESC_ABORT` or user takeover. Never replay. Both parties still share focus, keyboard and clipboard.

- Each intervention has a 15-second budget covering input pauses and focus recovery. A new budget begins only after verified recovery. `FOCUS_TIMEOUT` discards pending steps and requests minimization when safe.
- The last batch attempts to return by default. Set `return_to_client=false` between batches. The fallback requires 8 seconds since the last write ended and at least 3 seconds of input inactivity. These intervals can overlap. Reads, screenshots and standalone waits do not restart the write timer. Active window reads defer the switch.
- MCP cannot see when a conversation ends. Increase the delay for long pauses between calls. Switching windows, pressing Esc, cancellation or a changed target cancels the fallback. Windows may only flash the taskbar if activation is denied. The separate focus timeout rules above still apply.

### Preferences and upgrades

Edit string values in the client's server `env` and reconnect, or put overrides under `env` in `custom/settings.local.json`, re-export and replace the entry. To upgrade, extract to a new folder and repeat setup. Verify before removing the old configuration. Avoid running two desktop controllers together. Running native `serve` directly skips the exported defaults.

| Variable | Default and options |
| --- | --- |
| `WINDOWS_MCP_COMPACT` | `1` for compact replies, `0` for detailed receipts |
| `WINDOWS_MCP_PROGRESS` | `1` shows progress, `0` hides both strip and marker while keeping pointer isolation |
| `WINDOWS_MCP_POINTER` | `virtual` by default. Choose `system` only if willing to share your physical pointer |
| `WINDOWS_MCP_WAIT_MODE` | Defaults to `intervention`. Use `batch` for the previous cumulative limit |
| `WINDOWS_MCP_CLIENT` | Generic exports use `auto`. Choose `codex`, `chatgpt`, `deepseek-harness`, `gemini`, `claude`, `cursor`, `vscode`, `antigravity` or use `off` to disable return |
| `WINDOWS_MCP_RETURN_AFTER` | Fallback delay in seconds (1–120, default 8). Set 0 to disable the fallback while retaining normal completion and focus timeout returns |

<a id="credits"></a>

## 署名与许可 · Credits and licenses

| 项目 · Project | 作者与贡献 · Authors and contributions |
| --- | --- |
| [Windows-MCP](https://github.com/CursorTouch/Windows-MCP) | **Jeomon George** 与贡献者 · Desktop automation and MCP server |
| [Windows-MCP Custom](https://github.com/MythrynOS/windows-mcp-custom) | **MythrynOS** 与贡献者 · WindowState, Batch, OCR, recipes and client exports |
| [Windows MCP Personal](https://github.com/lcjlk/windows-mcp-personal) | **lcjlk** · 精简回执、虚拟指针、顶部进度和失焦恢复 · Compact replies, virtual pointer, progress and focus recovery |
| [Python-UIAutomation-for-Windows](https://github.com/yinkaisheng/Python-UIAutomation-for-Windows) | **yinkaisheng** 与贡献者 · Bundled UI Automation component |

独立维护的非官方分支，与所列客户端厂商无官方关联。This independently maintained fork is unaffiliated with the listed client vendors.

[MIT](LICENSE.md) · [Apache 2.0 for UI Automation](LICENSES/Apache-2.0.txt) · [来源与修改记录 / Notices](NOTICE.md) · [安全 / Security](SECURITY.md) · [本机设置与发布 / Setup and releases](custom/README.md) · [操作示例 / Recipes](custom/skill/windows-desktop-fast/SKILL.md) · [反馈 / Issues](https://github.com/lcjlk/windows-mcp-personal/issues)
