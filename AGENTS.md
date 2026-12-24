# Windows MCP Personal

DSH Desktop 0.3.x 部署请先读取 VERSION。自 0.5.1 起，在安装目录运行 `Install.cmd --dsh` 即可检查依赖、工具和接入计划。用户明确要求接入时使用 `Install.cmd --dsh --apply`。退出码 2 表示配置已保存，等待重启验证。不要重复安装或自行重写 profile。用新会话的 mcp__windows__ControlStatus 工具记录确认接入。

本地开发以当前源码为准。使用 README.md 的安装和验证命令。默认当前权限，观察模式使用 --observe。不要自动提权、合并客户端配置或提交本机路径。保留 LICENSE.md 和 NOTICE.md。

## 维护与正式发布

1. 优化前确认 `origin` 指向 `lcjlk/windows-mcp-personal`，获取 GitHub 最新正式 Release 及其标签，并更新远端 `main` 引用。记录两者的提交号，在包含最新正式版和主分支改动的基础上开发。先检查本地未提交内容和分支差异，保留未发布的功能。遇到冲突时用独立工作树核对，避免覆盖本地改动。离线时说明未验证的基线。
2. 保留协作模式、可视化虚拟鼠标、3 秒恢复、15 秒等待预算、8 秒返回、仅实体 Esc 退出及指定软件整窗截图。检查相关回归。核对新增入口、配置向导、说明及其依赖都在安装包中。
3. 正式版按 `VERSION` 确定新版本号，更新中英文 README 和发行说明，保留署名与许可。先检查拟提交内容中的密钥、本机路径、配置、截图及日志，运行测试并在本地从待发提交构建和校验 ZIP。内部构建号不单独发布。
4. 正式发布时将通过验证的提交推送到个人仓库的 `main`，确认远端提交和分支 CI 通过，再将匹配该提交的单个新标签 `vX.Y.Z` 推送至 `origin`。由 `.github/workflows/release.yml` 发布 GitHub Release，禁止覆盖已有标签、发行版或向其他远端推送个人版。
5. 等待标签工作流完成，核实正式 Release 已公开。下载该版本的 `Windows-MCP-Personal.zip` 和 `SHA256SUMS.txt`，在对应提交运行 `scripts/verify_release.py --tag vX.Y.Z --dist 下载目录`，核对版本、提交、文件和校验值，回报结果与链接。
