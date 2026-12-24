"""Single-window capture policy shared by every MCP image and OCR path."""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import time

import win32gui as gui

from PIL import Image

from windows_mcp.desktop.window_access import identity

_user = ctypes.WinDLL("user32", use_last_error=True)
_print = _user.PrintWindow
_print.argtypes = (wintypes.HWND, wintypes.HDC, wintypes.UINT)
_print.restype = wintypes.BOOL
_bits = ctypes.WinDLL("gdi32").GetBitmapBits
_bits.argtypes = (wintypes.HBITMAP, wintypes.LONG, ctypes.c_void_p)
_bits.restype = wintypes.LONG


@dataclass(frozen=True)
class Target:
    key: tuple
    title: str
    settle_seconds: float = field(default=0, compare=False)

    @property
    def rect(self):
        return self.key[4:]


def bind(window, region=None, display=None):
    from windows_mcp.tools.window_state import resolve_window_hwnd
    if region is not None or display is not None:
        raise ValueError("[WINDOW_ONLY] 截图禁止 region/display，只允许指定软件的完整窗口。")
    if not isinstance(window, str) or not window.strip():
        raise ValueError("[WINDOW_REQUIRED] 截图须指定 window=窗口标题 或 hwnd:编号。")
    hwnd, title, _ = resolve_window_hwnd(window)
    target = inspect_window(hwnd)
    if title != target.title:
        raise RuntimeError("[TARGET_CHANGED] 指定窗口已变化。")
    return target


def inspect_window(hwnd):
    from windows_mcp.tools.window_state import _is_window_cloaked
    if not hwnd or not gui.IsWindow(hwnd) or _is_window_cloaked(hwnd):
        raise ValueError("[WINDOW_REQUIRED] 需要有效可见的软件窗口。")
    kind = gui.GetClassName(hwnd)
    title = gui.GetWindowText(hwnd)
    if (not title or kind in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                             "#32769", "#32768", "tooltips_class32"}
            or kind.startswith("WindowsMCP") or title.startswith(("Windows MCP Personal", "MCP 虚拟指针"))
            or hwnd in (gui.GetDesktopWindow(), _user.GetShellWindow())):
        raise ValueError("[WINDOW_ONLY] 禁止桌面、任务栏及提示层截图。")
    if _user.IsHungAppWindow(hwnd):
        raise RuntimeError("[WINDOW_BUSY] 目标窗口无响应。")
    key = tuple(identity(hwnd))
    w, h = key[6]-key[4], key[7]-key[5]
    if min(w, h) <= 0 or w*h > 64000000:
        raise ValueError("[WINDOW_ONLY] 窗口尺寸无效。")
    return Target(key, title)


def capture(target):
    """For a requested stable image compare renders, not UIA tree revisions."""
    image = _checked_render(target)
    if target.settle_seconds <= 0:
        return image
    from windows_mcp.desktop.text_finder import escape_guard
    from windows_mcp.infrastructure import activity
    deadline = time.monotonic() + min(5.0, target.settle_seconds)
    previous = None
    matches = 0
    while True:
        signature = image.resize((256, 144), Image.Resampling.BOX).tobytes()
        matches = matches + 1 if signature == previous else 0
        if matches >= 2:
            return image
        if time.monotonic() >= deadline:
            if gui.GetClassName(target.key[0]) == "XLMAIN" and matches < 1:
                raise RuntimeError("[WINDOW_BUSY] Excel 仍在重绘，未交付不稳定的画面。")
            return image
        previous = signature
        due = min(deadline, time.monotonic() + .09)
        while (remaining := due - time.monotonic()) > 0:
            escape_guard.check()
            if activity.cancelled():
                raise RuntimeError("[CANCELLED] 已停止等待画面稳定。")
            time.sleep(min(.02, remaining))
        escape_guard.check()
        image = _checked_render(target)


def _checked_render(target):
    from windows_mcp.desktop.text_finder import escape_guard
    from windows_mcp.infrastructure import activity
    for attempt in range(3):
        escape_guard.check()
        if activity.cancelled():
            raise RuntimeError("[CANCELLED] 已停止绘制。")
        image = _render(target)
        if not isinstance(target, Target):
            raise ValueError("[WINDOW_REQUIRED] 缺少窗口。")
        # A full-size Excel frame must include rendered chrome. Never reject a
        # blank document merely because the client area itself is white.
        if image.width < 640 or image.height < 360 or gui.GetClassName(target.key[0]) != "XLMAIN":
            return image
        if _excel_frame_valid(image) and _excel_layout_valid(target, image):
            return image
        if attempt < 2:
            activity.count("frame_retries")
            request_excel_redraw(target.key[:4])
            for _ in range(4 + attempt * 4):
                escape_guard.check()
                if activity.cancelled():
                    raise RuntimeError("[CANCELLED] 已停止绘制。")
                time.sleep(.016)
    raise RuntimeError("[WINDOW_CAPTURE_FAILED] Excel 绘制不完整，未输出图像。")


def request_excel_redraw(stamp):
    """Queue WM_PAINT for this instance and its children, without activating it."""
    from windows_mcp.infrastructure import activity
    hwnd = stamp[0]
    try:
        if (activity.cancelled() or gui.GetClassName(hwnd) != "XLMAIN"
                or tuple(identity(hwnd))[:4] != stamp or _user.IsHungAppWindow(hwnd)):
            return
        # RDW_INVALIDATE | RDW_ALLCHILDREN. Do not block on a synchronous paint.
        if _user.RedrawWindow(hwnd, None, None, 0x0081):
            activity.count("excel_redraws")
    except (OSError, gui.error):
        return


def _excel_layout_valid(target, image):
    """Check the visible sheet separately from the ribbon and status bar.

    During resize Excel can return a complete ribbon but a collapsed XLDESK,
    scattered paste buttons and no row/column headings across the lower grid.
    Do not require any data in an empty document or inspect other windows.
    """
    hwnd = target.key[0]
    try:
        desk = gui.FindWindowEx(hwnd, 0, "XLDESK", None)
        if not desk or not gui.IsWindowVisible(desk):
            return True  # Backstage, start page or a non-grid window.
        x, y, right, bottom = gui.GetWindowRect(desk)
    except (OSError, gui.error):
        return True
    left, top, _, _ = target.rect
    width, height = right - x, bottom - y
    if width < 100 or height < 80 or bottom - top < image.height * .55:
        return False
    if height < 360 or width < 480:
        return True
    # A white canvas is legal with hidden headings. Reject the torn frame
    # only when the top has painted rows and the lower strips abruptly vanish.
    box = (max(0, x-left), max(0, y-top), min(image.width, right-left),
           min(image.height, bottom-top))
    if box[2] <= box[0] or box[3] <= box[1]:
        return False
    sheet = image.crop(box).convert("L").resize((120, 96), Image.Resampling.BOX)
    pixels = sheet.load()

    def painted_rows(start, end):
        return sum(any(pixels[col, row] < 239 for col in range(5)) for row in range(start, end))
    return painted_rows(0, 24) < 6 or painted_rows(47, 88) >= 2


def _excel_frame_valid(image):
    sample = image.convert("L").resize((160, 96), Image.Resampling.BOX)
    low, high = sample.getextrema()
    if high - low < 18:
        return False
    # Large zero bands can be returned while the ribbon/grid is being rebuilt.
    zeros = sample.histogram()[0]
    return zeros < 160 * 96 * .60


def _render(target):
    """Ask the HWND itself to render. Never sample the desktop or a bounding box."""
    if not isinstance(target, Target):
        raise ValueError("[WINDOW_REQUIRED] 缺少完整窗口绑定。")
    hwnd = target.key[0]
    if inspect_window(hwnd) != target:
        raise RuntimeError("[TARGET_CHANGED] 截图前窗口已变化。")
    left, top, right, bottom = target.rect
    w, h = right-left, bottom-top
    dc = gui.GetWindowDC(hwnd)
    if not dc:
        raise RuntimeError("[WINDOW_CAPTURE_FAILED] 无法创建设备上下文。")
    mem = bitmap = previous = None
    try:
        mem = gui.CreateCompatibleDC(dc)
        bitmap = gui.CreateCompatibleBitmap(dc, w, h)
        previous = gui.SelectObject(mem, bitmap)
        if not _print(hwnd, int(mem), 2):
            raise RuntimeError("[WINDOW_CAPTURE_FAILED] 应用拒绝绘制，未回退到屏幕截图。")
        gui.SelectObject(mem, previous)
        previous = None
        size = w*h*4
        pixels = ctypes.create_string_buffer(size)
        if _bits(int(bitmap), size, pixels) != size:
            raise RuntimeError("[WINDOW_CAPTURE_FAILED] 无法读取完整窗口位图。")
        image = Image.frombytes("RGB", (w, h), pixels.raw, "raw", "BGRX")
    finally:
        if previous is not None:
            gui.SelectObject(mem, previous)
        if bitmap:
            gui.DeleteObject(bitmap)
        if mem:
            gui.DeleteDC(mem)
        gui.ReleaseDC(hwnd, dc)
    if inspect_window(hwnd) != target or image.getbbox() is None:
        raise RuntimeError("[WINDOW_CAPTURE_FAILED] 窗口已变化或返回黑帧，未输出图像。")
    return image
