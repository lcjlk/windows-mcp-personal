"""Read-only Win32 evidence for Excel UI transitions. No Excel automation API."""

import ctypes
from ctypes import wintypes as wt
from pathlib import PureWindowsPath
import re
import time

import psutil
import win32gui as gui
import win32process

from windows_mcp import uia
from windows_mcp.desktop import focus_recovery as focus
from windows_mcp.infrastructure import activity


class _ThreadInfo(ctypes.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("flags", wt.DWORD),
        ("active", wt.HWND), ("focus", wt.HWND), ("capture", wt.HWND),
        ("menu", wt.HWND), ("move", wt.HWND), ("caret", wt.HWND), ("rect", wt.RECT),
    ]


def focused_child(hwnd):
    info = _ThreadInfo()
    info.size = ctypes.sizeof(info)
    if (ctypes.windll.user32.GetGUIThreadInfo(0, ctypes.byref(info))
            and info.active == hwnd and info.focus
            and gui.GetAncestor(info.focus, 2) == hwnd):
        return info.focus
    return 0


def ribbon_ready(hwnd):
    child = focused_child(hwnd)
    if not child or gui.GetClassName(child) != "NetUIHWND":
        return False
    thread = win32process.GetWindowThreadProcessId(hwnd)
    tip = 0
    for _ in range(128):
        tip = gui.FindWindowEx(0, tip, "MSO_KEYTIP_WINDOW_CLASS", None)
        if not tip:
            break
        if gui.IsWindowVisible(tip) and win32process.GetWindowThreadProcessId(tip) == thread:
            return True
    return False


def check_target(session, hwnd):
    session.checkpoint()
    if (not session.target or session.target[0][0] != hwnd
            or gui.GetForegroundWindow() != hwnd
            or session.owner.shared_input_at != session.last_input
            or focus.window_stamp(hwnd) != session.target[0][:4] or focus.input_warning(hwnd)):
        raise focus.StopFocus("[FOCUS_CHANGED] Excel 窗口或用户输入变化，已停止。")


def require_ribbon(session, hwnd):
    """Never turn a failed Alt into literal text in the worksheet."""
    deadline = time.monotonic() + .35
    while True:
        check_target(session, hwnd)
        if ribbon_ready(hwnd):
            return
        if time.monotonic() >= deadline:
            activity.count("ribbon_stops")
            raise focus.StopFocus("[CONTEXT_LOST] 未确认 Excel 功能区按键提示，后续字符未发送。")
        time.sleep(.015)


def on_ribbon_tab(session, hwnd):
    """Alt toggles OFF if a previous UIA tab selection still owns focus."""
    check_target(session, hwnd)
    child = focused_child(hwnd)
    if not child or gui.GetClassName(child) != "NetUIHWND":
        return False
    ctrl = uia.GetFocusedControl()
    return bool(ctrl and ctrl.ProcessId == session.target[0][1]
                and ctrl.ClassName == "NetUIRibbonTab" and ctrl.ControlTypeName == "TabItemControl"
                and not ctrl.IsOffscreen and ctrl.IsEnabled)


def grid_focus(hwnd, ctrl, cell_id="A1", sheet_name=None):
    """Excel can return a linked chart from GetFocusedControl even while a
    cell remains selected. Resolve only a live, selected sibling, in the
    exact foreground native grid. A real chart selection deselects the cell.
    No key injection, cached providers, or system pointer operations.
    """
    if (not ctrl or getattr(ctrl, "ControlTypeName", "") != "ImageControl"
            or not isinstance(cell_id, str)):
        return ctrl
    match = re.fullmatch(r"([A-Z]{1,3})([1-9]\d{0,6})", cell_id)
    if not match:
        return ctrl
    row, col = int(match[2]), 0
    for char in match[1]:
        col = col * 26 + ord(char) - 64
    if row > 1048576 or col > 16384:
        return ctrl
    try:
        native = focused_child(hwnd)
        if (not native or gui.GetClassName(native) != "EXCEL7" or
                gui.GetForegroundWindow() != hwnd or ctrl.IsOffscreen or not ctrl.IsEnabled):
            return ctrl
        sheet = ctrl.GetParentControl()
        book = sheet.GetParentControl()
        pid = focus.window_pid(hwnd)
        if (book.ClassName != "ExcelGrid" or book.GetParentControl().NativeWindowHandle != native
                or ctrl.ProcessId != pid or sheet.ProcessId != pid or not sheet.AutomationId
                or (sheet_name and sheet.AutomationId != sheet_name)
                or not sheet.GetPattern(uia.PatternId.SelectionItemPattern).IsSelected):
            return ctrl
        item = sheet.GetFirstChildControl()
        for _ in range(32):
            if not item:
                return ctrl
            if item.ClassName == "XLSpreadsheetGrid":
                cell = item.GetPattern(uia.PatternId.GridPattern).GetItem(row, col)
                if (cell.ClassName == "XLSpreadsheetCell" and cell.AutomationId == cell_id
                        and cell.ProcessId == pid and cell.IsEnabled and not cell.IsOffscreen
                        and cell.GetPattern(uia.PatternId.SelectionItemPattern).IsSelected
                        and cell.GetParentControl().GetParentControl().AutomationId == sheet.AutomationId
                        and focused_child(hwnd) == native and gui.GetForegroundWindow() == hwnd
                        and uia.ControlsAreSame(ctrl, uia.GetFocusedControl())):
                    return cell
                return ctrl
            item = item.GetNextSiblingControl()
    except (AttributeError, OSError, gui.error, ctypes.COMError, ValueError):
        pass
    return ctrl


def formula_bar(hwnd, pid, cell):
    """Read only the active cell's native Excel formula bar, without taking focus.

    A marked formula in a different cell, a selected chart or an editor with
    uncommitted changes must never supply evidence for the current write.
    """
    try:
        if (not cell.HasKeyboardFocus or cell.ProcessId != pid or cell.ClassName != "XLSpreadsheetCell"
                or not cell.GetPattern(uia.PatternId.SelectionItemPattern).IsSelected
                or gui.GetForegroundWindow() != hwnd or focus.window_pid(hwnd) != pid):
            return None
        native = focused_child(hwnd)
        if not native or gui.GetClassName(native) != "EXCEL7":
            return None
        bar = gui.FindWindowEx(hwnd, 0, "EXCEL<", None)
        if (not bar or not gui.IsWindowVisible(bar) or not gui.IsWindowEnabled(bar)
                or gui.GetParent(bar) != hwnd or focus.window_pid(bar) != pid):
            return None
        editor = uia.ControlFromHandle(bar).GetFirstChildControl()
        if (not editor or editor.ClassName != "XLFormulaBarEditor" or editor.AutomationId != "FormulaBar"
                or editor.ControlTypeName != "EditControl" or editor.ProcessId != pid or editor.IsPassword
                or not editor.IsEnabled or editor.IsOffscreen or editor.HasKeyboardFocus
                or editor.GetParentControl().NativeWindowHandle != bar):
            return None
        raw = editor.GetPattern(uia.PatternId.TextPattern).DocumentRange.GetText(32769)
        if (isinstance(raw, str) and raw.startswith("=") and len(raw) <= 32768
                and gui.GetForegroundWindow() == hwnd and focused_child(hwnd) == native
                and uia.ControlsAreSame(cell, uia.GetFocusedControl())):
            return raw
    except (AttributeError, OSError, gui.error, ctypes.COMError, ValueError):
        pass
    return None


def _recovery_prompt(hwnd, pid):
    """Read dialog labels only. Do not trust a selection reported by an earlier click."""
    pending = [uia.ControlFromHandle(hwnd)]
    labels = []
    for _ in range(40):
        if not pending:
            break
        node = pending.pop()
        if not node or node.ProcessId != pid or node.IsOffscreen:
            continue
        if node.ControlTypeName in ("TextControl", "RadioButtonControl"):
            labels.append((node.Name or "").casefold())
        elif node.ControlTypeName in ("WindowControl", "PaneControl", "GroupControl", "CustomControl"):
            children = node.GetChildren()
            if len(children) > 40:
                return None
            pending.extend(reversed(children))
    text = "".join("".join(labels).replace("&", "").split())
    if not text or pending:
        return None
    return any(marker in text for marker in (
        "文档恢复", "文件復原", "删除这些文件", "刪除這些檔案", "我想以后查看这些文件",
        "documentrecovery", "removethefiles.ihavesaved", "iwanttoviewthesefileslater",
    ))


def guard_recovery_dialog(hwnd=None):
    """Freeze automation at Excel's recovery prompt, including its default button.

    The destructive option can already be selected. Do not try to correct it,
    submit the dialog, or dismiss it on the user's behalf.
    """
    if hwnd is None:
        hwnd = gui.GetForegroundWindow()
    if not hwnd:
        return
    try:
        if gui.GetClassName(hwnd) not in ("NUIDialog", "bosa_sdm_XL9", "#32770"):
            return
    except (gui.error, OSError):
        return
    try:
        title = gui.GetWindowText(hwnd).strip().casefold()
        if title not in ("microsoft excel", "excel", "document recovery", "文档恢复", "文件復原"):
            return
        owner = gui.GetAncestor(hwnd, 3)
        pid = focus.window_pid(hwnd)
        if (not owner or owner == hwnd or gui.GetClassName(owner) != "XLMAIN"
                or focus.window_pid(owner) != pid):
            # Some Office builds use a hidden proxy or an ownerless dialog.
            if psutil.Process(pid).name().casefold() != "excel.exe":
                return
        recovery = title not in ("microsoft excel", "excel") or _recovery_prompt(hwnd, pid)
    except (AttributeError, OSError, gui.error, ctypes.COMError, ValueError, psutil.Error):
        recovery = None
    if recovery is False:
        if gui.GetForegroundWindow() != hwnd or focus.window_pid(hwnd) != pid:
            raise focus.StopFocus("[FOCUS_CHANGED] Excel 提示窗口已变化，未输入。")
        return
    activity.count("excel_recovery_stops")
    reason = "检测到 Excel 文档恢复提示" if recovery else "无法核实 Excel 提示内容"
    raise focus.StopFocus(
        f"[EXCEL_RECOVERY_GUARD] {reason}，未发送输入。可能删除恢复副本，"
        "请释放控制权让用户处理，勿重试或按回车。"
    )


def paste_alert(hwnd, pid, dialog):
    """Recognize only known text on an owned, modal Excel dialog. No dismissal."""
    try:
        if (not dialog or gui.GetClassName(dialog) not in ("NUIDialog", "bosa_sdm_XL9", "#32770")
                or gui.GetForegroundWindow() != dialog or gui.GetAncestor(dialog, 3) != hwnd
                or focus.window_pid(dialog) != pid or focus.window_pid(hwnd) != pid
                or gui.GetClassName(hwnd) != "XLMAIN" or gui.IsWindowEnabled(hwnd)):
            return None
        pending = [uia.ControlFromHandle(dialog)]
        for _ in range(32):
            if not pending:
                break
            node = pending.pop()
            if node.ProcessId != pid or node.IsOffscreen:
                continue
            if node.ControlTypeName == "TextControl":
                text = " ".join(node.Name.lower().split())
                if any(s in text for s in ("无法粘贴数据", "不能粘贴数据", "cannot paste the data",
                                           "can’t paste the data", "can't paste the data")):
                    return "refused"
                if any(s in text for s in ("您粘贴的数据与选择的数据大小不一样", "粘贴区域大小不同",
                                           "copy area and the paste area", "data you're pasting isn't the same size")):
                    return "size"
            elif node.ControlTypeName in ("WindowControl", "PaneControl", "GroupControl", "CustomControl"):
                pending.extend(reversed(node.GetChildren()[:16]))
    except (AttributeError, OSError, gui.error, ctypes.COMError, ValueError):
        pass
    return None


def require_grid_for_goto(session, hwnd):
    """Protect against Ctrl+G during chart editing or after a ribbon transition."""
    check_target(session, hwnd)
    ctrl = uia.GetFocusedControl()
    if not ctrl or ctrl.ProcessId != session.target[0][1]:
        raise focus.StopFocus("[CONTEXT_LOST] 无法确认 Excel 焦点，未打开定位。")
    ctrl = grid_focus(hwnd, ctrl)
    if ctrl.ControlTypeName == "ImageControl" or (
        ctrl.ControlTypeName == "EditControl" and ctrl.Name in {"图表标题", "Chart Title"}
    ):
        raise focus.StopFocus("[CONTEXT_LOST] 仍选中对象或图表标题。先退出对象并核对网格焦点。")
    if ctrl.ClassName != "XLSpreadsheetCell" or ctrl.IsOffscreen or not ctrl.IsEnabled:
        raise focus.StopFocus("[CONTEXT_LOST] Excel 尚未回到网格，未打开定位。")


def grid_pane(hwnd, pid):
    """Excel briefly exposes a pane instead of a cell after leaving a chart."""
    desk = gui.FindWindowEx(hwnd, 0, "XLDESK", None)
    if not desk or not gui.IsWindowVisible(desk) or not gui.IsWindowEnabled(desk):
        return False
    child = focused_child(hwnd)
    if not child or not (child == desk or (
            gui.GetClassName(child) == "EXCEL7" and gui.GetParent(child) == desk)):
        return False
    ctrl = uia.GetFocusedControl()
    return bool(ctrl and ctrl.ProcessId == pid and ctrl.ClassName == "XLDESK"
                and ctrl.ControlTypeName == "PaneControl" and ctrl.NativeWindowHandle == desk
                and ctrl.IsEnabled and not ctrl.IsOffscreen and focused_child(hwnd) == child)


def tab_editor(hwnd):
    child = focused_child(hwnd)
    if (child and gui.GetClassName(child) == "EXCEL="
            and gui.GetClassName(gui.GetParent(child)) == "XLDESK"
            and gui.IsWindowVisible(child) and gui.IsWindowEnabled(child)):
        return child
    return 0


def check_sheet_names(old, new):
    for name in (old, new):
        if (not isinstance(name, str) or not name.strip() or len(name.encode("utf-16-le")) > 62
                or name.startswith("'") or name.endswith("'") or re.search(r"[:\\/?*\[\]\x00-\x1f]", name)):
            raise ValueError("需要合法的 Excel 工作表原名 expected_sheet 和新名 name。")
    if old == new:
        raise ValueError("新旧表名相同。")


def workbook_name(value):
    if (not isinstance(value, str) or not value.strip() or value != value.strip()
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', value)
            or PureWindowsPath(value).suffix.casefold() not in {".xlsx", ".xlsm", ".xlsb", ".xls"}):
        raise ValueError("excel_name 需要带扩展名的 Excel 文件名，不含路径。")
    return value


def matching_workbooks(name):
    """Find same-basename XLMAINs even when minimized, with or without extensions."""
    name = workbook_name(name)
    names = (name.casefold(), PureWindowsPath(name).stem.casefold())
    matches = []

    def collect(hwnd, _):
        try:
            if not gui.IsWindowVisible(hwnd) or gui.GetClassName(hwnd) != "XLMAIN":
                return
            title = gui.GetWindowText(hwnd).strip().casefold()
            # Allow Excel window suffixes and the read-only decoration.
            for candidate in names:
                if title.startswith(candidate) and re.fullmatch(
                    r"(?::\d+| - \d+)?(?:\s*\[[^]]+\])?(?:\s*[-–]\s*(?:microsoft )?excel)?",
                    title[len(candidate):],
                ):
                    matches.append((hwnd, focus.window_pid(hwnd), bool(gui.IsIconic(hwnd))))
                    return
        except (OSError, gui.error):
            return

    gui.EnumWindows(collect, None)
    return matches


def preflight(name):
    matches = matching_workbooks(name)
    if not matches:
        return "Excel: 未发现同名顶层窗口，仍需核对目录及覆盖提示。"
    activity.count("excel_conflicts")
    return (f"[EXCEL_NAME_CONFLICT] 同名候选 (hwnd,PID,最小化) {matches[:8]}。"
            "保留旧窗口，打开时用 Excel /x 隔离，同批末步 await_excel(name=文件名) 确认新实例。")


def guard_explorer_open(hwnd, name):
    """Excel's DDE open may activate an old same-name document instead."""
    if (isinstance(name, str) and name.casefold().endswith((".xlsx", ".xlsm", ".xlsb", ".xls"))
            and gui.GetClassName(hwnd) == "CabinetWClass"):
        notice = preflight(name)
        if notice.startswith("[EXCEL_NAME_CONFLICT]"):
            raise focus.StopFocus(notice + " 未双击。")


def await_instance(session, name, previous_pids, original_input, timeout):
    """Only observe a GUI launch made explicitly by the caller. Never launch
    anything here and never fallback to a title match in an existing process.
    """
    deadline = time.monotonic() + timeout
    previous = None
    while True:
        session.checkpoint()
        if session.owner.shared_input_at != original_input:
            raise focus.StopFocus("[FOCUS_CHANGED] 等待独立实例期间用户输入变化。")
        fresh = [(h, pid) for h, pid, minimized in matching_workbooks(name)
                 if not minimized and pid not in previous_pids]
        if len(fresh) > 1:
            raise focus.StopFocus("[WINDOW_AMBIGUOUS] 出现多个新实例，未自动选择。")
        current = None
        if fresh:
            hwnd, pid = fresh[0]
            if (gui.GetForegroundWindow() == hwnd and gui.IsWindowEnabled(hwnd)
                    and not focus.input_warning(hwnd)):
                stamp = focus.window_stamp(hwnd)
                if stamp[1] == pid and stamp == previous:
                    session.checkpoint()
                    if (gui.GetForegroundWindow() == hwnd and focus.window_stamp(hwnd) == stamp
                            and session.owner.shared_input_at == original_input):
                        return hwnd, pid
                current = stamp
        previous = current
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise focus.StopFocus("[WINDOW_TIMEOUT] 未确认新进程中的同名工作簿。未切换、未重放。")
        time.sleep(min(.06, remaining))


def guard_save_as(hwnd, text):
    if not text.casefold().endswith((".xlsx", ".xlsm", ".xlsb", ".xls")):
        return
    if gui.GetClassName(hwnd) != "#32770" or gui.GetWindowText(hwnd).casefold() not in (
        "另存为", "save as", "另存新檔"
    ):
        return
    pid = focus.window_pid(hwnd)
    name = PureWindowsPath(text).name
    if not name or re.search(r'[<>:"/\\|?*\x00-\x1f]', name):
        return
    for other, process, _ in matching_workbooks(name):
        # Don't block Ctrl+S/Save As on the document itself. A disabled owner
        # is distinguishable from another workbook by its actual owner chain.
        if process == pid and gui.GetAncestor(hwnd, 3) != other:
            activity.count("excel_conflicts")
            raise focus.StopFocus(
                f"[EXCEL_NAME_CONFLICT] 本进程已有同名候选 hwnd:{other}，未粘贴。"
                "请在新实例中处理或另用临时文件名，勿关闭旧工作簿。"
            )
