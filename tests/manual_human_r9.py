"""Opt-in physical-input check. Only a disposable test panel and a waiting Batch."""

import asyncio
import json
import os
from pathlib import Path
import sys
import time
import tkinter as tk
import tomllib
import uuid

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import win32gui as gui


async def main():
    cfg = tomllib.loads((Path.home() / ".codex/config.toml").read_text("utf-8-sig"))
    server = cfg["mcp_servers"]["windows-mcp-personal"]
    env = {**os.environ, **server["env"], "WINDOWS_MCP_CLIENT": "off"}
    cmd = sys.executable
    args = ["-m", "windows_mcp", *server["args"]]
    if "--installed" in sys.argv:
        cmd, args = server["command"], server["args"]
        env.pop("PYTHONPATH", None)
    params = StdioServerParameters(command=cmd, args=args, env=env)
    root = None
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def status(**options):
            reply = await client.call_tool("ControlStatus", dict(details=True, **options))
            return json.loads(reply.content[0].text)

        try:
            info = await status(start_task=True)
            assert info["build"].endswith(os.getenv("TEST_BUILD", "r10")) and info["cooperative"] and info["pointer_mode"] == "virtual"
            assert info["timing"]["wait_mode"] == "intervention"
            if info["state"] != "ready":
                print("Not started", info["state"], flush=True)
                return
            root = tk.Tk()
            title = "Windows MCP  ·  r10 协作验证  " + uuid.uuid4().hex[:5]
            root.title(title)
            root.configure(bg="#11233e")
            root.geometry(f"760x340+{max(0,(root.winfo_screenwidth()-760)//2)}+"
                          f"{max(0,(root.winfo_screenheight()-340)//2)}")
            root.resizable(False, False)
            label = tk.Label(root, text="即将开始，请稍候", font=("Microsoft YaHei UI", 22, "bold"),
                             fg="white", bg="#11233e")
            label.pack(pady=36)
            pad = tk.Label(root, text="请先不要点击", font=("Microsoft YaHei UI", 17),
                           bg="#a6c8ff", fg="#142b4b", width=38, height=3)
            pad.pack()
            note = tk.Label(root, text="仅测试窗口。实体 Esc 随时停止。", font=("Microsoft YaHei UI", 12),
                            fg="#b9cbea", bg="#11233e")
            note.pack(pady=17)
            root.update()
            hwnd = gui.GetAncestor(root.winfo_id(), 2)
            if gui.GetForegroundWindow() != hwnd:
                try:
                    gui.SetForegroundWindow(hwnd)
                except gui.error:
                    pass
            state = {"count": 0, "down": False, "last": 0, "held": 0}
            def press(event):
                state["down"] = True
                state["last"] = time.monotonic()
                if state["count"] >= 6:
                    state["held"] = state["last"]

            def release(event):
                state["down"] = False
                state["last"] = time.monotonic()
                state["count"] += 1

            for _ in range(12):
                root.update()
                await asyncio.sleep(.04)
            assert gui.GetForegroundWindow() == hwnd and gui.GetWindowText(hwnd) == title
            start = time.monotonic()
            async def wait_steps(n):
                reply = await client.call_tool("Batch", dict(
                    window=f"hwnd:{hwnd}", steps=[dict(op="wait", duration=1)] * n, return_to_client=False))
                text = reply.content[0].text
                print("batch", round(time.monotonic()-start, 3), text[:175], flush=True)
                return text

            task = asyncio.create_task(wait_steps(58))
            pad.bind("<ButtonPress-1>", press)
            pad.bind("<ButtonRelease-1>", release)
            while not task.done():
                elapsed = time.monotonic()-start
                n = state["count"]
                quiet = time.monotonic()-state["last"]
                if elapsed > 1 and n < 6:
                    if state["down"] or quiet < 4:
                        label.config(text=f"已点击 {n} 次，稍等 {max(0,4-quiet):.1f} 秒")
                        pad.config(text="请松开，等待绿色提示", bg="#a6c8ff")
                    else:
                        label.config(text=f"第 {n+1} / 6 次单击")
                        pad.config(text="请在绿色区域单击一次", bg="#75efc4")
                elif n >= 6 and quiet >= 4 and not state["down"]:
                    label.config(text="接下来测试 15 秒超时")
                    pad.config(text="请按住这里，看到松开提示再松手", bg="#ffc981")
                elif state["held"] and state["down"]:
                    label.config(text=f"请继续按住  {time.monotonic()-state['held']:.1f} 秒")
                    pad.config(text="等待超时信号", bg="#ffc981")
                elif n >= 6:
                    label.config(text="等待第六次恢复")
                    pad.config(text="请稍候", bg="#a6c8ff")
                root.update()
                await asyncio.sleep(.035)
            result = await task
            if "FOCUS_TIMEOUT" not in result or "ESC_ABORT" in result or "USER_CONTROL" in result:
                return
            label.config(text="等待已超时，请松开鼠标")
            pad.config(text="松开后请等下一条提示", bg="#75efc4")
            end = time.monotonic()+12
            while (state["down"] or time.monotonic()-state["last"] < 3.3) and time.monotonic() < end:
                root.update()
                await asyncio.sleep(.04)
            if state["down"] or gui.GetForegroundWindow() != hwnd or (await status())["state"] != "ai":
                return
            final = asyncio.create_task(wait_steps(12))
            await asyncio.sleep(.35)
            if not final.done():
                label.config(text="最后一步，请按一次实体 Esc")
                pad.config(text="按 Esc 结束测试", bg="#ffb1b8")
            while not final.done():
                root.update()
                await asyncio.sleep(.03)
            await final
        finally:
            end = await status(release=True)
            print("release", end["state"], end["notice"], end["task"], flush=True)
            print("events", end["timing"]["events"], flush=True)
            if root is not None:
                try:
                    root.destroy()
                except tk.TclError:
                    pass


if __name__ == "__main__":
    asyncio.run(main())
