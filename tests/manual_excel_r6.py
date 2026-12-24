"""Smoke test an isolated blank Excel instance through the installed MCP. Never save."""

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import tomllib
import winreg
import time
from windows_mcp import uia
from windows_mcp.desktop.ai_client import Client, locate

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import win32gui as gui
import win32process
from PIL import Image


async def main():
    config = tomllib.loads((Path.home() / ".codex/config.toml").read_text("utf-8-sig"))
    server = config["mcp_servers"]["windows-mcp-personal"]
    timing = bool(os.getenv("TEST_TIMER"))
    host = locate("chatgpt") if timing else None
    if timing:
        assert host and gui.GetForegroundWindow() == host.hwnd
    env = {**os.environ, **server["env"], "WINDOWS_MCP_CLIENT": "chatgpt" if timing else "off"}
    assert env["WINDOWS_MCP_POINTER"] == "virtual" and env["WINDOWS_MCP_COOPERATIVE"] == "1"
    params = StdioServerParameters(
        command=os.getenv("TEST_MCP", server["command"]), args=server["args"], env=env
    )
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\excel.exe"
    excel = winreg.QueryValue(winreg.HKEY_LOCAL_MACHINE, key)
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(name, **args):
            reply = await client.call_tool(name, args)
            text = reply.content[0].text
            print(name, text[:500], flush=True)
            assert not reply.is_error and not any(
                tag in text for tag in ("ESC_ABORT", "FOCUS_TIMEOUT", "USER_CONTROL")
            )
            return text

        try:
            status = json.loads(await call("ControlStatus", start_task=True))
            assert status["build"] == "coop-3.15.8-r8"
            print("client", status["pointer_mode"], status["cooperative"], status["vision"], flush=True)
            assert status["state"] == "ready", "Desktop occupied, no test launched"
            proc = subprocess.Popen([excel, "/x"])
            pid = proc.pid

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

            def grid():
                assert ours(gui.GetForegroundWindow())
                c = uia.GetFocusedControl()
                assert c.ClassName == "XLSpreadsheetCell", c.ClassName
                return c.GetPattern(uia.PatternId.GridItemPattern).ContainingGrid.GetPattern(
                    uia.PatternId.GridPattern
                )

            sheet = uia.GetFocusedControl().GetParentControl().GetParentControl().AutomationId
            conflict = await call("WindowState", excel_name=title.removesuffix(" - Excel") + ".xlsx")
            assert "[EXCEL_NAME_CONFLICT]" in conflict and str(hwnd) in conflict
            renamed = await run([dict(op="rename_sheet", expected_sheet=sheet, name="测试r8")])
            assert "verified=sheet" in renamed and ours(gui.GetForegroundWindow())
            sheet = "测试r8"
            assert uia.GetFocusedControl().GetParentControl().GetParentControl().AutomationId == sheet
            status = json.loads(await call("ControlStatus"))
            print("active notice", status["notice"])
            tabs = await call("WindowState", window=handle, diff=False, query="插入", max_nodes=350)
            tabs_found = re.findall(r"\[#(\d+)\] TabItem '插入'", tabs)
            assert len(tabs_found) == 1
            if len(tabs_found) == 1:
                tab = await run(
                    [
                        dict(
                            op="click_idx",
                            index=int(tabs_found[0]),
                            rev=int(re.search(r"rev=(\d+)", tabs)[1]),
                        ),
                        dict(op="wait", duration=0.25),
                    ]
                )
                print("insert tab", tab)
                selected = await call(
                    "WindowState", window=handle, diff=False, query="插入", max_nodes=350
                )
                assert "2/2" in tab and "selected" in selected
                assert "4/4" in await run([["alt", "h", "esc", "esc"]])
            menu = await run(
                [["alt", "h", "o", "esc", "esc", "esc"], dict(op="wait", duration=0.25)]
            )
            print("menu", menu)
            if gui.GetForegroundWindow() != hwnd:
                print("extra menu still open")
                for _ in range(3):
                    fg = gui.GetForegroundWindow()
                    if fg == hwnd:
                        break
                    assert (
                        gui.GetClassName(fg) == "Net UI Tool Window"
                        and gui.GetAncestor(fg, 3) == hwnd
                    )
                    await call("Shortcut", shortcut="esc")
            palette = await run(
                [["alt", "h", "h"], dict(op="wait", duration=0.25), ["esc", "esc", "esc"]]
            )
            print("palette", palette, flush=True)
            if gui.GetForegroundWindow() != hwnd:
                fg = gui.GetForegroundWindow()
                assert (
                    gui.GetClassName(fg) == "Net UI Tool Window" and gui.GetAncestor(fg, 3) == hwnd
                )
                await call("Batch", window=f"hwnd:{fg}", steps=[["esc"]], return_to_client=False)
            bad = await run(
                [["alt+f"], dict(op="wait", duration=0.75)],
                expected_sheet=sheet,
                screenshot_after=True,
            )
            print("backstage", bad[:200])
            good = await run(
                [["esc"], dict(op="wait", duration=0.4), ["esc", "esc", "ctrl+home"]],
                expected_sheet=sheet,
                screenshot_after=True,
                inline_max_bytes=300000,
            )
            page_ok = "VIEW_MISMATCH" in bad and "Origin=" in good
            print("view check:", page_ok)
            dialog = await run(
                [["ctrl+g"], dict(op="await_window", name="定位"), ["esc"], dict(op="await_parent")]
            )
            print("goto", dialog)
            zoom = await run(
                [
                    ["alt", "w", "q"],
                    dict(op="await_window", name="缩放", timeout=2.5),
                    ["esc"],
                    dict(op="await_parent"),
                ],
                screenshot_after=True,
                inline_max_bytes=300000,
            )
            print("zoom", zoom)
            assert "await_focus(ok)" in await run(
                [
                    ["esc", "esc", "ctrl+home"],
                    dict(op="await_focus", class_name="XLSpreadsheetCell", automation_id="A1"),
                ]
            )
            wrong = await run(
                [
                    dict(op="paste", text="never", expected_cell="B7", expected_sheet=sheet),
                    ["right"],
                ]
            )
            assert "PASTE_UNCONFIRMED" in wrong and uia.GetFocusedControl().AutomationId == "A1"
            # Reproduce the vulnerable adjustment (D7, 3 to 5) on a new grid.
            moved = await run(
                [
                    ["ctrl+home"] + ["down"] * 6 + ["right"] * 3,
                    dict(op="await_focus", class_name="XLSpreadsheetCell", automation_id="D7"),
                    dict(
                        op="paste",
                        text="3",
                        expected_before="",
                        expected_sheet=sheet,
                        expected_cell="D7",
                    ),
                ]
            )
            assert "verified=grid:1" in moved
            rejected = await run(
                [
                    dict(
                        op="paste",
                        text="999",
                        expected_before="4",
                        expected_sheet=sheet,
                        expected_cell="D7",
                    ),
                    ["right"],
                ]
            )
            assert "PASTE_UNCONFIRMED" in rejected and uia.GetFocusedControl().AutomationId == "D7"
            adjusted = await run(
                [
                    dict(op="await_focus", class_name="XLSpreadsheetCell", automation_id="D7"),
                    dict(
                        op="paste",
                        text="5",
                        expected_before="3",
                        expected_sheet=sheet,
                        expected_cell="D7",
                        expected_results=["5"],
                    ),
                ]
            )
            assert (
                "verified=grid:1" in adjusted
                and grid().GetItem(7, 4).GetPattern(uia.PatternId.ValuePattern).Value == "5"
            )
            print("D7 verified 3 -> 5. Wrong prior value blocked.", flush=True)
            await run([["ctrl+z", "ctrl+z", "ctrl+home"]])
            assert grid().GetItem(7, 4).GetPattern(uia.PatternId.ValuePattern).Value == ""
            marker = "测试r8"
            start = time.monotonic()
            data = [
                marker + "\t价格\t数量\t金额\n甲\t12\t3\t=B2*C2",
                "乙\t5\t2\t=B3*C3",
                "丙\t9\t3\t=B4*C4",
            ]
            steps = [
                ["ctrl+home"],
                dict(
                    op="paste",
                    text=data[0],
                    expected_cell="A1",
                    expected_sheet=sheet,
                    expected_before="",
                    expected_results=[None] * 7 + ["36"],
                ),
                ["ctrl+home", "down", "down"],
                dict(
                    op="paste",
                    text=data[1],
                    expected_before="",
                    expected_results=[None] * 3 + ["10"],
                ),
                ["ctrl+home", "down", "down", "down"],
                dict(
                    op="paste",
                    text=data[2],
                    expected_before="",
                    expected_results=[None] * 3 + ["27"],
                ),
            ]
            report = await run(steps)
            print("paste time", round(time.monotonic() - start, 3))
            g = grid()
            for r in range(1, 5):
                for col in (1, 4):
                    item = g.GetItem(r, col)
                    print(
                        item.Name,
                        repr(item.GetPattern(uia.PatternId.ValuePattern).Value),
                        repr(item.GetPropertyValue(uia.PropertyId.SpreadsheetItemFormulaProperty)),
                    )
            values_ok = [
                g.GetItem(r, 4).GetPattern(uia.PatternId.ValuePattern).Value for r in range(2, 5)
            ] == ["36", "10", "27"]
            if g.GetItem(1, 1).GetPattern(uia.PatternId.ValuePattern).Value == marker:
                for _ in range(report.count("verified=grid") + int("PASTE_UNCONFIRMED" in report)):
                    await run([["ctrl+z"]])
                    if grid().GetItem(1, 1).GetPattern(uia.PatternId.ValuePattern).Value == "":
                        break
            assert grid().GetItem(1, 1).GetPattern(uia.PatternId.ValuePattern).Value == ""
            paste_ok = report.count("verified=grid") == 3
            # Check the immediately captured original sheet after a tab switch.
            tabs = await run(
                [["shift+f11"], dict(op="wait", duration=0.3), ["ctrl+pgdn"]],
                expected_sheet=sheet,
                screenshot_after=True,
                inline_max_bytes=500000,
            )
            print("sheet transition", tabs[:150], flush=True)
            assert "Origin=" in tabs and "VIEW_MISMATCH" not in tabs
            if os.getenv("TEST_CHART_PATH"):
                added = await run(
                    [
                        ["ctrl+home"],
                        dict(
                            op="paste",
                            expected_sheet=sheet,
                            expected_cell="A1",
                            expected_before="",
                            text="商品\t各商品销售额对比\n甲\t6\n乙\t9",
                        ),
                        ["alt", "n"],
                        dict(op="wait", duration=0.30),
                        ["c", "1"],
                        dict(op="wait", duration=0.25),
                        ["enter"],
                        dict(op="wait", duration=0.8),
                    ],
                    state_query="图表",
                    state_max_nodes=750,
                    # Chart quick buttons animate for as long as the object is selected.
                    # Verify the contextual ribbon here. Verify the rendered grid below.
                )
                print("chart inserted", added[:400], flush=True)
                labels = ""
                if (
                    "10/10" in added
                    and "TabItem '图表设计'" in added.replace("图表 设计", "图表设计")
                    and "selected" in added
                    and "各商品销售额对比" in added
                    and gui.GetForegroundWindow() == hwnd
                ):
                    chart = uia.GetFocusedControl()
                    assert chart.ProcessId == pid and chart.ControlTypeName == "ImageControl"
                    chart_name = chart.Name
                    if chart_name:
                        blocked = await run([["ctrl+g"]])
                        assert "CONTEXT_LOST" in blocked and gui.GetForegroundWindow() == hwnd
                    labels = await run(
                        [
                            ["alt", "j", "c", "a", "d"],
                            dict(op="wait", duration=0.18),
                            ["o"],
                            dict(op="wait", duration=0.4),
                            dict(op="exit_chart", name=chart_name, expected_sheet=sheet),
                            ["ctrl+home"],
                            dict(op="await_focus", class_name="XLSpreadsheetCell", automation_id="A1"),
                        ],
                        expected_sheet=sheet,
                        wait_settled=True,
                        state_query="关闭",
                        state_max_nodes=750,
                        screenshot_after=True,
                        inline_max_bytes=600000,
                        save_path=os.environ["TEST_CHART_PATH"],
                    )
                print("labels", labels[:350], flush=True)
                if ours(gui.GetForegroundWindow()):
                    from windows_mcp.desktop.excel_guard import focused_child, grid_pane
                    observed = uia.GetFocusedControl()
                    child = focused_child(hwnd)
                    print("labels focus", observed.ControlTypeName, observed.ClassName,
                          observed.NativeWindowHandle, gui.FindWindowEx(hwnd, 0, "XLDESK", None),
                          gui.GetClassName(child) if child else "none", grid_pane(hwnd, pid),
                          observed.IsEnabled, observed.IsOffscreen, flush=True)
                if "Saved=" in labels:
                    dims = re.search(r"Region=(\d+)x(\d+)", labels)
                    with Image.open(os.environ["TEST_CHART_PATH"]) as full:
                        print("native saved", full.size, flush=True)
                        assert full.size == tuple(map(int, dims.groups()))
                        full.verify()
                if gui.GetForegroundWindow() != hwnd:
                    fg = gui.GetForegroundWindow()
                    assert (
                        gui.GetClassName(fg) == "Net UI Tool Window"
                        and gui.GetAncestor(fg, 3) == hwnd
                    )
                    await call(
                        "Batch", window=f"hwnd:{fg}", steps=[["esc"]], return_to_client=False
                    )
                await run([["esc", "esc", "ctrl+home"]])
            report = await call(
                "Batch",
                window=handle,
                steps=[
                    ["f12"],
                    dict(op="await_window", name="另存为", timeout=6),
                    ["esc"],
                    dict(op="await_parent", timeout=4),
                    dict(op="wait", duration=0.2),
                ],
                state_query="文件",
                screenshot_after=True,
                wait_settled=True,
                inline_max_bytes=400000,
                return_to_client=False,
            )
            assert "5/5" in report and "Origin=" in report and "await_parent" in report
            assert (
                gui.GetForegroundWindow() == hwnd
                and ours(hwnd)
                and gui.GetWindowText(hwnd) == title
            )
            print("Excel dialog returned to the original HWND.", flush=True)
            if timing:
                start = time.monotonic()
                report = await run([dict(op="wait", duration=0.55)] * 60 + [["ctrl+home"]])
                elapsed = time.monotonic() - start
                start = time.monotonic()
                assert "61/61" in report and gui.GetForegroundWindow() == hwnd and ours(hwnd)
                status = json.loads(await call("ControlStatus"))
                assert status["state"] == "ai" and not status["timing"]["lease_expirations"]
                print("long batch", round(elapsed, 3), status["timing"]["lease_expirations"], flush=True)
                wait = asyncio.create_task(call("Wait", duration=9.1))
                await asyncio.sleep(7.35)
                await call("WindowState", window=handle, query="插入", max_nodes=350)
                while not wait.done() and gui.GetForegroundWindow() in (0, hwnd):
                    await asyncio.sleep(0.01)
                switched = time.monotonic() - start
                await wait
                after = json.loads(await call("ControlStatus"))
                print("return", round(switched, 3), after["timing"]["events"][-3:], flush=True)
                assert gui.GetForegroundWindow() == host.hwnd and Client.read(host.hwnd) == host
                assert ours(hwnd) and gui.GetWindowText(hwnd) == title
                back = await run([dict(op="ensure_window", name=handle, launch=False)])
                assert "1/1" in back and gui.GetForegroundWindow() == hwnd and ours(hwnd)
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
            if timing:
                assert 7.9 <= switched < 9 and after["metrics"]["auto_returns"] == 1
            assert "6/6" in zoom and "Origin=" in zoom and "4/4" in dialog
            assert paste_ok and values_ok and page_ok and "7/7" in menu and "7/7" in palette
            if os.getenv("TEST_CHART_PATH"):
                assert "11/11" in labels and "Saved=" in labels and "部分失败" not in labels
        finally:
            final = json.loads(await call("ControlStatus", release=True))
            print("released", final["state"], final["notice"], final["task"], flush=True)


if __name__ == "__main__":
    asyncio.run(main())
