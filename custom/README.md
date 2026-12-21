# 本机设置与发布

## DSH Desktop 0.3.x

从 0.6.0 起，`upgrade queue` 表示给已有的标准模板补上 45 秒排队超时，可同时更新程序路径，保留其他设置。使用 `ControlStatus` 查看 `desktop_queue`。如果同一台电脑有旧版服务，请重启对应客户端。

In 0.6.0 or later, `upgrade queue` adds the 45-second queue timeout to a matching older profile and can update the install path at the same time. Restart clients using older servers and check `desktop_queue` in `ControlStatus`.

如果系统拒绝运行脚本，或 uv 报 `Access denied`，先核实使用的是可信来源的安装包、允许本地脚本的环境和当前用户可写的安装目录。便携工具也可能受所在目录限制。不要为了安装而关闭安全策略或使用管理员权限。

If scripts are blocked or uv reports access denied, verify the package source, use a location where local scripts are permitted and check that the tool can write to the install folder. Portable tools can have location-specific restrictions. Keep machine security policies and normal user privileges in place.

运行 `Install.cmd --dsh` 预检。运行 `Install.cmd --dsh --apply` 才写入默认 desktop 配置。两者都会进行一次工具自检，无需另跑通用安装命令。脚本依次检查 PATH、常用安装目录和便携工具目录，复用 uv 能找到的匹配版本 Python。使用已信任的便携工具时，将 `WINDOWS_MCP_TOOLS` 设置成同时包含 `uv\uv.exe` 和 `pwsh\pwsh.exe` 的工具目录，或将工具放进安装目录下的 `windows-mcp-tools`。首次使用优先尝试已有 uv 缓存，缓存不全或被锁时使用安装目录下的 `.uv-cache-dsh`。不要同时对同一目录执行两次安装。

恢复时先退出 DSH，比较安装时输出的备份与 `%USERPROFILE%\.dsh\profiles\desktop\cordis.patch.yml`。如果安装后有其他配置变化，只还原 `mcp-windows-personal` 对应的改动。保留旧安装目录直到新会话验证成功。备份可能含有私人设置，请勿公开。

For portable tools, set `WINDOWS_MCP_TOOLS` to a trusted folder containing `uv\uv.exe` and `pwsh\pwsh.exe`, or place them under `windows-mcp-tools` inside the installation folder. Setup tries the existing uv cache offline first, then uses a private `.uv-cache-dsh` on a miss or lock. Run one installer per directory. To roll back, exit DSH and compare the printed backup with `%USERPROFILE%\.dsh\profiles\desktop\cordis.patch.yml`. Restore just the Personal entry if other settings have changed. Keep the old install until verification succeeds and keep backups private.

用 settings.local.json 覆盖同目录的 settings.json，例如以下内容可额外关闭两个工具。排除项叠加生效，所有候选工具被排除时导出失败。仅白名单内的环境变量会写入配置。

~~~json
{"language":"zh-CN","excludeTools":["Screenshot","Shortcut"]}
~~~

从项目根目录运行以下命令进行开发验证。需要 uv、Git 和 PowerShell 7。

~~~powershell
uv sync --locked --extra dev
uv run --locked --extra dev pytest -q
.\custom\setup.ps1 -SkipInstall -Observe -Check -ExportClients client-config-observe
~~~

## GitHub 自动发布

推送分支、向 main 提交拉取请求或手动运行工作流会执行 Windows 测试、两套 MCP 连接检查、许可证与敏感信息检查，以及安装包试打包。只有推送与 VERSION 一致的 v主版本.次版本.修订号 标签才会发布。请先把更新合并到 main，确认检查成功后再推送标签。

~~~powershell
git switch main
git pull --ff-only
$tag = 'v' + (Get-Content VERSION -Raw).Trim()
git tag $tag
git push origin $tag
~~~

发布任务会检查标签指向的提交、校验安装包摘要，先创建草稿并上传 ZIP 和 SHA256SUMS.txt，再发布正式版本。失败时保留既有版本。如有未发布的草稿，先核对附件，不要覆盖已发布的版本。个人版使用 VERSION，保留上游的 Python 包版本，不自动发布到 PyPI 或 MCP Registry。

敏感信息检测是基于常见格式的补充检查。请勿提交密钥、个人路径和客户端配置。更新许可文件须核对内容并同步 scripts/verify_release.py 中的校验值。
