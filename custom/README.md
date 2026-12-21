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

## GitHub 发布

在自己的 GitHub 账号下新建空仓库。用实际仓库 URL 替换下面的占位符。保留历史、LICENSE.md 和 NOTICE.md。不要把虚拟环境、客户端片段或本机配置加入 Git。

~~~powershell
git remote add origin https://github.com/YOUR-NAME/windows-mcp-personal.git
git push -u origin main
python scripts/build_custom_release.py dist/0.5.0
~~~

打包脚本只读取 HEAD 中的发行文件。把 ZIP 和 SHA256SUMS.txt 一起附到 GitHub Release。下载后可用 Get-FileHash 验证 SHA256。源码仓库包含测试及未启用的 GitHub Actions 示例 docs/windows-tests.yml.example，安装包只含运行所需的源码、安装器和说明。发行版本见 VERSION。保留的 Python 包名、元数据及注册表清单属于上游兼容信息，请勿用上游身份发布到 PyPI 或 MCP Registry。

