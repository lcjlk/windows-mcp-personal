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
        "WINDOWS_MCP_CLIENT": os.getenv("TEST_HOST", "chatgpt"),
        "ANONYMIZED_TELEMETRY": "false",
    }
    command = (
        server["command"]
        if "--installed" in sys.argv
        else sys.executable
    )
    params = StdioServerParameters(command=command, args=server["args"] if "--installed" in sys.argv else ["-m", "windows_mcp", *server["args"]], env=env)
    host = locate(os.getenv("TEST_HOST", "chatgpt"))
    assert host and host.tag == os.getenv("TEST_HOST", "chatgpt")
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(name, **kw):
            r = await client.call_tool(name, kw)
            msg = r.content[0].text
            ambiguous = name == "WindowState" and "[WINDOW_AMBIGUOUS]" in msg
            if (r.is_error and not ambiguous) or (name != "ControlStatus" and any(
                    tag in msg for tag in ("ESC_ABORT", "USER_CONTROL", "FOCUS_TIMEOUT"))):
                raise RuntimeError(msg[:160])
            if name != "ControlStatus":
                print(name, msg[:260], flush=True)
            return msg

        try:
            info = json.loads(await call("ControlStatus", start_task=True))
            print(
                info["build"], info["cooperative"], info["pointer_mode"], info["vision"], flush=True
            )
            assert (
                info["build"].endswith(os.getenv("TEST_BUILD", "r10")) and info["state"] == "ready"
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
                cached = await call("Screenshot", window=handle, vision_title=fixture.title,
                                    vision_query="只读出窗口内唯一按钮上的英文文字。")
                assert "open dialog" in cached.lower()
                stats = json.loads(await call("ControlStatus",details=True))
                assert stats["task"]["metrics"]["vision_cache_hits"] >= 1
            if "--switches" in sys.argv:
                gui.ShowWindow(fixture.other, 4)
                gui.SetWindowText(fixture.other, fixture.title)
                other = f"hwnd:{fixture.other}"
                assert "WINDOW_AMBIGUOUS" in await call("WindowState", window=fixture.title)
                start = time.monotonic()
                report = await call("Batch", window=handle, return_to_client=False,
                                    steps=[["right"], dict(op="switch", name=other),
                                           ["left"], dict(op="switch", name=handle)] * 10)
                print("40 switches and keys", round(time.monotonic() - start, 3), flush=True)
                assert "40/40" in report and gui.GetForegroundWindow() == fixture.root
                gui.ShowWindow(fixture.other, 0)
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
