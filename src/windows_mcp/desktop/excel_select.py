"""Select one Excel cell via the foreground UIA grid, without typing an address."""

import ctypes
import re
import time

import win32gui as gui

from windows_mcp import uia
from windows_mcp.desktop import excel_guard, focus_recovery as focus, paste_verify


def check_step(step):
    """Return Excel's one-based UIA indices. Never accept names or formulas."""
    sheet = step.get("expected_sheet")
    cell = step.get("expected_cell")
    if (step.keys() - {"op", "action", "expected_sheet", "expected_cell"}
            or not isinstance(sheet, str) or not sheet.strip() or len(sheet.encode("utf-16-le")) > 62
            or re.search(r"[:\\/?*\[\]\x00-\x1f]", sheet)):
        raise ValueError("select_cell 只接受 expected_sheet 和 expected_cell。")
    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", cell) if isinstance(cell, str) else None
    if not match:
        raise ValueError("select_cell 的 expected_cell 需要单个大写地址，如 A4。")
    row, col = int(match[2]), 0
    for char in match[1]:
        col = col * 26 + ord(char) - 64
    if row > 1048576 or col > 16384:
        raise ValueError("select_cell 地址超出 Excel 范围。")
    return row, col


def _grid(cell):
    return cell.GetPattern(uia.PatternId.GridItemPattern).ContainingGrid


def _selected(cell):
    return cell.GetPattern(uia.PatternId.SelectionItemPattern).IsSelected


def select(session, hwnd, step):
    row, col = check_step(step)
    sheet, addr = step["expected_sheet"], step["expected_cell"]
    excel_guard.check_target(session, hwnd)
    native = excel_guard.focused_child(hwnd)
    if (gui.GetClassName(hwnd) != "XLMAIN" or not native or gui.GetClassName(native) != "EXCEL7"):
        raise focus.StopFocus("[CONTEXT_LOST] 请先返回 Excel 网格，未定位。")
    pid = session.target[0][1]
    key = (pid, sheet, addr)

    def guard():
        excel_guard.check_target(session, hwnd)
        if excel_guard.focused_child(hwnd) != native:
            raise focus.StopFocus("[FOCUS_CHANGED] Excel 网格已变化，停止后续输入。")

    # The current UIA cell supplies the grid. Never search a different workbook
    # by name or use cached screen coordinates from a partial WindowState.
    errors = (AttributeError, OSError, ctypes.COMError, gui.error)
    try:
        current = uia.GetFocusedControl()
        source = paste_verify.address(current)
        if not source or source[:2] != key[:2] or not _selected(current):
            raise focus.StopFocus("[VIEW_MISMATCH] 未确认目标表的活动单元格，未定位。")
        grid = _grid(current)
        pattern = grid.GetPattern(uia.PatternId.GridPattern)
        target = pattern.GetItem(row, col)
        if paste_verify.address(target) != key or not uia.ControlsAreSame(_grid(target), grid):
            raise focus.StopFocus("[VIEW_MISMATCH] 未找到同一可见网格中的目标格，未定位。")
        selection = target.GetPattern(uia.PatternId.SelectionItemPattern)
        if not selection or not uia.ControlsAreSame(current, uia.GetFocusedControl()):
            raise focus.StopFocus("[CONTEXT_LOST] 无法确认定位前的网格焦点。")
    except errors:
        raise focus.StopFocus("[VIEW_MISMATCH] 无法读取可见网格，未定位。") from None
    guard()
    try:
        # One native Select replaces the entire previous selection even when
        # addr is the old selection's active corner. Never retry a dispatch.
        selection.Select(waitTime=0)
    except errors:
        pass  # Excel can finish the action even if the provider reports failure.
    deadline = time.monotonic() + .45
    while True:
        guard()
        try:
            live = uia.GetFocusedControl()
            if (paste_verify.address(live) == key and _selected(live)
                    and uia.ControlsAreSame(_grid(live), grid)):
                paste_verify.check_selection(pattern, row, col, 1, 1)
                guard()
                return f"select_cell({addr},verified)"
        except errors:
            pass
        if time.monotonic() >= deadline:
            raise focus.StopFocus("[CELL_SELECTION_UNCONFIRMED] 定位未获确认，禁止粘贴或重放。")
        time.sleep(.02)
