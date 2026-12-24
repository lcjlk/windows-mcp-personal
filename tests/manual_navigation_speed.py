"""Real stdio Batch navigation in a private Win32 edit field. No user documents."""

import asyncio
import json
import os
from pathlib import Path
import statistics
import threading
import time
import tomllib

import win32gui as gui
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import manual_window_policy as test


async def measure(command, server):
    params = StdioServerParameters(
        command=command,
        args=server["args"],
        env={**os.environ, **server["env"], "WINDOWS_MCP_CLIENT": "off"},
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(name, **args):
            reply = await client.call_tool(name, args)
            text = reply.content[0].text
            assert not reply.is_error and "ESC_ABORT" not in text, text
            return text

        stamp = json.loads(await call("ControlStatus"))["build"]
        handle = f"hwnd:{test.root}"
        try:
            await call("WindowState", window=handle)
            gui.SetWindowText(test.field, "ABCDEFGHIJKLMNOPQRSTUVWXYZ")
            gui.SendMessage(test.root, 0x8002, 0, 0)
            times = []
            for _ in range(3):
                assert gui.GetForegroundWindow() == test.root
                gui.SendMessage(test.field, 0xB1, 0, 0)
                start = time.perf_counter()
                report = await call(
                    "Batch", window=handle, steps=[["right"] * 24], return_to_client=False
                )
                times.append(round(time.perf_counter() - start, 3))
                assert "24/24" in report, report
                assert gui.SendMessage(test.field, 0xB0, 0, 0) == (24 << 16) + 24
            print(stamp, times, "median", statistics.median(times), flush=True)
        finally:
            await call("ControlStatus", release=True)


async def main():
    server = tomllib.loads((Path.home() / ".codex/config.toml").read_text("utf-8-sig"))[
        "mcp_servers"
    ]["windows-mcp-personal"]
    threading.Thread(target=test.fixture, daemon=True).start()
    assert test.ready.wait(40)
    try:
        await measure(server["command"], server)
        await measure(str(Path(".venv/Scripts/windows-mcp.exe").resolve()), server)
    finally:
        gui.PostMessage(test.root, 16, 0, 0)


if __name__ == "__main__":
    asyncio.run(main())
