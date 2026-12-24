"""Smoke test an isolated blank Excel instance through the installed MCP. Never save."""

import asyncio
import sys
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib
import winreg
import time
from windows_mcp import uia
from windows_mcp.desktop.ai_client import locate

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import win32gui as gui
import win32process



async def main():
    config = tomllib.loads((Path.home() / ".codex/config.toml").read_text("utf-8-sig"))
    server = config["mcp_servers"]["windows-mcp-personal"]
    timing = bool(os.getenv("TEST_TIMER"))
    host = locate("chatgpt") if timing else None
    if timing:
        assert host and gui.GetForegroundWindow() == host.hwnd
    env = {**os.environ, **server["env"], "WINDOWS_MCP_CLIENT": "chatgpt" if timing else "off"}
    assert env["WINDOWS_MCP_POINTER"] == "virtual" and env["WINDOWS_MCP_COOPERATIVE"] == "1"
    command, args = sys.executable, ["-m", "windows_mcp", *server["args"]]
    if "--installed" in sys.argv:
        command, args = server["command"], server["args"]
        env.pop("PYTHONPATH", None)
    params = StdioServerParameters(
        command=command, args=args, env=env
    )
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\excel.exe"
    excel = winreg.QueryValue(winreg.HKEY_LOCAL_MACHINE, key)
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(name, **args):
            reply = await client.call_tool(name, args)
            text = reply.content[0].text
            print(name, text.splitlines()[0][:120] if name != "ControlStatus" else "ok", flush=True)
            if reply.is_error or any(tag in text for tag in ("ESC_ABORT","FOCUS_TIMEOUT","USER_CONTROL")):
                raise RuntimeError(text[:120])
            if name == "Batch" and ("中止" in text or "失败" in text or "暂停" in text):
                print("stop", text[:300], flush=True)
            return text

        try:
            status = json.loads(await call("ControlStatus", start_task=True))
            print(status["build"], flush=True)
            assert status["build"].endswith(os.getenv("TEST_BUILD", "r10"))
            print("client", status["pointer_mode"], status["cooperative"], status["vision"], flush=True)
            assert status["state"] == "ready", "Desktop occupied, no test launched"
            proc = subprocess.Popen([excel, "/x"])
            pid = proc.pid
            print("test pid", pid, flush=True)

            def ours(h):
                return (
                    h
                    and gui.IsWindow(h)
                    and gui.GetClassName(h) == "XLMAIN"
                    and win32process.GetWindowThreadProcessId(h)[1] == pid
                )

            for _ in range(100):
                await asyncio.sleep(0.15)
                hwnd = gui.GetForegroundWindow()
                if ours(hwnd):
                    await asyncio.sleep(1)
                    if gui.GetForegroundWindow() == hwnd and ours(hwnd):
                        break
            else:
                raise AssertionError("No isolated Excel window")
            handle = f"hwnd:{hwnd}"
            state = await call(
                "WindowState", window=handle, query="空白工作簿", diff=False, max_nodes=350
            )
            if gui.GetWindowText(hwnd) == "Excel":
                hits = re.findall(r"\[#(\d+)\] ListItem '空白工作簿'", state)
                assert len(hits) == 1
                rev = int(re.search(r"rev=(\d+)", state)[1])
                msg = await call(
                    "Batch",
                    window=handle,
                    return_to_client=False,
                    steps=[
                        dict(op="click_idx", index=int(hits[0]), rev=rev),
                        dict(op="wait", duration=1.5),
                    ],
                )
                assert "2/2" in msg
            title = gui.GetWindowText(hwnd)
            assert ours(hwnd) and re.fullmatch(r"(工作簿|Book)\d+ - Excel", title), title

            async def run(steps, **kw):
                return await call("Batch", window=handle, steps=steps, return_to_client=False, **kw)

            def paste(text, cell="A1", sheet="Sheet1", **kw):
                return dict(op="paste", expected_sheet=sheet, expected_cell=cell, text=text, **kw)

            async def check(steps, **kw):
                reply = await run(steps, **kw)
                if "完成" not in reply or any(x in reply for x in ("FAILED", "YIELD", "未输出", "截图失败", "UNVERIFIED")):
                    raise AssertionError(reply[:250])
                return reply

            def active():
                assert gui.GetForegroundWindow() == hwnd and ours(hwnd) and gui.GetWindowText(hwnd) == title
                return uia.GetFocusedControl()

            try:
                assert active().ClassName == "XLSpreadsheetCell"
                if "--strict-series" in sys.argv:
                    from manual_formula_r10 import verify_formulas
                    await verify_formulas(check, run, active, paste)
                    return
                stress = "--stress" in sys.argv
                for i in range(10 if stress else 3):
                    steps = [paste(f"测试{n}\t{n+2}", expected_before=f"测试{n-1}" if n else "")
                             for n in range(i*10, (i+1)*10)]
                    t = time.perf_counter()
                    report = await check(steps)
                    print("10x2", round(time.perf_counter()-t,3), "bytes", len(report.encode()),
                          report[:95], flush=True)
                    assert "verified=grid:2" in report
                if stress or os.getenv("SPEED_ONLY"):
                    print("PASS speed", flush=True)
                else:
                    for j in range(2):
                        steps = [paste(f"批次{n}\t{n}\n南区\t{n+1}\n北区\t{n+2}",
                                       expected_before=f"批次{n-1}" if n else "测试29") for n in range(j*10,j*10+10)]
                        report = await check(steps)
                        assert "verified=grid:6" in report
                    print("PASS multi 20",flush=True)
                    for i in range(10):
                        target = [dict(expected_before="原值错"), dict(expected_cell="B1"),
                                  dict(expected_sheet="不存在")][i%3]
                        reply = await run([dict(paste("不可写"), **target)])
                        assert "[PASTE_UNCONFIRMED]" in reply and "[DISPATCHED_ONCE]" not in reply
                        assert active().GetPattern(uia.PatternId.ValuePattern).Value == "批次19"
                    print("PASS preflight 10",flush=True)
                    mismatch = await run([paste("=1+1")])
                    assert "选区大于" in mismatch and "[DISPATCHED_ONCE]" not in mismatch, mismatch
                    await check([["ctrl+home"]])
                    for n in range(10):
                        await check([paste(f"=1+{n+1}",expected_results=[str(n+2)])])
                        report = await run([paste(f"={n+2}+0", strict_formulas=True,
                                                  verify_timeout=.2,expected_results=[str(n+2)])])
                        assert ("formula_exact:1" in report or
                                ("[DISPATCHED_ONCE]" in report and "verified=" not in report))
                        assert active().GetPattern(uia.PatternId.ValuePattern).Value == str(n+2)
                    print("PASS formula 10", flush=True)
                    for i in range(6):
                        await check([["shift+f11"],dict(op="wait",duration=.42)])
                        sheet = active().GetParentControl().GetParentControl().AutomationId
                        assert sheet == f"Sheet{i+2}", sheet
                        await check([paste("区域\t各区销量\n甲\t15\n乙\t20", sheet=sheet,expected_before=""),
                                     ["alt","n"],dict(op="wait",duration=.3),["c","1"],dict(op="wait",duration=.28),
                                     ["enter"],dict(op="wait",duration=.9)])
                        image=active()
                        assert image.ControlTypeName=="ImageControl"
                        name=image.Name
                        report=await run([["ctrl+g"]])
                        assert "[CONTEXT_LOST]" in report and active().ControlTypeName=="ImageControl"
                        await check([["alt","j","c","a","d"],dict(op="wait",duration=.22),["o"],
                                     dict(op="wait",duration=.45),dict(op="exit_chart",name=name,expected_sheet=sheet)])
                        prior="各区销量"
                        for j in range(5):
                            value=f"销量{i+1}-{j+1}"
                            args = dict(screenshot_after=True, expected_sheet=sheet, wait_settled=True) if j==0 else {}
                            report=await check([["ctrl+home","right"],paste(value,"B1",sheet,
                                               expected_before=prior,expected_results=[value])],**args)
                            assert "verified=grid:1" in report
                            prior=value
                            print("PASS chart",i,j,"linked" in report,flush=True)
                            await check([["ctrl+home","ctrl+g"],dict(op="await_window",name="定位"),["esc"],
                                         dict(op="await_parent")])
                            if j%2:
                                await check([["ctrl+pgdn"],dict(op="wait",duration=.18),
                                             ["ctrl+pgup"],dict(op="wait",duration=.18),
                                             ["ctrl+home"],dict(op="await_focus", class_name="XLSpreadsheetCell",
                                                                 automation_id="A1")])
                                print("PASS tabs",i,j,flush=True)
                    print("PASS all",flush=True)
            finally:
                exc = sys.exception()
                if exc and (not isinstance(exc, AssertionError) or not exc.args
                            or any(k in str(exc) for k in ("ESC_ABORT","USER_CONTROL","FOCUS_TIMEOUT"))):
                    raise
                if exc:
                    await asyncio.sleep(.6)
                assert ours(gui.GetForegroundWindow()) and gui.GetWindowText(hwnd)==title
                await call("Batch", window=handle, steps=[["alt+f4"]], return_to_client=False)
                await asyncio.sleep(0.65)
                fg = gui.GetForegroundWindow()
                if (
                    ours(hwnd)
                    and gui.GetClassName(fg) == "NUIDialog"
                    and gui.GetAncestor(fg, 3) == hwnd
                    and win32process.GetWindowThreadProcessId(fg)[1] == pid
                ):
                    prompt = await call("WindowState", window=f"hwnd:{fg}", diff=False, query="不保存")
                    idx = re.search(r"\[#(\d+)\] Button '不保存'", prompt)[1]
                    await call(
                        "Batch",
                        window=f"hwnd:{fg}",
                        return_to_client=False,
                        steps=[
                            dict(
                                op="click_idx",
                                index=int(idx),
                                rev=int(re.search(r"rev=(\d+)", prompt)[1]),
                            )
                        ],
                    )
                keep_recovery = False
                for _ in range(55):
                    if not ours(hwnd):
                        break
                    fg = gui.GetForegroundWindow()
                    if (fg and not keep_recovery and gui.GetClassName(fg) == "bosa_sdm_XL9"
                            and gui.GetAncestor(fg, 3) == hwnd
                            and win32process.GetWindowThreadProcessId(fg)[1] == pid):
                        dialog_handle = f"hwnd:{fg}"
                        prompt = await call("WindowState", window=dialog_handle, diff=False)
                        assert "文档恢复" in prompt and "以后查看这些文件(Y)" in prompt
                        keep = await call("Batch", window=dialog_handle, return_to_client=False,
                                          steps=[["alt+y"]], state_query="以后查看")
                        assert re.search(r"RadioButton '是，我想以后查看这些文件\(Y\)。'.*selected", keep)
                        assert gui.GetForegroundWindow() == fg and gui.GetAncestor(fg, 3) == hwnd
                        keep_recovery = True
                        await call("Batch", window=dialog_handle, return_to_client=False, steps=[["enter"]])
                    await asyncio.sleep(0.1)
                assert not ours(hwnd)
                print("Closed isolated instance", flush=True)
        finally:
            final = json.loads(await call("ControlStatus", release=True))
            print("released", final["state"], final["notice"], final["task"], flush=True)


if __name__ == "__main__":
    asyncio.run(main())
