"""Single-dispatch Explorer rename, with separate edit and committed-item receipts."""

import ctypes
import ntpath
import time

import win32gui as gui

from windows_mcp import uia
from windows_mcp.desktop import excel_guard, focus_recovery as focus, paste_verify
from windows_mcp.desktop.text_finder import escape_guard
from windows_mcp.infrastructure import activity


def validate(step):
    if step.keys() - {"op", "action", "rename_from", "text", "wait_after"}:
        raise ValueError("rename_item 只接受 rename_from、text 和 wait_after。")
    for key in ("rename_from", "text"):
        name = step.get(key)
        if (not isinstance(name, str) or not name.strip() or name in {".", ".."}
                or ntpath.basename(name) != name or ntpath.isreserved(name)
                or len(name.encode("utf-16-le")) > 510):
            raise ValueError(f"rename_item 的 {key} 需要有效的单个文件或目录名。")
    if step["rename_from"] == step["text"]:
        raise ValueError("rename_item 需要不同的新名称。")


def _editor(hwnd, pid, *, ensure_single=False):
    """Match the native focused child and its UIA role, even if the first provider is stale."""
    child = excel_guard.focused_child(hwnd)
    if not child or gui.GetClassName(child) != "Edit":
        return None
    for fetch in (uia.GetFocusedControl, lambda: uia.ControlFromHandle(child)):
        try:
            ctrl = fetch()
            if (not ctrl or ctrl.NativeWindowHandle != child or ctrl.ProcessId != pid
                    or ctrl.ClassName != "UIRenameTextElement" or ctrl.ControlTypeName != "EditControl"
                    or not ctrl.HasKeyboardFocus or ctrl.IsPassword or not ctrl.IsEnabled or ctrl.IsOffscreen):
                continue
            parent = ctrl.GetParentControl()
            if (not parent or parent.ClassName != "UIItemsView" or parent.ProcessId != pid
                    or not parent.NativeWindowHandle
                    or gui.GetAncestor(parent.NativeWindowHandle, 2) != hwnd):
                continue
            pattern = ctrl.GetPattern(uia.PatternId.ValuePattern)
            if pattern and not pattern.IsReadOnly:
                if ensure_single:
                    selected = parent.GetPattern(uia.PatternId.SelectionPattern)
                    if selected and len(selected.GetSelection()) > 1:
                        paste_verify.reject("不支持同时更改多个项目，未写入")
                return child, parent.NativeWindowHandle, pattern.Value
        except (OSError, gui.error, AttributeError, ctypes.COMError):
            continue
    return None


def _committed(hwnd, pid, child, view, name):
    """Only accept an item in the original file list, never text in a still-open editor."""
    if excel_guard.focused_child(hwnd) == child or gui.GetAncestor(view, 2) != hwnd:
        return False
    parent = uia.ControlFromHandle(view)
    if (not parent or parent.ClassName != "UIItemsView" or parent.NativeWindowHandle != view
            or parent.ProcessId != pid):
        return False
    selection = parent.GetPattern(uia.PatternId.SelectionPattern)
    if selection:
        items = selection.GetSelection()
        if len(items) != 1:
            return False
        item = items[0]
    else:
        item = uia.GetFocusedControl()
        if not item or not item.HasKeyboardFocus:
            return False
        selected = item.GetPattern(uia.PatternId.SelectionItemPattern)
        if not selected or not selected.IsSelected:
            return False
    return (item.ControlTypeName in {"ListItemControl", "DataItemControl"}
            and item.ProcessId == pid and item.GetParentControl().NativeWindowHandle == view
            and item.Name == name)


def rename_item(desktop, owner, step, *, expected, wait_after):
    """The caller opens the inline editor explicitly, e.g. Ctrl+Shift+N or F2."""
    from windows_mcp.tools import batch

    validate(step)
    old, new = step["rename_from"], step["text"]
    hwnd = expected
    if (not hwnd or gui.GetForegroundWindow() != hwnd or gui.GetClassName(hwnd) != "CabinetWClass"
            or focus.input_warning(hwnd)):
        paste_verify.reject("需要前台资源管理器窗口")
    receipt = paste_verify.Receipt(hwnd, focus.window_stamp(hwnd), owner, owner.shared_input_at)
    pid = receipt.stamp[1]

    def guard():
        escape_guard.check()
        receipt.guard()
        if not gui.IsWindowEnabled(hwnd):
            paste_verify.reject("资源管理器出现对话框，未确认任何提示")

    def poll(read, limit, reason):
        deadline = time.monotonic() + limit
        while True:
            guard()
            try:
                value = read()
            except (OSError, gui.error, AttributeError, ctypes.COMError):
                value = None
            if value:
                guard()
                return value
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                paste_verify.reject(reason)
            activity.count("rename_rechecks")
            batch._sleep_interruptible(min(.025, remaining))

    def initial():
        current = _editor(hwnd, pid, ensure_single=True)
        if current and current[2]:
            if current[2] != old:
                paste_verify.reject("原名称不符，未写入")
            return current[:2]

    child, view = poll(initial, .85, "未找到可读写的资源管理器改名框")

    def require(value):
        guard()
        if _editor(hwnd, pid) != (child, view, value):
            paste_verify.reject("改名框或名称变化，未继续")
        guard()

    before, prior = batch._clipboard_before_write(lambda: require(old))
    require(old)
    if not uia.SetClipboardText(new, expected_sequence=before):
        paste_verify.reject("剪贴板写入失败")
    seq = batch._clipboard_seq()
    try:
        require(old)
        desktop.shortcut("ctrl+a")
        batch._sleep_interruptible(.02)
        if seq < 0 or uia.GetClipboardText() != new:
            paste_verify.reject("剪贴板内容变化")
        require(old)
        if batch._clipboard_seq() != seq:
            paste_verify.reject("派发前剪贴板变化")
        desktop.shortcut("ctrl+v")
        try:
            poll(lambda: _editor(hwnd, pid) == (child, view, new), .6, "未读回新名称，未提交")
            require(new)
            desktop.shortcut("enter")
            poll(lambda: _committed(hwnd, pid, child, view, new), 1.5, "无法确认提交后的选中项")
        except focus.StopFocus as exc:
            activity.count("rename_unconfirmed")
            raise focus.StopFocus(f"{exc} [DISPATCHED_ONCE] 请只读复核，勿重放。") from exc
    finally:
        batch._restore_clipboard(seq, new, prior)
    owner.record_step_current()
    activity.count("explorer_renames")
    activity.count("paste_verified")
    batch._sleep_interruptible(wait_after)
    return "rename_item(verified=edit+selection)"
