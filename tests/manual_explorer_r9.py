"""Exercise 20 new folders and four F2 renames in an isolated Explorer view via MCP."""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import tomllib

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import win32gui as gui


async def main():
    config = tomllib.loads((Path.home() / ".codex/config.toml").read_text("utf-8-sig"))
    server = config["mcp_servers"]["windows-mcp-personal"]
    env = {**os.environ, **server["env"], "WINDOWS_MCP_CLIENT": "off"}
    assert env["WINDOWS_MCP_POINTER"] == "virtual" and env["WINDOWS_MCP_COOPERATIVE"] == "1"
    params = StdioServerParameters(command=sys.executable, args=["-m", "windows_mcp", *server["args"]], env=env)
    root = Path(tempfile.mkdtemp(prefix="MCP-R9-Rename-"))
    print("fixture", root.name, flush=True)
    names = []
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(name, **args):
            reply = await client.call_tool(name, args)
            text = reply.content[0].text
            if reply.is_error or any(key in text for key in ("ESC_ABORT", "FOCUS_TIMEOUT", "USER_CONTROL")):
                raise AssertionError(text[:420])
            if name == "Batch" and "Batch 完成" not in text:
                raise AssertionError(text[:420])
            return text

        try:
            status = json.loads(await call("ControlStatus", start_task=True))
            assert status["build"].endswith(os.getenv("TEST_BUILD", "r10")) and status["state"] == "ready"
            os.startfile(root)
            for _ in range(75):
                await asyncio.sleep(.1)
                hwnd = gui.GetForegroundWindow()
                if (hwnd and gui.GetClassName(hwnd) == "CabinetWClass"
                        and root.name in gui.GetWindowText(hwnd)):
                    await asyncio.sleep(.65)
                    if gui.GetForegroundWindow() == hwnd and root.name in gui.GetWindowText(hwnd):
                        break
            else:
                raise AssertionError("Temporary Explorer window unavailable")
            handle = f"hwnd:{hwnd}"
            await call("WindowState", window=handle, query=root.name, max_nodes=60)

            async def batch(steps):
                assert gui.GetForegroundWindow() == hwnd and root.name in gui.GetWindowText(hwnd)
                return await call("Batch", window=handle, expect_window=root.name,
                                  steps=steps, return_to_client=False)

            started = time.monotonic()
            for i in range(20):
                prefix = []
                if i in (0, 7, 14):
                    mode = ("ctrl+shift+6", "ctrl+shift+2", "ctrl+shift+5")[i // 7]
                    prefix = [[mode], dict(op="wait", duration=.3)]
                new = ("测试", "MCP ", "组合 ABC ", "编号_")[i % 4] + f"{i:02}"
                report = await batch([*prefix, ["ctrl+shift+n"],
                                      dict(op="rename_item", rename_from="新建文件夹", text=new)])
                assert "verified=edit+selection" in report and (root / new).is_dir(), report
                if i % 5 == 4:
                    revised = new + " 改"
                    report = await batch([["f2"], dict(op="rename_item", rename_from=new, text=revised)])
                    assert "verified=edit+selection" in report and not (root / new).exists(), report
                    assert (root / revised).is_dir()
                    new = revised
                names.append(new)
                print(f"verified {i + 1}/20 {mode} {time.monotonic() - started:.3f}s", flush=True)
            assert {item.name for item in root.iterdir()} == set(names)
            await batch([["ctrl+w"]])
        finally:
            end = json.loads(await call("ControlStatus", release=True))
            print("released", end["state"], end["task"], flush=True)

    # Never recursively remove anything. On interruption preserve the fixture for inspection.
    for name in names:
        (root / name).rmdir()
    root.rmdir()


if __name__ == "__main__":
    asyncio.run(main())
