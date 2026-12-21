"""Pin the actual AI host window. Do not focus arbitrary title matches or switch tabs."""

from dataclasses import dataclass
import os
import re

import psutil
import win32gui as gui
import win32process

_DESKTOP = {
    "chatgpt.exe": "chatgpt",
    "codex.exe": "codex",
    "deepseek harness.exe": "deepseek",
    "deepseek-harness.exe": "deepseek",
    "deepseek.exe": "deepseek",
    "dsh.exe": "deepseek",
    "gemini.exe": "gemini",
    "claude.exe": "claude",
    "cursor.exe": "cursor",
    "code.exe": "vscode",
    "antigravity.exe": "antigravity",
}
_BROWSERS = {
    "msedge.exe",
    "chrome.exe",
    "brave.exe",
    "firefox.exe",
    "msedge_proxy.exe",
    "chrome_proxy.exe",
}
_WEB = {
    "google gemini": "gemini",
    "gemini": "gemini",
    "chatgpt": "chatgpt",
    "deepseek harness": "deepseek",
    "deepseek": "deepseek",
    "claude": "claude",
}


def family(name):
    value = re.sub("[^a-z0-9]", "", name.lower())
    for part, tag in (
        ("deepseek", "deepseek"),
        ("dsh", "deepseek"),
        ("gemini", "gemini"),
        ("chatgpt", "chatgpt"),
        ("codex", "codex"),
        ("claude", "claude"),
        ("cursor", "cursor"),
        ("vscode", "vscode"),
        ("antigravity", "antigravity"),
    ):
        if value.startswith(part) or value.startswith("openai" + part) or value == "google" + part:
            return tag
    return ""


def classify(exe, title):
    exe = exe.lower()
    if exe in _BROWSERS:
        # Only the active tab is visible to us. Require an exact product segment.
        parts = re.split(r"\s+[-–—|]\s+", title.strip().lower())
        return next((_WEB[p] for p in parts if p in _WEB), "")
    return _DESKTOP.get(exe, "")


@dataclass(frozen=True)
class Client:
    hwnd: int
    pid: int
    birth: float
    tag: str
    browser_title: str = ""

    @classmethod
    def read(cls, hwnd):
        if not gui.IsWindowVisible(hwnd) or gui.GetWindow(hwnd, 4) or not gui.IsWindowEnabled(hwnd):
            return None
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        process = psutil.Process(pid)
        exe = process.name().lower()
        if exe not in _BROWSERS and exe not in _DESKTOP:
            return None
        title = gui.GetWindowText(hwnd)
        if not title:
            return None
        tag = classify(exe, title)
        if tag:
            return cls(hwnd, pid, process.create_time(), tag, title if exe in _BROWSERS else "")
        return None


def choose(candidates, parents, hint, foreground, preference):
    if preference == "off":
        return None
    explicit = preference not in ("", "auto")
    desired = family(preference if explicit else hint)
    if explicit and not desired:
        return None
    # Codex on Windows can be hosted by ChatGPT.exe.
    allowed = {desired, "chatgpt"} if desired == "codex" else {desired}
    pool = [c for c in candidates if c.tag in allowed] if explicit else candidates
    for pid in parents:
        matches = [c for c in pool if c.pid == pid]
        if matches:
            pool = matches
            break
    else:
        if desired:
            exact = [c for c in pool if c.tag == desired]
            pool = exact or [c for c in pool if c.tag in allowed]
        else:
            pool = [c for c in pool if c.hwnd == foreground]
    if len(pool) == 1:
        return pool[0]
    return next((c for c in pool if c.hwnd == foreground), None)


def locate(hint):
    candidates = []

    def collect(hwnd, _):
        try:
            client = Client.read(hwnd)
            if client:
                candidates.append(client)
        except OSError, psutil.Error, gui.error:
            pass
        return True

    try:
        gui.EnumWindows(collect, None)
        return choose(
            candidates,
            [p.pid for p in psutil.Process().parents()],
            hint,
            gui.GetForegroundWindow(),
            os.getenv("WINDOWS_MCP_CLIENT", "auto").lower(),
        )
    except OSError, psutil.Error, gui.error:
        return None
