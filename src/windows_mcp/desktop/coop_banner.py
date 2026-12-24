"""One cooperative control and progress panel, in physical monitor coordinates."""
import ctypes
from dataclasses import dataclass
from functools import lru_cache
import time

import win32api
import win32gui
from PIL import Image, ImageDraw, ImageFont

from windows_mcp.desktop import operation_queue


@dataclass(frozen=True)
class Layout:
    x: int
    y: int
    width: int
    height: int
    scale: float
    compact: bool


def layout(work, dpi):
    left, top, right, bottom = work
    w, h = right - left, bottom - top
    if min(w, h) <= 0:
        raise ValueError("empty work area")
    # Constrain both dimensions on small tablets and in remote sessions.
    scale = min(max(1, dpi / 96), 5, w / 342, h / 420)
    compact = w / scale < 840 or h / scale < 680
    width = round(min(w - 16 * scale, (386 if compact else 494) * scale))
    height = round((58 if compact else 66) * scale)
    return Layout(left + (w - width) // 2, top + round((6 if compact else 10) * scale),
                  width, height, scale, compact)


def active_layout(rects):
    try:
        monitor = win32api.MonitorFromWindow(win32gui.GetForegroundWindow(), 2)
        work = win32api.GetMonitorInfo(monitor)["Work"]
    except (OSError, win32api.error, ValueError, TypeError):
        return layout(rects[0], 96)
    x, y = ctypes.c_uint(), ctypes.c_uint()
    try:
        if ctypes.windll.shcore.GetDpiForMonitor(
                ctypes.c_void_p(int(monitor)), 0, ctypes.byref(x), ctypes.byref(y)) == 0 and x.value:
            return layout(work, x.value)
    except (OSError, AttributeError):
        pass
    return layout(work, 96)


@lru_cache(maxsize=48)
def _font(size, bold):
    for name in (("msyhbd.ttc", "msyh.ttc", "simhei.ttf") if bold else ("msyh.ttc", "simhei.ttf")):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _fit(text, font, space):
    if font.getlength(text) <= space:
        return text
    while text and font.getlength(text + "…") > space:
        text = text[:-1]
    return text + "…" if text else ""


def render(box, event, client, waiting):
    _, label, done, total, status = event
    paused = status == "running" and label.startswith("等待空闲")
    states = {"running": "正在操控", "done": "操作完成", "idle": "协作操控",
              "paused": "已暂停", "stopped": "已停止", "partial": "部分失败", "error": "操作失败"}
    title = "已暂停" if paused else states[status]
    accent = "#FFBF75" if paused or status not in ("running", "done", "idle") else "#5DE3CD"
    w, h, compact = box.width, box.height, box.compact
    image = Image.new("RGBA", (w, h))
    draw = ImageDraw.Draw(image)

    def px(n):
        return round(n * box.scale)

    def face(size, bold=False):
        return _font(max(1, px(size)), bold)

    def text(x, y, value, font, color, anchor="lm"):
        draw.text((x, y), value, fill=color, font=font, anchor=anchor)

    draw.rounded_rectangle((0, 0, w-1, h-1), px(15), "#122130", "#43586C", max(1, px(1)))
    left = px(14 if compact else 18)
    divider = w - px(89 if compact else 124)
    right = divider - px(12 if compact else 16)
    first, second = (px(15), px(35)) if compact else (px(17), px(39))
    dot = px(3)
    draw.ellipse((left, first-dot, left+2*dot, first+dot), accent)
    sub = face(11 if compact else 12, True)
    title_x = left + px(12)
    text(title_x, first, title, sub, accent)
    caption_x = title_x + round(sub.getlength(title)) + px(10)
    caption = client.upper() + (f" · 排队 {waiting}" if waiting else "")
    note = f"{done}/{total}" if total else ""
    if total and not compact:
        note += f"   {done*100//total}%"
    note_width = round(sub.getlength(note))
    text(right, first, note, sub, "#D4DFED", "rm")
    font = face(11 if compact else 12)
    text(caption_x, first, _fit(caption, font, right-caption_x-note_width-px(6)), font, "#A7BED0")
    main = face(14 if compact else 16, True)
    text(left, second, _fit(label, main, right-left), main, "#F7FAFC")
    line = h - px(9)
    draw.rounded_rectangle((left, line-px(2), right, line+px(1)), px(2), "#364B5E")
    if total and done:
        end = min(right, left + max(px(4), round((right-left)*done/total)))
        draw.rounded_rectangle((left, line-px(2), end, line+px(1)), px(2), accent)
    elif not total and status == "running":
        width = (right-left)//4
        begin = left + round(abs(time.monotonic() % 2 - 1) * (right-left-width))
        draw.rounded_rectangle((begin, line-px(2), begin+width, line+px(1)), px(2), accent)
    draw.line((divider, px(11), divider, h-px(11)), fill="#35495D", width=max(1, px(1)))
    key_x, key_y = (divider+w)//2 if compact else divider+px(32), px(18) if compact else h//2
    draw.rounded_rectangle((key_x-px(18), key_y-px(11), key_x+px(18), key_y+px(11)),
                           px(5), "#20364B", "#6D879B", max(1, px(1)))
    text(key_x, key_y, "Esc", face(13, True), "#FFFFFF", "mm")
    text((divider+w)//2 if compact else divider+px(83), px(41) if compact else h//2,
         "退出操控", face(12 if compact else 13), "#E3EFF8", "mm")
    return image


class Progress:
    """Updated under the indicator condition. No tool arguments or window titles."""
    def __init__(self):
        self.running = {}
        self.last = None
        self.until = 0

    def update(self, event):
        if event[-1] == "running":
            self.running[event[0]] = event
        else:
            self.running.pop(event[0], None)
            self.last = event
            self.until = time.monotonic() + (2.5 if event[-1] == "done" else 5)

    def current(self):
        if self.running:
            return next(reversed(self.running.values()))
        if self.last and time.monotonic() < self.until:
            return self.last
        return (0, "等待下一步", 0, 0, "idle")


def queue_caption():
    # Never let another process holding the queue mutex stall the indicator heartbeat.
    if operation_queue.enabled:
        try:
            info = operation_queue.shared().status(timeout_ms=0)
            return info["active"] or "MCP", info["waiting"]
        except (operation_queue.QueueError, OSError, win32api.error):
            pass
    return "MCP", 0
