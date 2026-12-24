# Windows MCP Personal

Derived from [MythrynOS/windows-mcp-custom 1.0.1](https://github.com/MythrynOS/windows-mcp-custom/tree/d2f114cd810e6c19d8920141ce6f234263d999df). Personal adds bounded window snapshots, current-permission defaults, an observation profile, a local protocol check, compact responses, a desktop progress window, a UI Automation virtual pointer, bounded focus recovery, timeout minimization and delayed client return. The administrator helper is optional in this edition. The following attribution describes the parent distribution.

Personal 0.6.0 added a shared desktop input queue across local clients. Personal 0.7.0 adds control name filtering, shorter tool replies, target identity checks for virtual clicks and a local inactivity timer for returning to the original client.

Personal 0.8.0 adds cooperative input recovery, Excel readback, full-window capture and optional vision. Personal also updated the adapted UI Automation clipboard code in core.py to mark temporary grid text for exclusion from Windows clipboard history and cloud sync.

## Personal distribution and third-party notices

Personal is an independent downstream distribution maintained by lcjlk. Its release and support are separate from CursorTouch and MythrynOS. The original MIT license is reproduced in [LICENSE.md](LICENSE.md).

The UI Automation code in src/windows_mcp/uia includes adapted files from [Python-UIAutomation-for-Windows](https://github.com/yinkaisheng/Python-UIAutomation-for-Windows) by yinkaisheng and contributors, distributed under [Apache License 2.0](LICENSES/Apache-2.0.txt). The parent projects integrated and adapted the library. Personal modified core.py to block system mouse injection in virtual pointer mode. Existing source headers are retained.

The notes below refer to the Custom parent project. Personal uses current permissions by default and only requests gsudo for the optional administrator profile.

## 来源与改动 / Attribution

Windows-MCP Custom 1.0.1 is an independently maintained derivative by [MythrynOS](https://github.com/MythrynOS).

- Original project: [CursorTouch/Windows-MCP](https://github.com/CursorTouch/Windows-MCP)
- Original author: Jeomon George and upstream contributors
- Original copyright: Copyright (c) 2025 JEOMON GEORGE
- Source baseline: [b4733e65edf49b401cb3dd507e6a8ef1daa4284d](https://github.com/CursorTouch/Windows-MCP/tree/b4733e65edf49b401cb3dd507e6a8ef1daa4284d), upstream package version 0.9.1
- License: [MIT](LICENSE.md). This distribution retains the full original license and copyright notice.

定制版增加了 WindowState、Batch、UIA 与本机 OCR 文字定位、步骤配方、局部截图、急停检查、窗口权限提示和多客户端配置导出。定制版的版本号与上游 Python 包独立。上游作者不负责维护或支持本发行版。

This edition adds window inspection, batched actions, text targeting, local recipes, screenshot sizing, input guards and client configuration export. The upstream project does not maintain this distribution. The installer uses [gsudo](https://github.com/gerardog/gsudo) by Gerardo Grignoli for the default administrator profile. It downloads the official portable release if needed. The utility and Python dependencies are distributed separately.
