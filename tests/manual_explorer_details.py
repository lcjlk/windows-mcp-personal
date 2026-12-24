"""Installed MCP smoke test. Only open a uniquely named empty temporary subfolder."""
import asyncio
import json
import os
from pathlib import Path
import re
import tempfile
import tomllib
import uuid

import win32gui as gui
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    config = tomllib.loads((Path.home() / ".codex/config.toml").read_text("utf-8-sig"))
    server = config["mcp_servers"]["windows-mcp-personal"]
    env = {**os.environ, **server["env"], "WINDOWS_MCP_CLIENT": "off"}
    assert env["WINDOWS_MCP_POINTER"] == "virtual" and env["WINDOWS_MCP_COOPERATIVE"] == "1"
    params = StdioServerParameters(command=server["command"], args=server["args"], env=env)
    with tempfile.TemporaryDirectory(prefix="MCPRow-") as folder:
        root = Path(folder)
        child = root / ("OpenOnce-" + uuid.uuid4().hex[:10])
        child.mkdir()
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()

            async def call(name, **args):
                reply = await client.call_tool(name, args)
                text = reply.content[0].text
                print(name, text[:640], flush=True)
                assert not reply.is_error and "ESC_ABORT" not in text and "FOCUS_TIMEOUT" not in text
                return text

            try:
                assert "coop-3.15.8-r8" in await call("ControlStatus")
                os.startfile(folder)
                for _ in range(75):
                    await asyncio.sleep(.1)
                    hwnd = gui.GetForegroundWindow()
                    if (hwnd and gui.GetClassName(hwnd) == "CabinetWClass"
                            and root.name in gui.GetWindowText(hwnd)):
                        await asyncio.sleep(.8)
                        if (gui.GetForegroundWindow() == hwnd and gui.IsWindowVisible(hwnd)
                                and root.name in gui.GetWindowText(hwnd)):
                            break
                else:
                    raise AssertionError("temporary Explorer window unavailable")
                handle = f"hwnd:{hwnd}"
                await call("WindowState", window=handle, query=child.name, max_nodes=500)
                before_view = gui.GetCursorPos()
                state = await call("Batch", window=handle, return_to_client=False,
                                   steps=[["ctrl+shift+6"], dict(op="wait", duration=.5)],
                                   state_query=child.name, state_max_nodes=500)
                hits = re.findall(r"\[#(\d+)\] (?:ListItem|DataItem) '" + child.name + "'", state)
                assert len(hits) == 1 and "2/2" in state
                rev = int(re.search(r"rev=(\d+)", state)[1])
                start = gui.GetCursorPos()
                report = await call("Batch", window=handle, return_to_client=False, steps=[
                    dict(op="click_idx", index=int(hits[0]), rev=rev, clicks=2),
                    dict(op="await_window", name=handle), dict(op="wait", duration=.65)])
                assert "3/3" in report
                assert gui.GetForegroundWindow() == hwnd and child.name in gui.GetWindowText(hwnd)
                end = gui.GetCursorPos()
                print("Cursor stable during consent/view:", before_view == start,
                      "during double-click:", start == end, flush=True)
                assert end == start
                print("Verified single open in Details view. Cursor unchanged.", flush=True)
                assert json.loads(await call("ControlStatus"))["metrics"]["virtual_double_clicks"] == 1
                await call("Batch", window=handle, expect_window=child.name,
                           return_to_client=False, steps=[["ctrl+w"]])
            finally:
                await call("ControlStatus", release=True)


if __name__ == "__main__":
    asyncio.run(main())
