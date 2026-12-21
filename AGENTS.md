# Windows MCP Personal

DSH Desktop 0.3.x 部署请先读取 VERSION。自 0.5.1 起，在安装目录运行 `Install.cmd --dsh` 即可检查依赖、工具和接入计划。用户明确要求接入时使用 `Install.cmd --dsh --apply`。退出码 2 表示配置已保存，等待重启验证。不要重复安装或自行重写 profile。用新会话的 mcp__windows__ControlStatus 工具记录确认接入。

本地开发以当前源码为准。使用 README.md 的安装和验证命令。默认当前权限，观察模式使用 --observe。不要自动提权、合并客户端配置或提交本机路径。保留 LICENSE.md 和 NOTICE.md。
