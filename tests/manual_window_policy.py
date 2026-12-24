"""Manual Windows desktop integration test. Uses only its own temporary windows."""

import asyncio
import base64
import io
import json
import ctypes
import os
import sys
import tempfile
import threading
import time
import tomllib
import uuid
from pathlib import Path

import win32gui as gui
import win32api
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

title = "MCP Test " + uuid.uuid4().hex[:8]
dialog = title + " Dialog"
renamed = "Saved " + title
other_title = title.replace("MCP Test", "MCP Peer")
ready = threading.Event()
events = []
notifications = []


def fixture():
    global root, child, other, items, field

    def proc(hwnd, msg, wp, lp):
        if msg == 0x8001:
            gui.ShowWindow(other, 5)
            gui.SetForegroundWindow(other)
            return 0
        if msg == 0x8002:
            gui.SetFocus(field)
            return 0
        if msg == 273:
            if wp & 0xFFFF == 104:
                return 0
            if wp & 0xFFFF == 103:
                notifications.append(wp >> 16)
                return 0
            events.append(wp)
            if wp == 101:
                gui.EnableWindow(root, False)
                gui.ShowWindow(child, 5)
                gui.SetForegroundWindow(child)
            if wp == 102:
                gui.EnableWindow(root, True)
                gui.SetWindowText(other, renamed)
                gui.ShowWindow(other, 4)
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
    root = gui.CreateWindow(title, title, 0xCF0000, 300, 300, 510, 290, 0, 0, 0, None)
    other = gui.CreateWindow(title, other_title, 0xCF0000, 900, 300, 360, 200, 0, 0, 0, None)
    child = gui.CreateWindow(title, dialog, 0xCF0000, 420, 355, 430, 220, root, 0, 0, None)
    for parent, label, idx in [(root, "Open dialog", 101), (child, "Return", 102)]:
        gui.CreateWindow("Button", label, 0x50000000, 50, 50, 230, 70, parent, idx, 0, None)
    items = gui.CreateWindow("ListBox", "", 0x50800001, 50, 145, 260, 60, root, 103, 0, None)
    gui.SendMessage(items, 0x180, 0, "Sample item")
    field = gui.CreateWindow("Edit", "", 0x50800080, 15, 210, 240, 25, root, 104, 0, None)
    gui.ShowWindow(root, 5)
    if gui.GetForegroundWindow() != root:
        try:
            gui.SetForegroundWindow(root)
        except gui.error:
            gui.FlashWindow(root, True)
            print("Awaiting foreground for test fixture",root,flush=True)
    while gui.GetForegroundWindow() != root:
        if gui.PumpWaitingMessages():
            return
        time.sleep(.025)
    ready.set()
    gui.PumpMessages()


async def main():
    ctypes.windll.user32.SetProcessDPIAware()
    env = dict(
        os.environ,
        WINDOWS_MCP_CONTROL="true",
        WINDOWS_MCP_POINTER="virtual",
        WINDOWS_MCP_COOPERATIVE="1",
        WINDOWS_MCP_PROGRESS="1",
        WINDOWS_MCP_CAPTURE_POINTER="1",
        WINDOWS_MCP_CLIENT="off",
        ANONYMIZED_TELEMETRY="false",
        WINDOWS_MCP_DISABLE_FLASH="1",
    )
    command = sys.executable
    args = [
        "-m",
        "windows_mcp",
        "serve",
        "--transport",
        "stdio",
        "--tools",
        "Batch,WindowState,Screenshot,Snapshot",
    ]
    if "--installed" in sys.argv:
        cfg = tomllib.loads((Path.home() / ".codex" / "config.toml").read_text("utf-8-sig"))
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
            if name != "ControlStatus" and any(tag in result.content[0].text for tag in
                    ("ESC_ABORT", "USER_CONTROL", "FOCUS_TIMEOUT")):
                raise RuntimeError(result.content[0].text[:120])
            if name == "WindowState" and kw.get("include_screenshot"):
                data = next(block.data for block in result.content if block.type == "image")
                with Image.open(io.BytesIO(base64.b64decode(data))) as im:
                    assert abs(im.width/im.height - 510/290) < .02
                    assert min(im.convert("RGB").getpixel((int(im.width*.76), int(im.height*.63)))) > 230
            msg = result.content[0].text
            print(name, msg[:580], flush=True)
            return msg

        status = await call("ControlStatus", details=True)
        assert '"cooperative":true' in status.replace(" ", "")
        assert json.loads(status)["build"].endswith(os.getenv("TEST_BUILD", "r10"))
        assert json.loads(status)["notice"]["layout"] == "top_center"
        consent = json.loads(status)["consent_countdown_seconds"]
        print("consent countdown seconds", consent, flush=True)
        threading.Thread(target=fixture, daemon=True).start()
        assert ready.wait(40)
        try:
            await call("WindowState", window=title, max_nodes=8)
            start = gui.GetCursorPos()

            def click(hwnd):
                return dict(op="click", loc=list(gui.ClientToScreen(hwnd, (160, 85))))

            steps = [
                click(root),
                dict(op="await_window", name=dialog),
                dict(op="wait", duration=1),
                click(child),
                dict(op="await_window", name=renamed),
                dict(op="wait", duration=0.8),
            ]
            started = time.monotonic()
            task = asyncio.create_task(
                call(
                    "Batch",
                    window=title,
                    steps=steps,
                    return_to_client=False,
                    screenshot_after=False,
                )
            )
            proof = False
            while not task.done():
                markers = []
                gui.EnumWindows(
                    lambda h, _: (
                        markers.append(h)
                        if gui.GetWindowText(h) == "MCP 虚拟指针" and gui.IsWindowVisible(h)
                        else None
                    ),
                    None,
                )
                marker = next(iter(markers), 0)
                if marker and gui.IsWindowVisible(marker) and events == [101, 102] and not proof:
                    await asyncio.sleep(0.14)
                    proof = bool(gui.IsWindowVisible(marker))
                    panels = []
                    def collect(h, _):
                        if not gui.IsWindowVisible(h):
                            return
                        name = gui.GetClassName(h)
                        if ((name.startswith("WindowsMCPControl_") and "_notice_" in name)
                                or gui.GetWindowText(h) == "Windows MCP Personal · 进度"):
                            panels.append(h)
                    gui.EnumWindows(collect, None)
                    assert len(panels) == 1, panels
                    panel = panels[0]
                    assert "progress_notice" in gui.GetClassName(panel)
                    work = win32api.GetMonitorInfo(win32api.MonitorFromWindow(root, 2))["Work"]
                    x, y, r, b = gui.GetWindowRect(panel)
                    print("single visible panel", (x, y, r, b), "work area", work, flush=True)
                    assert abs(x+r-work[0]-work[2]) <= 1
                    assert work[0] <= x < r <= work[2] and work[1] <= y < b <= work[3]
                    assert y-work[1] < (work[3]-work[1]) * .05
                    assert gui.GetWindowLong(panel, -20) & 0x08000020 == 0x08000020
                await asyncio.sleep(0.03)
            result = await task
            print("initial batch elapsed", round(time.monotonic()-started, 3), flush=True)
            print(
                "events",
                events,
                "pointer visible",
                proof,
                "cursor unchanged",
                gui.GetCursorPos() == start,
            )
            assert (
                "6/6" in result and events == [101, 102] and proof and gui.GetCursorPos() == start
            )
            handle = f"hwnd:{root}"
            status = await call("ControlStatus", details=True)
            assert '"visible":1' in status.replace(" ", "") and "physical_esc" in status
            assert "WINDOW_AMBIGUOUS" in await call("WindowState", window=renamed)
            gui.SetWindowText(other, other_title)
            gui.ShowWindow(other, 0)
            assert "WINDOW_REQUIRED" in await call("Screenshot")
            assert "WINDOW_ONLY" in await call("Screenshot", window=handle, region=[10, 10, 90, 90])
            assert "WINDOW_ONLY" in await call("Screenshot", window=handle, display=[0])
            assert "WINDOW_ONLY" in await call(
                "Batch",
                window=handle,
                steps=[click(root)],
                region=[10, 10, 90, 90],
                screenshot_after=True,
            )
            assert "steps[1][0]" in await call(
                "Batch", window=handle, steps=[click(root), ["badkeyname"]]
            )
            assert events == [101, 102]
            # Cover the white client area with a second topmost black window.
            # A desktop crop would include this rectangle.
            cover = gui.CreateWindowEx(
                0x08000008, "Static", "MCP 虚拟指针", 0x90000004, 645, 450, 115, 75, 0, 0, 0, None
            )
            assert gui.IsWindowVisible(cover)
            assert "WINDOW_ONLY" in await call("Screenshot", window=f"hwnd:{cover}")
            with tempfile.TemporaryDirectory() as temp:
                for tool, extra in [
                    ("Screenshot", {}),
                    ("Snapshot", dict(use_vision=True, use_ui_tree=False)),
                    (
                        "Batch",
                        dict(
                            steps=[[dict(op="wait", duration=0.1)]],
                            screenshot_after=True,
                            return_to_client=False,
                        ),
                    ),
                ]:
                    path = Path(temp) / (tool + ".png")
                    msg = await call(tool, window=handle, save_path=str(path), **extra)
                    assert path.exists(), msg
                    with Image.open(path) as img:
                        left, top, right, bottom = gui.GetWindowRect(root)
                        assert img.size == (right - left, bottom - top), img.size
                        assert img.convert("RGB").getpixel((390, 183)) == (255, 255, 255)
                        print(tool, "full window", img.size, "overlay excluded")
                msg = await call("WindowState", window=handle, include_screenshot=True)
                assert "Origin=" in msg, msg
                print("WindowState full window returned")
            gui.DestroyWindow(cover)
            report = await call("Batch", window=handle, steps=[["esc"], dict(op="wait",duration=.4)],
                                return_to_client=False)
            assert "2/2" in report and gui.GetForegroundWindow() == root
            blocked = await call(
                "Batch",
                window=renamed,
                steps=[
                    dict(op="wait", duration=0.05),
                    dict(op="await_window", name="missing-" + title, timeout=0.25),
                    click(root),
                ],
                return_to_client=False,
                screenshot_after=False,
            )
            assert "WINDOW_TIMEOUT" in blocked and events == [101, 102]
            task = asyncio.create_task(
                call(
                    "Batch",
                    window=renamed,
                    steps=[dict(op="wait", duration=0.65), dict(op="wait", duration=0.1)],
                    return_to_client=False,
                    screenshot_after=False,
                )
            )
            await asyncio.sleep(0.25)
            gui.PostMessage(root, 0x8001, 0, 0)
            await asyncio.sleep(0.2)
            assert gui.GetForegroundWindow() != root
            report = await task
            assert "[RESUMED] 1" in report and gui.GetForegroundWindow() == root
            report = await call(
                "Batch",
                window=renamed,
                steps=[
                    dict(op="switch", name=other_title),
                    dict(op="wait", duration=0.1),
                    dict(op="ensure_window", name=renamed, launch=False),
                    dict(op="wait", duration=0.1),
                ],
                return_to_client=False,
                screenshot_after=False,
            )
            assert "4/4" in report and gui.GetForegroundWindow() == root
            msg = await call(
                "Batch",
                window=handle,
                steps=[
                    dict(op="click", clicks=2, loc=list(gui.ClientToScreen(items, (30, 8)))),
                    dict(op="wait", duration=0.3),
                ],
                return_to_client=False,
            )
            print("listbox notification", notifications)
            assert "2/2" in msg and notifications.count(2) == 1
            # Minimize only our own test window. No external keyboard or system mouse.
            gui.ShowWindow(root, 6)
            assert gui.IsIconic(root)
            msg = await call("Batch", window=handle, steps=[dict(op="wait", duration=.1)],
                             return_to_client=False, state_query="Open dialog")
            assert "1/1" in msg and "Open dialog" in msg and "rev=" in msg
            assert not gui.IsIconic(root) and gui.GetForegroundWindow() == root
            for automatic in (True, False):
                steps = [click(root), dict(op="await_window", name=dialog), click(child)]
                if not automatic:
                    steps.append(dict(op="await_parent"))
                steps.append(dict(op="wait", duration=.1))
                msg = await call("Batch", window=handle, steps=steps, return_to_client=False,
                                 state_query="Open dialog", wait_settled=True, screenshot_after=True,
                                 inline_max_bytes=300000)
                assert ("4/4" if automatic else "5/5") in msg and "Open dialog" in msg
                assert ("[PARENT]" if automatic else "await_parent") in msg and "Origin=" in msg
                assert gui.GetForegroundWindow() == root
                gui.SetWindowText(other, other_title)
                gui.ShowWindow(other, 0)
            # Simulate a real provider accepting Ctrl+V but silently truncating
            # the content. This must stop before the next button is invoked.
            gui.SendMessage(root, 0x8002, 0, 0)
            gui.SendMessage(field, 0xC5, 3, 0)  # EM_SETLIMITTEXT
            before = list(events)
            blocked = await call("Batch", window=handle, return_to_client=False, stop_on_error=False,
                                 steps=[dict(op="paste", text="123456", verify_timeout=.3),click(root)])
            assert "PASTE_UNCONFIRMED" in blocked and events == before and gui.GetWindowText(field) == "123"
            gui.SendMessage(field, 0xC5, 200, 0)
            ok = await call("Batch", window=handle, return_to_client=False,
                            steps=[dict(op="paste", text="已核验", clear=True)])
            assert "verified=edit" in ok and gui.GetWindowText(field) == "已核验"
            # Lose focus between two steps, as in a split menu sequence.
            task = asyncio.create_task(call("Batch", window=handle, return_to_client=False,
                                           steps=[dict(op="wait", duration=.7), ["c", "2"]]))
            await asyncio.sleep(.25)
            gui.PostMessage(root,0x8001,0,0)
            await asyncio.sleep(.22)
            assert gui.GetForegroundWindow()==other
            stopped=await task
            assert "CONTEXT_LOST" in stopped and gui.GetForegroundWindow()==root
            assert gui.GetWindowText(field)=="已核验"
            gui.ShowWindow(other,0)
            stats = json.loads(await call("ControlStatus", details=True))["metrics"]
            print("metrics", stats, flush=True)
            assert stats["parent_returns"] == 2 and stats["restores"] >= 1
            assert stats["virtual_double_clicks"] == 1 and stats["images"] >= 6
            assert events == [101, 102] * 3
            report = await call(
                "Batch",
                window=renamed,
                steps=[
                    dict(op="switch", name=renamed),
                    click(root),
                    dict(op="wait", duration=0.1),
                    click(root),
                ],
                return_to_client=False,
                screenshot_after=False,
            )
            assert "POPUP_FOCUS" in report and events == [101, 102] * 3 + [101]
        finally:
            gui.PostMessage(root, 16, 0, 0)
            release = await call("ControlStatus", release=True)
            assert '"visible":0' in release.replace(" ", "")
            await asyncio.sleep(0.25)
            released = await call("ControlStatus", details=True)
            assert '"visible":0' in released.replace(" ", "")


if __name__ == "__main__":
    asyncio.run(main())
