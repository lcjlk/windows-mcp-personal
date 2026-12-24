"""Real stdio, real foreground and idle timer. No injected desktop input."""

import asyncio
import json
import os
from pathlib import Path
import sys
import threading
import time
import tomllib

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import win32gui as gui
import manual_window_policy as fixture
from windows_mcp.desktop.ai_client import Client, locate


async def main():
    server = tomllib.loads((Path.home() / ".codex/config.toml").read_text("utf-8-sig"))[
        "mcp_servers"
    ]["windows-mcp-personal"]
    env = {
        **os.environ,
        **server["env"],
        "WINDOWS_MCP_CLIENT": "chatgpt",
        "ANONYMIZED_TELEMETRY": "false",
    }
    command = (
        server["command"]
        if "--installed" in sys.argv
        else str(Path(".venv/Scripts/windows-mcp.exe").resolve())
    )
    params = StdioServerParameters(command=command, args=server["args"], env=env)
    host = locate("chatgpt")
    assert host and host.tag == "chatgpt"
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(name, **kw):
            r = await client.call_tool(name, kw)
            msg = r.content[0].text
            assert not r.is_error and "ESC_ABORT" not in msg, msg
            if name != "ControlStatus":
                print(name, msg[:260], flush=True)
            return msg

        try:
            info = json.loads(await call("ControlStatus", start_task=True))
            print(
                info["build"], info["cooperative"], info["pointer_mode"], info["vision"], flush=True
            )
            assert (
                info["build"].endswith("r8")
                and info["cooperative"]
                and info["pointer_mode"] == "virtual"
            )
            threading.Thread(target=fixture.fixture, daemon=True).start()
            assert fixture.ready.wait(45)
            await asyncio.sleep(0.4)
            handle = f"hwnd:{fixture.root}"
            assert gui.GetForegroundWindow() == fixture.root
            await call("WindowState", window=handle)
            # This window contains only our public dummy labels and no user data.
            if "--vision" in sys.argv:
                observation = await call(
                    "Screenshot",
                    window=handle,
                    vision_title=fixture.title,
                    vision_query="只读出窗口内唯一按钮上的英文文字。",
                )
                assert "open dialog" in observation.lower() and "Vision=ON" in observation
            start = time.monotonic()
            if "--short" not in sys.argv:
                report = await call(
                    "Batch",
                    window=handle,
                    return_to_client=False,
                    steps=[dict(op="wait", duration=0.55)] * 72,
                )
                print("72-step wait", round(time.monotonic() - start, 3), flush=True)
                assert "72/72" in report and gui.GetForegroundWindow() == fixture.root
            gui.SendMessage(fixture.root, 0x8002, 0, 0)
            gui.SetWindowText(fixture.field, "ABCDE")
            gui.SendMessage(fixture.field, 0xB1, 0, 0)
            report = await call("Batch", window=handle, return_to_client=False, steps=[["right"]])
            assert "1/1" in report and gui.SendMessage(fixture.field, 0xB0, 0, 0) == 65537
            info = json.loads(await call("ControlStatus"))
            assert not info["timing"]["lease_expirations"] and info["state"] == "ai"
            start = time.monotonic()
            task = asyncio.create_task(call("Wait", duration=9.1))
            await asyncio.sleep(7.35)
            await call("WindowState", window=handle, query="Open dialog")
            while not task.done() and gui.GetForegroundWindow() in (0, fixture.root):
                await asyncio.sleep(0.01)
            switched = time.monotonic() - start
            await task
            after = json.loads(await call("ControlStatus"))
            print(
                "return",
                round(switched, 3),
                after["timing"]["events"][-3:],
                gui.GetForegroundWindow(),
                host.hwnd,
                flush=True,
            )
            assert gui.GetForegroundWindow() == host.hwnd and Client.read(host.hwnd) == host
            assert 7.9 <= switched < 9
            assert after["metrics"]["auto_returns"] == 1
        finally:
            status = json.loads(await call("ControlStatus", release=True))
            print("release", status["state"], status["notice"], status["task"], flush=True)
            if fixture.ready.is_set():
                gui.PostMessage(fixture.root, 16, 0, 0)


if __name__ == "__main__":
    asyncio.run(main())
