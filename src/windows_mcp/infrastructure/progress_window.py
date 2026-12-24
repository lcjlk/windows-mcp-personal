"""Click-through activity window. Runs outside the stdio server and UIA thread."""
import ctypes as ct
from ctypes import wintypes as wt
from functools import lru_cache
import json
import math
import os
import queue
import sys
import threading
import time

import win32api
import win32gui as gui
from PIL import Image, ImageDraw, ImageFont

from windows_mcp.desktop.flash_overlay import _push_bitmap
from windows_mcp.desktop.overlay_bitmap import premultiplied_bgra

STATUS = {"running": "正在操作电脑", "done": "操作完成", "paused": "已暂停",
          "stopped": "已停止", "partial": "部分失败", "error": "操作失败"}


@lru_cache(maxsize=16)
def font(size, bold):
    for name in (("msyhbd.ttc", "msyh.ttc", "simhei.ttf") if bold else ("msyh.ttc", "simhei.ttf")):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def render(scale, label, completed, total, status, caption="MCP  /  PERSONAL"):
    def px(n):
        return round(n * scale)

    image = Image.new("RGBA", (px(412), px(78)))
    draw = ImageDraw.Draw(image)
    running = status == "running"
    color = "#5de3cd" if running else "#87edac" if status == "done" else "#ffbf75"

    waiting = running and label.startswith("等待空闲")
    if waiting:
        color = "#ffbf75"

    def box(a, b, c, d, radius, fill):
        draw.rounded_rectangle(tuple(map(px, (a, b, c, d))), px(radius), fill)

    def text(x, y, value, size, fill, anchor="lm", bold=False):
        draw.text((px(x), px(y)), value, fill, font(size=px(size), bold=bold), anchor)

    box(0, 0, 411, 77, 17, "#43515e")
    box(1, 1, 410, 76, 16, "#14202c")
    box(17, 16, 25, 24, 4, color)
    text(34, 20, "操作已暂停" if waiting else STATUS[status], 12, color, bold=True)
    text(394, 20, caption, 11, "#9bafc3", "rm", True)
    text(17, 44, label, 16, "#f6f9fc", bold=True)
    if total:
        note = f"已完成 {completed}/{total} 步   {completed * 100 // total}%"
    else:
        note = "执行中" if running else "1/1" if status == "done" else ""
    text(394, 44, note, 12, "#d4dfed", "rm")
    box(18, 62, 394, 66, 2, "#384957")
    fraction = completed / total if total else int(status == "done")
    if fraction:
        box(18, 62, 18 + max(4, 376 * fraction), 66, 2, color)
    elif running and not total:
        left = 18 + abs(time.monotonic() * 260 % 592 - 296)
        box(left, 62, left + 80, 66, 2, color)
    return image


_FRAME = 1 / 60
_PULSE = .300
_PULSE_GAP = .145
_IDLE = 1.5


def _pointer_size(point, scale):
    """Physical pixels on the target monitor, including negative screen origins."""
    try:
        monitor = win32api.MonitorFromPoint(point, 2)
        dx, dy = ct.c_uint(), ct.c_uint()
        if ct.windll.shcore.GetDpiForMonitor(
            ct.c_void_p(int(monitor)), 0, ct.byref(dx), ct.byref(dy)
        ) == 0 and dx.value:
            scale = dx.value / 96
    except (OSError, AttributeError, TypeError, ValueError, win32api.error):
        pass
    return max(32, min(48, round(32 * scale)))


@lru_cache(maxsize=17)
def _pointer_icon(size):
    image = Image.new("RGBA", (128, 128))
    draw = ImageDraw.Draw(image)
    # White keyline and dark rim keep the blue arrow legible on either theme.
    points = [(0, 0), (9, 100), (32, 78), (54, 126), (78, 114), (54, 68), (90, 68)]
    draw.polygon(points, fill="#0763F5", outline="#092058", width=9)
    draw.polygon(points, outline="white", width=4)
    draw.ellipse((73, 73, 126, 126), fill="#082860", outline="white", width=4)
    draw.text((100, 99), "AI", font=font(29, True), anchor="mm", fill="white")
    return image.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=128)
def _pointer_frame(size, pulses):
    """Cache only local feedback artwork, never desktop pixels."""
    inset = round(size * .77)
    side = size + inset
    frame = Image.new("RGBA", (side, side))
    draw = ImageDraw.Draw(frame)
    for tick in pulses:
        t = tick * _FRAME / _PULSE
        radius = round(size * (.23 + .49 * t))
        alpha = round(255 * min(1, (1 - t) * 3))
        box = (inset-radius, inset-radius, inset+radius, inset+radius)
        draw.ellipse(box, outline=(23, 43, 98, alpha), width=round(size * .15))
        draw.ellipse(box, outline=(255, 152, 0, alpha), width=round(size * .10))
    frame.alpha_composite(_pointer_icon(size), (inset, inset))
    return inset, side, premultiplied_bgra(frame, 1)


class _Pointer:
    """Paint-only state, entirely outside the desktop input loop."""

    def __init__(self):
        self.target = self.start = None
        self.began = self.arrival = self.hide_at = 0
        self.pulses = ()
        self.last = None
        self.stopped = False

    def stop(self, marker):
        self.hide_at = 0
        self.paint(marker, time.monotonic())
        self.target = self.start = None
        self.stopped = True

    def position(self, now):
        if now >= self.arrival or self.arrival == self.began:
            return self.target
        t = max(0, (now - self.began) / (self.arrival - self.began))
        t = t * t * (3 - 2 * t)
        return tuple(round(a + (b-a) * t) for a, b in zip(self.start, self.target))

    def update(self, point, clicked, size, now):
        # A UIA call can finish after the user took over. Only a new mark
        # (which requires foreground checks) can start feedback again.
        if self.stopped and clicked:
            return
        self.stopped = False
        self.size = size
        if point != self.target:
            self.start = self.position(now) or point
            self.target = point
            self.began = now
            distance = math.dist(self.start, point)
            self.arrival = now + min(.150, .080 + distance / 10000) if distance else now
            self.pulses = ()
        if clicked:
            # UIA may confirm before the animated arrow arrives. Defer only
            # the visual feedback, never the action or its acknowledgement.
            at = max(self.arrival, now)
            self.pulses = (at, at + _PULSE_GAP) if clicked == 2 else (at,)
        self.hide_at = now + _IDLE

    def timeout(self, now, maximum):
        if not self.hide_at:
            return maximum
        animated = now < self.arrival or (self.pulses and now < self.pulses[-1] + _PULSE)
        return max(0, min(maximum, self.hide_at - now, _FRAME if animated else maximum))

    def paint(self, marker, now):
        if now >= self.hide_at:
            if self.last is not None:
                gui.ShowWindow(marker, 0)
            self.last = None
            self.hide_at = 0
            self.pulses = ()
            return
        x, y = self.position(now)
        rings = tuple(int((now-at) / _FRAME) for at in self.pulses if at <= now < at + _PULSE)
        state = x, y, self.size, rings
        if state == self.last:
            return
        inset, side, pixels = _pointer_frame(self.size, rings)
        x, y = x-inset, y-inset
        _push_bitmap(marker, x, y, side, side, pixels)
        # HWND_TOPMOST, SWP_NOACTIVATE | SWP_SHOWWINDOW
        gui.SetWindowPos(marker, -1, x, y, side, side, 0x0050)
        self.last = state


def main():
    user = ct.WinDLL("user32", use_last_error=True)
    try:
        user.SetThreadDpiAwarenessContext(ct.c_void_p(-4))  # Per-monitor V2
    except AttributeError:
        user.SetProcessDPIAware()
    scale = user.GetDpiForSystem() / 96
    area = wt.RECT()
    user.SystemParametersInfoW(48, 0, ct.byref(area), 0)
    x, y = (area.left + area.right - round(412 * scale)) // 2, area.top + round(12 * scale)
    # NOACTIVATE | LAYERED | TOOLWINDOW | TRANSPARENT | TOPMOST
    hwnd = gui.CreateWindowEx(0x080800A8, "Static", "Windows MCP Personal · 进度",
                              0x80000000, x, y, 0, 0, 0, 0, 0, None)
    user.SetWindowDisplayAffinity(hwnd, 0x11)
    marker = gui.CreateWindowEx(0x080800A8, "Static", "MCP 虚拟指针",
                                0x80000000, 0, 0, 0, 0, 0, 0, 0, None)
    # Keep the live pointer visible only on the interactive desktop.
    user.SetWindowDisplayAffinity(marker, 0x11)
    pointer = _Pointer()
    events = queue.SimpleQueue()

    def read():
        try:
            for line in sys.stdin.buffer:
                events.put(json.loads(line))
        finally:
            events.put(None)

    threading.Thread(target=read, daemon=True).start()
    active = {}
    current = None
    hide_at = 0
    # A venv launcher may sit between the actual worker and this overlay.
    parent = int(sys.argv[1]) if len(sys.argv) > 1 else os.getppid()
    caption = ""
    suppressed = False
    refresh = 0
    while gui.IsWindow(hwnd) and not gui.PumpWaitingMessages():
        old = current
        busy = current and not current[3] and current[4] == "running"
        try:
            event = events.get(timeout=pointer.timeout(time.monotonic(), .05 if busy else .2))
            if event is None:
                break
            if event[0] == "pointer_hide":
                pointer.stop(marker)
                continue
            if event[0] == "pointer":
                _, mx, my, clicked = event
                point = mx, my
                pointer.update(point, clicked, _pointer_size(point, scale), time.monotonic())
                pointer.paint(marker, time.monotonic())
                continue
            ident, label, count, total, status = event
            if status == "running":
                active[ident] = event
                current = event
            else:
                active.pop(ident, None)
                current = next(reversed(active.values()), event)
                hide_at = time.monotonic() + (2.5 if status == "done" else 5)
        except queue.Empty:
            if current and not active and time.monotonic() > hide_at:
                gui.ShowWindow(hwnd, 0)
                current = None
        pointer.paint(marker, time.monotonic())
        if not current:
            continue
        previous_caption = caption
        if current != old or time.monotonic() >= refresh:
            refresh = time.monotonic() + 0.2
            caption = "MCP  /  PERSONAL"
            try:
                # Cooperative pointer-only helpers never draw this secondary
                # panel. Keep server and queue imports off their first frame.
                from windows_mcp.desktop import operation_queue
                info = operation_queue.shared().status(parent)
                if info["active"] and info["this_server"] != 1:
                    gui.ShowWindow(hwnd, 0)
                    pointer.stop(marker)
                    suppressed = True
                    continue
                if info["active"]:
                    caption = info["active"].upper()
                    if info["waiting"]:
                        caption += f"   ·   {info['waiting']} 个操作排队中"
            except Exception:
                pass
        elif suppressed:
            continue
        if current != old or busy or caption != previous_caption or suppressed:
            image = render(scale, *current[1:], caption=caption)
            _push_bitmap(hwnd, x, y, *image.size, premultiplied_bgra(image, 1))
            if not old or suppressed:
                gui.SetWindowPos(hwnd, -1, x, y, *image.size, 0x0050)
                suppressed = False
    if gui.IsWindow(marker):
        gui.DestroyWindow(marker)
    if gui.IsWindow(hwnd):
        gui.DestroyWindow(hwnd)


if __name__ == "__main__":
    main()
