"""Click-through activity window. Runs outside the stdio server and UIA thread."""
import ctypes as ct
from ctypes import wintypes as wt
from functools import lru_cache
import json
import os
import queue
import sys
import threading
import time

import win32gui as gui
from PIL import Image, ImageDraw, ImageFont

from windows_mcp.desktop.flash_overlay import _push_bitmap
from windows_mcp.desktop import operation_queue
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


def main():
    user = ct.WinDLL("user32", use_last_error=True)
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
    icon = Image.new("RGBA", (60, 64))
    pen = ImageDraw.Draw(icon)
    pen.polygon([(1, 1), (4, 47), (15, 36), (26, 58), (37, 52), (26, 31), (44, 30)],
                fill="#12CCAC", outline="#113446", width=3)
    pen.ellipse((35, 38, 58, 61), fill="#14202C", outline="#5DE3CD", width=2)
    pen.text((47, 49), "AI", font=font(12, True), fill="white", anchor="mm")
    icon = icon.resize((round(40 * scale), round(43 * scale)), Image.Resampling.LANCZOS)
    radius = round(21 * scale)
    frames = []
    for clicked in (False, True):
        frame = Image.new("RGBA", (icon.width + radius, icon.height + radius))
        if clicked:
            draw = ImageDraw.Draw(frame)
            draw.ellipse((1, 1, 2*radius-1, 2*radius-1), fill="#ffb60044",
                         outline="#ff9800", width=max(2, round(3*scale)))
        frame.alpha_composite(icon, (radius, radius))
        frames.append(premultiplied_bgra(frame, 1))
    ring_until = 0
    marker_until = 0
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
            event = events.get(timeout=0.05 if ring_until or busy else 0.2)
            if event is None:
                break
            if event[0] == "pointer":
                _, mx, my, clicked = event
                mx, my = mx - radius, my - radius
                _push_bitmap(marker, mx, my, *frame.size, frames[int(clicked)])
                gui.SetWindowPos(marker, -1, mx, my, *frame.size, 0x0050)
                ring_until = time.monotonic() + .55 if clicked else 0
                marker_until = time.monotonic() + 2.4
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
        if ring_until and time.monotonic() > ring_until:
            _push_bitmap(marker, mx, my, *frame.size, frames[0])
            ring_until = 0
        if marker_until and time.monotonic() > marker_until:
            gui.ShowWindow(marker, 0)
            marker_until = 0
        if not current:
            continue
        previous_caption = caption
        if current != old or time.monotonic() >= refresh:
            refresh = time.monotonic() + 0.2
            caption = "MCP  /  PERSONAL"
            try:
                info = operation_queue.shared().status(parent)
                if info["active"] and info["this_server"] != 1:
                    gui.ShowWindow(hwnd, 0)
                    gui.ShowWindow(marker, 0)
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
