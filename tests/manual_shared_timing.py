"""Use a private input fixture, real elapsed time and an actual desktop return."""

import os
import threading
import time

import win32gui as gui
import win32api
from windows_mcp.desktop import control, focus_recovery as focus, ai_client
from windows_mcp.desktop.text_finder import escape_guard


def main():
    client = ai_client.Client.read(gui.GetForegroundWindow())
    assert client and client.tag in ("chatgpt", "codex")
    os.environ["WINDOWS_MCP_CLIENT"] = client.tag
    owner = control.ControlCoordinator()
    session = focus.Session(owner, escape_guard, False)
    assert session.client and gui.GetForegroundWindow() == session.client.hwnd
    if escape_guard.reset():
        raise RuntimeError("Esc")
    # Represent a held button without generating any input into the user's session.
    owner._mouse_down.add(1)
    owner.shared_input_at = start = time.monotonic()
    try:
        session.wait_shared("wait")
    except focus.StopFocus as exc:
        assert "FOCUS_TIMEOUT" in str(exc) and session.expired
    else:
        raise AssertionError("timeout missing")
    print("busy timeout", round(time.monotonic() - start, 3), flush=True)
    owner._mouse_down.clear()
    session = focus.Session(owner, escape_guard, False)
    assert gui.GetForegroundWindow() == session.client.hwnd
    ready = threading.Event()

    def window():
        nonlocal hwnd
        hwnd = gui.CreateWindow(
            "Static", "MCP · 自动返回计时", 0xCF0000, 350, 380, 480, 180, 0, 0, 0, None
        )
        gui.ShowWindow(hwnd, 5)
        gui.SetForegroundWindow(hwnd)
        ready.set()
        while gui.IsWindow(hwnd):
            gui.PumpWaitingMessages()
            time.sleep(0.02)

    hwnd = 0
    threading.Thread(target=window, daemon=True).start()
    try:
        assert ready.wait(3) and gui.GetForegroundWindow() == hwnd
        session.pin(hwnd)
        owner.shared_input_at = start = time.monotonic()
        session.before(hwnd, "wait")
        print("quiet resume", round(time.monotonic() - start, 3), session.resumes, flush=True)
        assert session.resumes == 1
        start = time.monotonic()
        session.finish("ok")
        time.sleep(4)
        focus.reading(True)
        try:
            assert gui.GetForegroundWindow() == hwnd
            time.sleep(0.45)
        finally:
            focus.reading(False)
        last = 0
        while time.monotonic() - start < 16 and gui.GetForegroundWindow() in (hwnd, 0):
            now = time.monotonic() - start
            if now >= 7.8 and now - last > 0.25:
                quiet = (win32api.GetTickCount() - win32api.GetLastInputInfo()) & 0xFFFFFFFF
                print("check", round(now, 3), "idle", focus.idle(), "quiet_ms", quiet, flush=True)
                last = now
            time.sleep(0.02)
        elapsed = time.monotonic() - start
        observed = gui.GetForegroundWindow()
        assert observed == session.client.hwnd, observed
        for _ in range(25):
            if focus.diagnostics(owner)["events"][-1]["event"] == "returned":
                break
            time.sleep(0.01)
        print("events", focus.diagnostics(owner)["events"][-3:], flush=True)
        assert focus.diagnostics(owner)["events"][-1]["event"] == "returned"
        print("return", round(elapsed, 3), observed, session.client.hwnd)
        assert 8 <= elapsed < 9 and gui.GetForegroundWindow() == session.client.hwnd
    finally:
        focus.cancel_pending()
        if hwnd:
            gui.PostMessage(hwnd, 16, 0, 0)


if __name__ == "__main__":
    main()
