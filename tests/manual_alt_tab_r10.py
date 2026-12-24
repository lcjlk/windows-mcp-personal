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
            assert (
                info["build"].endswith("r10")
                and info["cooperative"]
                and info["pointer_mode"] == "virtual"
            )
            assert info["timing"]["wait_mode"] == "intervention"
            if info["state"] != "ready":
                print("Not started", info["state"], flush=True)
                return
            root = tk.Tk()
            root.withdraw()
            peer = tk.Toplevel(root)
            x = max(5, (root.winfo_screenwidth() - 830) // 2)
            y = max(5, (root.winfo_screenheight() - 370) // 2)
            ident = uuid.uuid4().hex[:6]
            cards = {}
            for win, name, bg in [(peer, "B", "#293453"), (root, "A", "#11233e")]:
                win.title("r10 协作测试 " + name + "   " + ident)
                win.geometry(f"830x370+{x}+{y}")
                win.configure(bg=bg)
                win.resizable(False, False)
                key = tk.Label(
                    win,
                    text="测试窗口 " + name,
                    font=("Microsoft YaHei UI", 14, "bold"),
                    bg=bg,
                    fg="#d3e4ff",
                )
                key.pack(pady=(25, 8))
                heading = tk.Label(
                    win, text="请稍候", font=("Microsoft YaHei UI", 22, "bold"), bg=bg, fg="white"
                )
                heading.pack(pady=(6, 17))
                pad = tk.Label(
                    win,
                    text="暂时不要操作",
                    font=("Microsoft YaHei UI", 16, "bold"),
                    width=41,
                    height=3,
                    bg="#b7c8df",
                    fg="#152645",
                )
                pad.pack()
                foot = tk.Label(
                    win,
                    text="只在测试窗口操作，实体 Esc 随时急停",
                    font=("Microsoft YaHei UI", 12),
                    bg=bg,
                    fg="#d3e4ff",
                )
                foot.pack(pady=(17, 4))
                cards[name] = (heading, pad, foot)

            def paint(
                page,
                text,
                help,
                color="#b7c8df",
                foot="只在 A 和 B 两个测试窗口间操作。实体 Esc 随时停止。",
            ):
                a, b, c = cards[page]
                a.config(text=text)
                b.config(text=help, bg=color)
                c.config(text=foot)

            def pump():
                root.update_idletasks()
                root.update()

            def now():
                return round(time.monotonic() * 1000)

            async def make_front(win):
                win.deiconify()
                win.lift()
                pump()
                target = gui.GetAncestor(win.winfo_id(), 2)
                if gui.GetForegroundWindow() != target:
                    try:
                        gui.SetForegroundWindow(target)
                    except gui.error:
                        pass
                for _ in range(22):
                    pump()
                    await asyncio.sleep(0.023)
                    if gui.GetForegroundWindow() == target:
                        break
                assert gui.GetForegroundWindow() == target
                return target

            peerid = await make_front(peer)
            await asyncio.sleep(0.22)
            mainid = await make_front(root)
            names = {mainid: "A", peerid: "B"}
            assert len(names) == 2
            assert gui.GetAncestor(mainid, 3) != gui.GetAncestor(peerid, 3), (
                "The test peer is an owned popup"
            )
            motion = []

            def record_motion(ev):
                t = now()
                if not motion or t - motion[-1] > 80:
                    motion.append(t)

            peer.bind("<Motion>", record_motion)
            for _ in range(15):
                pump()
                await asyncio.sleep(0.02)
            assert gui.GetForegroundWindow() == mainid
            print("windows", names, "at", now(), flush=True)

            async def waiting(hwnd, n):
                r = await client.call_tool(
                    "Batch",
                    dict(
                        window=f"hwnd:{hwnd}",
                        steps=[dict(op="wait", duration=1)] * n,
                        return_to_client=False,
                    ),
                )
                msg = r.content[0].text
                print("result", now(), msg[:165], flush=True)
                return msg

            def action(tag):
                return lambda event: print("USER", tag, now(), flush=True)

            for tag, win in (("A", root), ("B", peer)):
                win.bind("<ButtonRelease-1>", action(tag + " click"))
            stages = [
                ("按一次 Alt+Tab，然后松手", "请停手，等待自动返回 A"),
                ("快速按两次 Alt+Tab 并松手", "请再按一次 Alt+Tab 回 A，然后停手"),
                ("按一次 Alt+Tab，切到 B 后移动鼠标", "移动鼠标一小段，然后停手"),
                ("按一次 Alt+Tab，切到 B 后单击", "请在此色块单击一次，然后停手"),
                ("按一次 Alt+Tab，然后松手", "请停手，等待自动返回 A"),
                ("按一次 Alt+Tab，然后松手", "请停手，等待自动返回 A"),
            ]
            r = await client.call_tool("WindowState", dict(window=f"hwnd:{mainid}", max_nodes=8))
            if r.is_error or any(x in r.content[0].text for x in ("ESC_ABORT", "USER_CONTROL")):
                print("window check stopped", flush=True)
                return
            task = asyncio.create_task(waiting(mainid, 90))
            phase = 0
            start = now()
            due = start + 1400
            last = "A"
            armed = False
            sent = False
            lost = False
            repeat = False
            changes = []
            while not task.done():
                pump()
                t = now()
                cur = names.get(gui.GetForegroundWindow(), "-")
                if cur != last:
                    print("FG", t, cur, "stage", phase + 1, flush=True)
                    last = cur
                if not armed and t >= due and cur == "A":
                    if phase < 6:
                        first, second = stages[phase]
                        paint("A", f"第 {phase + 1} / 6 轮", first, "#76edc0")
                        paint("B", f"第 {phase + 1} / 6 轮", second, "#9ecdfc")
                        print("ARM", phase + 1, t, flush=True)
                    else:
                        repeat = True
                        for tag in names.values():
                            paint(
                                tag,
                                "持续切窗测试",
                                "每秒按一次 Alt+Tab，直到提示停止",
                                "#ffcc89",
                                "持续约 16 秒，Alt 和 Tab 每次都要松开。",
                            )
                        print("ARM continuous", t, flush=True)
                    armed = True
                if armed and not repeat and not sent and cur == "B":
                    sent = True
                    lost = t
                    paint("A", "等待核对恢复", "请停手，下一轮等绿色提示")
                if sent and cur == "A" and not repeat:
                    print("RESUME", phase + 1, t, t - lost, flush=True)
                    phase += 1
                    due = t + (4200 if phase == 2 or t - lost < 2600 else 1250)
                    sent = False
                    armed = False
                    if phase == 6:
                        paint("A", "6 轮已完成", "等橙色提示后开始连续切换")
                if repeat and cur in ("A", "B"):
                    if not changes or changes[-1][0] != cur:
                        changes.append((cur, t))
                await asyncio.sleep(0.013)
            result = await task
            print("continuous", changes, flush=True)
            print("motion_ms", motion, flush=True)
            if any(k in result for k in ("ESC_ABORT", "USER_CONTROL", "TAKEOVER")):
                return
            for tag in names.values():
                paint(tag, "请停止切窗", "请松开按键，等待最后一步", "#8ae4dd")
            for _ in range(125):
                pump()
                await asyncio.sleep(0.035)
            fg = gui.GetForegroundWindow()
            if fg not in names or (await status())["state"] != "ai":
                return
            if not repeat or "FOCUS_TIMEOUT" not in result:
                print("incomplete", phase, flush=True)
                return
            final = asyncio.create_task(waiting(fg, 16))
            await asyncio.sleep(0.45)
            if not final.done():
                for tag in names.values():
                    paint(tag, "最后一步", "请按一次实体 Esc 结束测试", "#ffb1bb")
            while not final.done():
                pump()
                await asyncio.sleep(0.02)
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
