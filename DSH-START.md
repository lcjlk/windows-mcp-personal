# Windows MCP Personal · DSH 专用测试版

适用于 DeepSeek Harness Desktop 0.3.x 的默认 desktop 配置。构建号为 `coop-3.15.8-r11-dsh-dev`，基于正式版 v0.8.0。该包用于独立验证，保留原有安装目录可以方便回退。

## 先做预检

1. 将 ZIP 完整解压到新的固定目录。打开 DSH，保持空闲，结束其他桌面自动化任务。不要覆盖现有安装。
2. 需要 Windows、uv 和 PowerShell 7。若工具没有加入 PATH，可在当前终端把 `WINDOWS_MCP_TOOLS` 设置为包含 `uv\uv.exe` 和 `pwsh\pwsh.exe` 的工具目录。首次安装可能需要联网下载 Python 或依赖。
3. 双击 `DSH.cmd`，或在包目录运行 `.\DSH.cmd --check`。这会建立本包的独立环境、生成本机配置预览、启动候选服务做检查。不会写入 DSH 的客户端配置。
4. 查看输出中的 `OK` 和 `Plan`。标准模式通常有 13 个工具。已有符合标准模板的安装通常显示 `switch path`。遇到不同服务、定制权限或工具清单冲突，请先核对设置，保留原配置。

预检读取候选服务的 ControlStatus，核对虚拟指针、协作模式、单次干预计时、3 / 15 / 8 秒、顶部居中、实体 Esc、整窗截图策略和任务超时参数。它不会操作 Excel，也不能证明正在使用的客户端已经切换。

## 决定切换后

仅在准备启用此测试版时运行 `.\DSH.cmd --apply`。它会重新检查、备份并更新 DSH 的 Windows 服务条目。备份位于 `%LOCALAPPDATA%\Windows-MCP-Personal\dsh-backup`。如果返回码为 2，表示配置已经写入，请用“应用 → 退出”正常退出并重开 DSH，不要重装。其他客户端仍可沿用原来的目录。

新建 DSH 会话，让它只读取一次 `mcp__windows__ControlStatus(details=true)`。核对构建号与本页一致，且 enabled、cooperative 均为 true。若仍显示 r10，先检查 DSH 是否已经完全退出并重启。如需回退，在保留的原版目录预检原版 `Install.cmd --dsh`，确认计划只切换回原路径后再运行 `Install.cmd --dsh --apply`。不要把整个旧配置直接覆盖回去。

## 专项测试

测试前先手动核实重要的 Excel 恢复副本。请将 `custom/dsh-tests/02-开发版r11-DSH测试.txt` 的全文发给已经加载本构建的 DSH 新会话。不要让两个客户端同时控制桌面。

| 需要观察的行为 | 判断依据 |
|---|---|
| 10 分钟总限时 | 仅在 DSH 开始任务时传入 `start_task=true, task_timeout_seconds=600`。不传超时参数时不设任务总限时。查看 `task.remaining_ms`、`task.expired`。 |
| 保护停止 | 到时在工具入口或执行检查点停止后续操作。出现 `TASK_TIMEOUT` 后调用 `ControlStatus(release=true, details=true)` 并报告。禁止自动重置任务续跑。插件不能终止模型生成或撤回已派发操作。 |
| 重复查询 | DSH 的同一静态视图连续文本查询，第 4 次提示，第 8 次限流。改查询词不能重置。可核实一次整窗，仍不确定就释放。 |
| Excel 定位 | `select_cell` 仅定位当前前台网格内的可见单元格。它和紧随其后的 `paste` 都须给出相同的 expected_sheet 和 expected_cell。确认回读格数，勿凭空白查询判断缺失。 |
| 恢复弹窗 | 发现 Excel 文档恢复风险时立即停止，让用户处理。没有确认结果的操作不可重放。 |
| 协作计时 | 共享输入静默 3 秒后恢复，同次干预共用 15 秒。正常自动返回需最后一次写操作结束满 8 秒且键鼠空闲 3 秒。仅实体 Esc 急停。 |

本包不含个人令牌、历史任务、客户端配置或用户截图。外部视觉仍需单独授权。通用功能及许可见 README.md、COOPERATIVE.md 和 NOTICE.md。
