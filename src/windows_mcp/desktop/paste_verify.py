"""Bounded UIA readback. Never infer a successful write from keystroke delivery."""

from dataclasses import dataclass
import ctypes
import time

import win32gui as gui

from windows_mcp import uia
from windows_mcp.desktop import excel_guard
from windows_mcp.desktop import focus_recovery as focus
from windows_mcp.desktop.window_capture import request_excel_redraw
from windows_mcp.desktop.text_finder import EscapeAbortedError, escape_guard
from windows_mcp.infrastructure import activity


def reject(reason):
    activity.count("paste_rejected")
    raise focus.StopFocus(f"[PASTE_UNCONFIRMED] {reason}。停止后续操作，请核对，勿重放。")


def normalized(value):
    return value.replace("\r\n", "\n").replace("\r", "\n")


def formula_state(cell):
    status = cell.GetPropertyValue(uia.PropertyId.ItemStatusProperty) or ""
    active = "公式" in status or "formula" in status.lower()
    return active, cell.GetPattern(uia.PatternId.ValuePattern).Value


def matches(cell, expected, prior=None, *, strict=False, counters=None):
    if expected.startswith("="):
        formula = cell.GetPropertyValue(uia.PropertyId.SpreadsheetItemFormulaProperty)
        if isinstance(formula, str) and formula:
            if counters is not None:
                counters["exact"] += 1
            return formula == expected
        # Some Excel builds expose only the formula flag and the calculated
        # value. A pre-existing unchanged formula never proves a new write.
        if strict:
            return False
        if counters is not None:
            counters["presence"] += 1
        current = formula_state(cell)
        return current[0] and current != prior
    pattern = cell.GetPattern(uia.PatternId.ValuePattern)
    return pattern is not None and pattern.Value == expected


def check_selection(grid, row, col, height, width):
    """Excel retains the previous rectangular selection after Ctrl+V.

    A smaller paste could tile across it or open a confirmation dialog.
    Inspect the first cells *outside* the intended block, without moving
    the selection. Excel's UIA GridItem row and column are one based.
    """
    for r, c in ((row + height, col), (row, col + width), (row - 1, col), (row, col - 1)):
        if 1 <= r <= 1048576 and 1 <= c <= 16384:
            escape_guard.check()
            item = grid.GetItem(r, c).GetPattern(uia.PatternId.SelectionItemPattern)
            if item and item.IsSelected:
                reject("选区大于写入区域，请先定位单个起点，未写入")


def read_grid(control, text, *, strict=False, counters=None, results=None, check_bounds=False):
    item = control.GetPattern(uia.PatternId.GridItemPattern)
    grid = item.ContainingGrid.GetPattern(uia.PatternId.GridPattern)
    row, col = item.Row, item.Column
    rows = normalized(text).removesuffix("\n").split("\n")
    cells = [
        (row + i, col + j, value)
        for i, line in enumerate(rows)
        for j, value in enumerate(line.split("\t"))
    ]
    if len(cells) > 1024:
        reject("单次网格核验上限 1024 格，请拆分")
    if results is not None and len(results) != len(cells):
        reject("预期结果数量与粘贴区域不一致")
    if grid.GetItem(row, col).AutomationId != control.AutomationId:
        reject("无法确认网格起点")
    if check_bounds:
        check_selection(grid, row, col, len(rows), max(line.count("\t") for line in rows) + 1)

    prior = {}
    for r, c, value in cells:
        if value.startswith("="):
            escape_guard.check()
            prior[r, c] = formula_state(grid.GetItem(r, c))

    def check(checkpoint, live=None):
        # Keep formula preimages and coordinates immutable, but not Excel's
        # provider. Excel can replace the grid during a paste or a tab change.
        current_grid = grid
        if live is not None:
            anchor = live.GetPattern(uia.PatternId.GridItemPattern)
            if (anchor.Row, anchor.Column) != (row, col):
                reject("粘贴后网格坐标变化")
            current_grid = anchor.ContainingGrid.GetPattern(uia.PatternId.GridPattern)
            if current_grid.GetItem(row, col).AutomationId != live.AutomationId:
                return False
        if counters is not None:
            counters.update(exact=0, presence=0)
        for index, (r, c, value) in enumerate(cells):
            checkpoint()
            cell = current_grid.GetItem(r, c)
            if not matches(cell, value, prior.get((r, c)), strict=strict, counters=counters):
                return False
            if (results is not None and results[index] is not None
                    and cell.GetPattern(uia.PatternId.ValuePattern).Value != results[index]):
                return False
        return True

    return check, f"grid:{len(cells)}"


def address(cell):
    if (not cell or cell.ClassName != "XLSpreadsheetCell" or cell.IsPassword
            or not cell.IsEnabled or cell.IsOffscreen):
        return None
    sheet = cell.GetParentControl().GetParentControl().AutomationId
    if sheet and cell.AutomationId:
        return cell.ProcessId, sheet, cell.AutomationId
    return None


def read_edit(control, text, clear):
    pattern = control.GetPattern(uia.PatternId.ValuePattern)
    if not pattern or pattern.IsReadOnly:
        return None
    old = normalized(pattern.Value)
    if len(old) > 1_000_000:
        return None
    text = normalized(text)

    def check(checkpoint):
        current = normalized(pattern.Value)
        if clear or not old:
            return current == text
        if current == old:
            return False
        # Accept only one insertion/replacement with the original prefix and suffix.
        start = current.find(text)
        while start != -1:
            suffix = current[start + len(text) :]
            if (
                len(old) >= start + len(suffix)
                and old.startswith(current[:start])
                and old.endswith(suffix)
            ):
                return True
            start = current.find(text, start + 1)
        return False

    return check, "edit"


@dataclass
class Receipt:
    hwnd: int
    stamp: tuple
    owner: object
    input_at: float
    reader: object = None
    element: object = None
    grid_address: tuple | None = None
    prior_value: str | None = None
    formulas: dict | None = None
    linked_grid: bool = False

    @classmethod
    def prepare(cls, owner, text, clear, required, expected=None, *, step=None):
        step = step or {}
        hwnd = gui.GetForegroundWindow()
        if not hwnd or (expected and hwnd != expected) or focus.input_warning(hwnd):
            reject("目标窗口已变化")
        receipt = cls(hwnd, focus.window_stamp(hwnd), owner, owner.shared_input_at)
        excel = gui.GetClassName(hwnd) == "XLMAIN"
        if excel and (step.get("expected_cell") or step.get("expected_sheet")):
            end = time.monotonic() + .45
            while True:
                escape_guard.check()
                receipt.guard()
                try:
                    key = address(excel_guard.grid_focus(
                        hwnd, uia.GetFocusedControl(), step.get("expected_cell"), step.get("expected_sheet")
                    ))
                except (OSError, AttributeError, ctypes.COMError):
                    key = None
                if key and key[0] == receipt.stamp[1] and (
                        not step.get("expected_sheet") or key[1] == step["expected_sheet"]) and (
                        not step.get("expected_cell") or key[2] == step["expected_cell"]):
                    break
                if time.monotonic() >= end:
                    reject("工作表或粘贴起点不符，未写入")
                activity.count("paste_focus_rechecks")
                time.sleep(.025)
        try:
            control = uia.GetFocusedControl()
            if excel and step.get("expected_cell"):
                control = excel_guard.grid_focus(hwnd, control, step["expected_cell"], step.get("expected_sheet"))
            # Explorer creates its rename Edit asynchronously. Only wait
            # before touching the clipboard and never follow a different window.
            if not excel and required and gui.GetClassName(hwnd) in {"CabinetWClass", "#32770"}:
                deadline = time.monotonic() + .32
                while not control or control.ControlTypeName != "EditControl":
                    if time.monotonic() >= deadline:
                        break
                    escape_guard.check()
                    receipt.guard()
                    activity.count("paste_focus_rechecks")
                    time.sleep(.025)
                    control = uia.GetFocusedControl()
            if control and control.ProcessId == receipt.stamp[1] and not control.IsPassword:
                receipt.element = control
                if control.ClassName == "XLSpreadsheetCell":
                    if clear:
                        reject("网格禁止 Ctrl+A 清空，请定位起始单元格后直接粘贴")
                    receipt.grid_address = address(control)
                    if (not receipt.grid_address
                            or (step.get("expected_sheet") and receipt.grid_address[1] != step["expected_sheet"])
                            or (step.get("expected_cell") and receipt.grid_address[2] != step["expected_cell"])):
                        reject("无法确认工作表和起始单元格")
                    receipt.prior_value = control.GetPattern(uia.PatternId.ValuePattern).Value
                    if "expected_before" in step and receipt.prior_value != step["expected_before"]:
                        reject("起始单元格原值不符，未写入")
                    receipt.formulas = {}
                    receipt.reader = read_grid(control, text, counters=receipt.formulas,
                                               check_bounds=excel and bool(step.get("expected_cell")),
                                               strict=step.get("strict_formulas", False),
                                               results=step.get("expected_results"))
                elif control.ControlTypeName == "EditControl":
                    receipt.reader = read_edit(control, text, clear)
        except focus.StopFocus, EscapeAbortedError:
            raise
        except Exception:
            receipt.reader = None
        if receipt.grid_address is None and (step.get("expected_sheet") or step.get("expected_cell")
                or any(k in step for k in ("expected_before", "strict_formulas", "expected_results"))):
            reject("网格核验参数必须用于表格")
        if not receipt.reader and (required or excel or "\t" in text):
            reject("当前焦点没有可靠读回能力，未粘贴")
        return receipt

    def guard(self, *, check_element=False, before_write=False, read_deadline=None):
        self.owner.checkpoint_current()
        fg = gui.GetForegroundWindow()
        if self.grid_address and read_deadline is not None and fg != self.hwnd:
            # A temporary Excel progress window can briefly own the foreground.
            # Only observe. Never activate it, press a key, or dismiss a dialog.
            end = min(read_deadline, time.monotonic() + .32)
            while time.monotonic() < end:
                try:
                    if fg and focus.window_pid(fg) != self.stamp[1]:
                        break
                except OSError:
                    # An already-destroyed progress window has no PID.
                    if gui.IsWindow(fg):
                        break
                if self.owner.shared_input_at != self.input_at or focus.window_stamp(self.hwnd) != self.stamp:
                    break
                escape_guard.check()
                self.owner.checkpoint_current()
                time.sleep(.012)
                fg = gui.GetForegroundWindow()
                if fg == self.hwnd:
                    activity.count("paste_foreground_recoveries")
                    break
        if self.owner.shared_input_at != self.input_at:
            reject("检测到用户输入")
        if fg != self.hwnd or focus.window_stamp(self.hwnd) != self.stamp:
            reject("窗口变化或弹窗占用前台")
        if check_element and self.element is not None:
            try:
                current = uia.GetFocusedControl()
                if self.grid_address:
                    # Excel rebuilds UIA providers during repaint. A replacement
                    # must still be the same live sheet, cell, window and value.
                    current = excel_guard.grid_focus(self.hwnd, current, self.grid_address[2], self.grid_address[1])
                    same = self.grid_address == address(current)
                    if same and before_write:
                        same = current.GetPattern(uia.PatternId.ValuePattern).Value == self.prior_value
                else:
                    same = uia.ControlsAreSame(self.element, current)
            except Exception:
                same = False
            if not same:
                reject("输入焦点或原值变化")
            self.guard()

    def _live_anchor(self):
        current = uia.GetFocusedControl()
        if getattr(current, "ControlTypeName", "") == "ImageControl":
            current = excel_guard.grid_focus(self.hwnd, current, self.grid_address[2], self.grid_address[1])
            if getattr(current, "ClassName", "") == "XLSpreadsheetCell":
                self.linked_grid = True
        key = address(current)
        if key is not None and key != self.grid_address:
            reject("粘贴后工作表或起点变化，写入可能已完成")
        return current if key else None

    def verify(self, sleep, timeout):
        try:
            return self._verify(sleep, timeout)
        except focus.StopFocus as exc:
            if "[PASTE_UNCONFIRMED]" in str(exc):
                activity.count("paste_after_dispatch_unconfirmed")
                raise focus.StopFocus(f"{exc} [DISPATCHED_ONCE] 只读复核，勿重放。") from exc
            raise

    def _verify(self, sleep, timeout):
        if not self.reader:
            sleep(0.12)
            self.guard()
            activity.count("paste_unverified")
            return "warning: PASTE_UNVERIFIED 仅派发，未确认写入"
        check, label = self.reader
        started = time.monotonic()
        deadline = started + timeout
        refreshed = False

        def checkpoint():
            sleep(0)
            if self.owner.shared_input_at != self.input_at:
                reject("用户正在操作")

        while True:
            self.guard(read_deadline=deadline)
            try:
                if self.grid_address:
                    # A stale COM object may throw, report the old value, or
                    # even look correct after the user switches sheets.
                    live = self._live_anchor()
                    ok = live is not None and check(checkpoint, live) and self._live_anchor() is not None
                else:
                    ok = check(checkpoint)
            except OSError, AttributeError, ValueError, ctypes.COMError:
                ok = False
            if ok:
                self.guard(read_deadline=deadline)
                for mode, count in (self.formulas or {}).items():
                    if count:
                        activity.count("formula_" + mode, count)
                        label += f",formula_{mode}:{count}"
                activity.count("paste_verified")
                if self.linked_grid:
                    activity.count("paste_linked_grid")
                    label += ",linked"
                if refreshed:
                    activity.count("paste_readback_recoveries")
                return "verified=" + label
            now = time.monotonic()
            if now >= deadline:
                reject("已派发一次，目标内容与预期不符或无法读回")
            if self.grid_address and not refreshed and now - started >= .12:
                self.guard()
                request_excel_redraw(self.stamp)
                refreshed = True
            activity.count("paste_readback_rechecks")
            age = now - started
            sleep(min(.012 if age < .06 else .035 if age < .22 else .08, deadline - now))
