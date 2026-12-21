"""A private target position and UI Automation actions, never a system mouse."""

import ctypes
import os

import win32gui

from windows_mcp import uia
from windows_mcp.infrastructure import activity
from windows_mcp.uia.enums import ScrollAmount


class Unavailable(RuntimeError):
    def __init__(self, message):
        super().__init__(f"[VIRTUAL_POINTER] {message}。不会接管系统鼠标。")


def enabled():
    return os.getenv("WINDOWS_MCP_POINTER", "system").lower() != "system"


_position = None


def check_buttons():
    if any(ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 4, 5, 6)):
        raise Unavailable("用户正在按住鼠标键，操作已暂停")


def _window(point):
    check_buttons()
    hwnd = win32gui.WindowFromPoint(point)
    fg = win32gui.GetForegroundWindow()
    if not hwnd or not fg or win32gui.GetAncestor(hwnd, 2) != fg:
        raise Unavailable("目标不在前台窗口内或已被遮挡，请重新观察")
    return fg


def mark(x, y):
    global _position
    point = int(x), int(y)
    _position = point, _window(point)
    activity.pointer(*point)


def _control(point):
    mark(*point)
    control = uia.ControlFromPoint(*point)
    if control is None or not control.IsEnabled:
        raise Unavailable("找不到可用的目标控件")
    _recheck(point)
    return control


def _recheck(point):
    if (point, _window(point)) != _position:
        raise Unavailable("窗口已变化，请重新观察")


def _pattern(control, kind):
    getter = getattr(control, "Get" + kind + "Pattern", None)
    return getter() if getter else None


def runtime_key(control):
    """A process-local UIA identity, never a screen coordinate."""
    try:
        rid = control.GetRuntimeId()
        if rid:
            return "rid:" + ".".join(map(str, rid))
    except Exception:
        pass
    return None


def _matches(control, target):
    key = target.get("key") or ""
    if key.startswith("rid:") and runtime_key(control) != key:
        return False
    return (
        control.ControlTypeName == target["type"] + "Control"
        and (control.Name or "").strip() == target["name"]
    )


def _hit(point, target):
    """Allow a button's decorative child, never an unrelated actionable sibling."""
    if _window(point) != target["hwnd"]:
        raise Unavailable("窗口已切换，请刷新 WindowState")
    ctrl = uia.ControlFromPoint(*point)
    for _ in range(4):
        if ctrl is None or not ctrl.IsEnabled:
            return None
        if _matches(ctrl, target):
            return ctrl
        if ctrl.ControlTypeName not in ("TextControl", "ImageControl"):
            break
        ctrl = ctrl.GetParentControl()
    return None


def verified_hit(point, target):
    control = _hit(point, target)
    if control is None:
        raise Unavailable("目标已变化，未点击，请刷新 WindowState")
    _recheck(point)
    return control


def locate_cached(target, dx=0, dy=0):
    """Resolve a moved element once by its original ID, before dispatching input."""
    from windows_mcp.desktop.text_finder import escape_guard

    hwnd = target["hwnd"]
    if hwnd != win32gui.GetForegroundWindow() or not target["enabled"]:
        raise Unavailable("缓存目标不可用，请刷新 WindowState")
    point = target["x"] + dx, target["y"] + dy
    if _hit(point, target) is not None:
        return point
    if target["key"].startswith("rid:"):
        stack = [(uia.ControlFromHandle(hwnd), 0)]
        for _ in range(500):
            if not stack:
                break
            escape_guard.check()
            ctrl, depth = stack.pop()
            if ctrl is None:
                continue
            if runtime_key(ctrl) == target["key"]:
                if not _matches(ctrl, target) or not ctrl.IsEnabled:
                    break
                r = ctrl.BoundingRectangle
                if r.right <= r.left or r.bottom <= r.top:
                    break
                point = (int(r.left + r.right) // 2 + dx, int(r.top + r.bottom) // 2 + dy)
                if _hit(point, target) is not None:
                    return point
                break
            if depth < 9:
                stack.extend((c, depth + 1) for c in reversed(ctrl.GetChildren()[:60]))
    raise Unavailable("目标已变化或被遮挡，未点击，请刷新 WindowState")


def click(point, button, clicks, *, target=None):
    if clicks == 0:
        raise Unavailable("无法模拟系统悬停，可用 Move 标记位置")
    if clicks != 1 or button != "left":
        raise Unavailable("仅支持控件左键单击")
    if target is None:
        control = _control(point)
    else:
        mark(*point)
        control = verified_hit(point, target)
    if control.ControlTypeName in ("TextControl", "ImageControl"):
        parent = control.GetParentControl()
        if (parent is not None and parent.IsEnabled and parent.ControlTypeName in
                ("ButtonControl", "CheckBoxControl", "RadioButtonControl", "TabItemControl",
                 "HyperlinkControl", "MenuItemControl")):
            control = parent
    if control.ControlTypeName == "EditControl":
        _recheck(point)
        if not control.SetFocus():
            raise Unavailable("输入框无法获得焦点")
        return "focus"
    for kind, action in (("Invoke", "Invoke"), ("SelectionItem", "Select"), ("Toggle", "Toggle")):
        pattern = _pattern(control, kind)
        if pattern is not None:
            _recheck(point)
            if not getattr(pattern, action)(waitTime=0):
                raise Unavailable("控件未确认操作结果，请先核对状态")
            return action
    raise Unavailable("控件不支持原生单击，可尝试键盘导航")


def write(point, text, clear, caret, enter):
    if enter:
        raise Unavailable("请将提交操作与填值分开，核对焦点后再提交")
    control = _control(point)
    if control.IsPassword:
        raise Unavailable("不读取密码框")
    pattern = _pattern(control, "Value")
    if pattern is None or pattern.IsReadOnly:
        raise Unavailable("目标不支持直接写入")
    old = pattern.Value or ""
    if old and not clear and caret == "idle":
        raise Unavailable("无法确定插入点，请指定 start、end 或 clear=true")
    new = text if clear else text + old if caret == "start" else old + text
    _recheck(point)
    if not pattern.SetValue(new, waitTime=0) or pattern.Value != new:
        raise Unavailable("写入结果未能核实，勿自动重试")
    return "UIA ValuePattern"


def scroll(loc, axis, direction, count, checkpoint):
    if loc is None:
        if not _position:
            raise Unavailable("滚动请提供 loc 或先执行 Move")
        point = _position[0]
        _recheck(point)
    else:
        point = tuple(loc)
    control = _control(point)
    if direction not in {"vertical": ("up", "down"), "horizontal": ("left", "right")}.get(axis, ()):
        raise ValueError("Invalid scroll direction")
    amount = (
        ScrollAmount.SmallDecrement if direction in ("up", "left") else ScrollAmount.SmallIncrement
    )
    args = (
        (ScrollAmount.NoAmount, amount) if axis == "vertical" else (amount, ScrollAmount.NoAmount)
    )
    for _ in range(10):
        if control is None:
            break
        pattern = _pattern(control, "Scroll")
        if pattern is not None and getattr(
            pattern, "VerticallyScrollable" if axis == "vertical" else "HorizontallyScrollable"
        ):
            for _ in range(count):
                checkpoint()
                _recheck(point)
                if not pattern.Scroll(*args, waitTime=0):
                    raise Unavailable("滚动未确认，请检查当前位置")
            return
        if control.NativeWindowHandle == _position[1]:
            break
        control = control.GetParentControl()
    raise Unavailable("控件未提供原生滚动接口")
