"""Smoke test an isolated blank Excel instance through the installed MCP. Never save."""
import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib
import winreg

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import win32gui as gui
import win32process


async def main():
    config = tomllib.loads((Path.home() / ".codex/config.toml").read_text("utf-8-sig"))
    server = config["mcp_servers"]["windows-mcp-personal"]
    env = {**os.environ, **server["env"], "WINDOWS_MCP_CLIENT": "off"}
    assert env["WINDOWS_MCP_POINTER"] == "virtual" and env["WINDOWS_MCP_COOPERATIVE"] == "1"
    params = StdioServerParameters(command=server["command"], args=server["args"], env=env)
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\excel.exe"
    excel = winreg.QueryValue(winreg.HKEY_LOCAL_MACHINE, key)
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(name, **args):
            reply = await client.call_tool(name, args)
            text = reply.content[0].text
            print(name, text[:500], flush=True)
            assert not reply.is_error and "ESC_ABORT" not in text and "FOCUS_TIMEOUT" not in text
            return text

        try:
            status = json.loads(await call("ControlStatus"))
            assert status["build"] == "coop-3.15.8-r8"
            proc = subprocess.Popen([excel, "/x"])
            pid = proc.pid

            def ours(h):
                return (h and gui.IsWindow(h) and gui.GetClassName(h) == "XLMAIN"
                        and win32process.GetWindowThreadProcessId(h)[1] == pid)

            for _ in range(100):
                await asyncio.sleep(.15)
                hwnd = gui.GetForegroundWindow()
                if ours(hwnd):
                    await asyncio.sleep(1)
                    if gui.GetForegroundWindow() == hwnd and ours(hwnd):
                        break
            else:
                raise AssertionError("No isolated Excel window")
            handle = f"hwnd:{hwnd}"
            state = await call("WindowState", window=handle, query="空白工作簿", max_nodes=350)
            if gui.GetWindowText(hwnd) == "Excel":
                hits = re.findall(r"\[#(\d+)\] ListItem '空白工作簿'", state)
                assert len(hits) == 1
                rev = int(re.search(r"rev=(\d+)", state)[1])
                msg = await call("Batch", window=handle, return_to_client=False, steps=[
                    dict(op="click_idx", index=int(hits[0]), rev=rev), dict(op="wait", duration=1.5)])
                assert "2/2" in msg
            title = gui.GetWindowText(hwnd)
            assert ours(hwnd) and re.fullmatch(r"(工作簿|Book)\d+ - Excel", title), title
            report = await call("Batch", window=handle, steps=[
                ["f12"], dict(op="await_window", name="另存为", timeout=6), ["esc"],
                dict(op="await_parent", timeout=4), dict(op="wait", duration=.2)],
                state_query="文件", screenshot_after=True, wait_settled=True, inline_max_bytes=400000,
                return_to_client=False)
            assert "5/5" in report and "Origin=" in report and "await_parent" in report
            assert gui.GetForegroundWindow() == hwnd and ours(hwnd) and gui.GetWindowText(hwnd) == title
            print("Excel dialog returned to the original HWND.", flush=True)
            await call("Batch", window=handle, steps=[["alt+f4"]], return_to_client=False)
            await asyncio.sleep(.65)
            assert not ours(hwnd)
        finally:
            await call("ControlStatus", release=True)


if __name__ == "__main__":
    asyncio.run(main())
