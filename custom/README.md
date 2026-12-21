# 本机设置与发布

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
