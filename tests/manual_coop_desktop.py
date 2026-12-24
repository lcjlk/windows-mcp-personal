"""Manual Windows desktop integration test. Uses only its own temporary windows."""
import asyncio
import ctypes
import os
import sys
import threading
import tomllib
import uuid
from pathlib import Path

import win32gui as gui
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import ImageGrab

title = "MCP Test " + uuid.uuid4().hex[:8]
dialog = title + " Dialog"
renamed = "Saved " + title
other_title = title.replace("MCP Test", "MCP Peer")
ready = threading.Event()
events = []


def fixture():
    global root, child
    def proc(hwnd, msg, wp, lp):
        if msg == 0x8001:
            gui.ShowWindow(other, 5)
            gui.SetForegroundWindow(other)
            return 0
        if msg == 273:
            events.append(wp)
            if wp == 101:
                gui.EnableWindow(root, False)
                gui.ShowWindow(child, 5)
                gui.SetForegroundWindow(child)
            if wp == 102:
                gui.EnableWindow(root, True)
                gui.SetWindowText(root, renamed)
                gui.ShowWindow(child, 0)
                gui.SetForegroundWindow(root)
            return 0
        if msg == 2 and hwnd == root:
            gui.PostQuitMessage(0)
        return gui.DefWindowProc(hwnd, msg, wp, lp)

    wc = gui.WNDCLASS()
    wc.lpszClassName = title
    wc.lpfnWndProc = proc
    wc.hbrBackground = 6
    gui.RegisterClass(wc)
    root = gui.CreateWindow(title, title, 0xcf0000, 300, 300, 510, 290, 0, 0, 0, None)
    other = gui.CreateWindow(title, other_title, 0xcf0000, 900, 300, 360, 200, 0, 0, 0, None)
    child = gui.CreateWindow(title, dialog, 0xcf0000, 420, 355, 430, 220, root, 0, 0, None)
    for parent, label, idx in [(root, "Open dialog", 101), (child, "Return", 102)]:
        gui.CreateWindow("Button", label, 0x50000000, 50, 50, 230, 70, parent, idx, 0, None)
    gui.ShowWindow(root, 5)
    gui.SetForegroundWindow(root)
    ready.set()
    gui.PumpMessages()


async def main():
    ctypes.windll.user32.SetProcessDPIAware()
    env = dict(os.environ, WINDOWS_MCP_CONTROL="true", WINDOWS_MCP_POINTER="virtual",
               WINDOWS_MCP_COOPERATIVE="1", WINDOWS_MCP_PROGRESS="1",
               WINDOWS_MCP_CAPTURE_POINTER="1", WINDOWS_MCP_CLIENT="off",
               ANONYMIZED_TELEMETRY="false", WINDOWS_MCP_DISABLE_FLASH="1")
    command = sys.executable
    args = ["-m", "windows_mcp", "serve", "--transport", "stdio", "--tools", "Batch,WindowState"]
    if "--installed" in sys.argv:
        cfg = tomllib.loads((Path.home()/".codex"/"config.toml").read_text("utf-8-sig"))
        server = cfg["mcp_servers"]["windows-mcp-personal"]
        command, args = server["command"], server["args"]
        env = dict(os.environ, **server["env"])
        env["WINDOWS_MCP_CLIENT"] = "off"
        assert env["WINDOWS_MCP_POINTER"] == "virtual" and env["WINDOWS_MCP_COOPERATIVE"] == "1"
    params = StdioServerParameters(command=command, args=args, env=env)
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()
        async def call(name, **kw):
            result = await client.call_tool(name, kw)
            msg = result.content[0].text
            print(name, msg[:430], flush=True)
            return msg

        status = await call("ControlStatus")
        assert '"cooperative":true' in status.replace(" ", "")
        threading.Thread(target=fixture, daemon=True).start()
        assert ready.wait(4)
        try:
            await call("WindowState", window=title, max_nodes=8)
            start = gui.GetCursorPos()
            def click(hwnd):
                return dict(op="click", loc=list(gui.ClientToScreen(hwnd, (160, 85))))
            steps = [click(root), dict(op="await_window", name=dialog),
                     dict(op="wait", duration=1), click(child),
                     dict(op="await_window", name=renamed), dict(op="wait", duration=.8)]
            task = asyncio.create_task(call("Batch", window=title, steps=steps,
                                            return_to_client=False, screenshot_after=False))
            proof = False
            while not task.done():
                marker = gui.FindWindow("Static", "MCP 虚拟指针")
                if marker and gui.IsWindowVisible(marker) and events == [101, 102] and not proof:
                    await asyncio.sleep(.14)
                    im = ImageGrab.grab(bbox=(285, 285, 875, 610))
                    proof = sum(n for n,(r,g,b) in im.getcolors(200000) if r > 240 and 125 < g < 175 and b < 35) > 100
                    if proof:
                        im.save("pointer-proof.png")
                await asyncio.sleep(.03)
            result = await task
            print("events", events, "pointer visible", proof, "cursor unchanged", gui.GetCursorPos()==start)
            assert "6/6" in result and events == [101, 102] and proof and gui.GetCursorPos()==start
            blocked = await call("Batch", window=renamed, steps=[dict(op="wait", duration=.05),
                dict(op="await_window", name="missing-"+title, timeout=.25),click(root)],
                return_to_client=False, screenshot_after=False)
            assert "WINDOW_TIMEOUT" in blocked and events == [101,102]
            task = asyncio.create_task(call("Batch", window=renamed, steps=[
                dict(op="wait", duration=.65), dict(op="wait", duration=.1)],
                return_to_client=False, screenshot_after=False))
            await asyncio.sleep(.25)
            gui.PostMessage(root, 0x8001, 0, 0)
            await asyncio.sleep(.2)
            assert gui.GetForegroundWindow() != root
            report = await task
            assert "[RESUMED] 1" in report and gui.GetForegroundWindow() == root
            report = await call("Batch", window=renamed, steps=[
                dict(op="switch", name=other_title), dict(op="wait", duration=.1),
                dict(op="ensure_window", name=renamed, launch=False), dict(op="wait", duration=.1)],
                return_to_client=False, screenshot_after=False)
            assert "4/4" in report and gui.GetForegroundWindow() == root
            report = await call("Batch", window=renamed, steps=[
                dict(op="switch", name=renamed), click(root),
                dict(op="wait", duration=.1), click(root)],
                return_to_client=False, screenshot_after=False)
            assert "POPUP_FOCUS" in report and events == [101,102,101]
        finally:
            gui.PostMessage(root, 16, 0, 0)
            await call("ControlStatus", release=True)


if __name__ == "__main__":
    asyncio.run(main())
