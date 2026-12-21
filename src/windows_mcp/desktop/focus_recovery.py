"""Bounded pre-dispatch recovery. No synthetic mouse/keyboard events or step replay."""

import ctypes
import os
import threading
import time

import win32api
import win32gui as gui

from windows_mcp.desktop import ai_client, operation_queue
from windows_mcp.desktop.window_access import identity, input_warning
from windows_mcp.infrastructure import activity

INTERVAL = 3
LIMIT = 15
READS = frozenset({"WindowState-Tool", "State-Tool", "Screenshot-Tool",
                   "Wait-Tool", "WaitFor-Tool", "DisplayInventory-Tool"})
STANDALONE = frozenset({"Click-Tool", "Type-Tool", "Shortcut-Tool", "Scroll-Tool", "Move-Tool"})


def return_after():
    try:
        return max(0, min(120, int(os.getenv("WINDOWS_MCP_RETURN_AFTER", "8"))))
    except ValueError:
        return 8


class StopFocus(RuntimeError):
    pass


def idle():
    """Last input includes movement, wheel and keys, including some synthetic input."""
    try:
        elapsed = (win32api.GetTickCount() - win32api.GetLastInputInfo()) & 0xFFFFFFFF
        return elapsed >= INTERVAL * 1000 and not any(
            ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000
            for k in (1, 2, 4, 5, 6, 16, 17, 18, 91, 92)
        )
    except OSError, gui.error:
        return False


def activate(hwnd, deadline=None):
    if gui.GetForegroundWindow() == hwnd:
        return True
    try:
        if not idle():
            return False
        # Respect the foreground lock. Never inject Alt, click or attach input queues.
        if gui.IsIconic(hwnd):
            ctypes.windll.user32.ShowWindowAsync(hwnd, 9)
        ctypes.windll.user32.SetForegroundWindow(hwnd)
        # Foreground requests across input queues can complete asynchronously.
        until = time.monotonic() + 0.25
        if deadline is not None:
            until = min(until, deadline)
        while gui.GetForegroundWindow() != hwnd:
            remaining = until - time.monotonic()
            if remaining <= 0 or activity.cancelled():
                return False
            time.sleep(min(0.01, remaining))
        return True
    except OSError, gui.error:
        return False


def window_key(hwnd):
    try:
        return tuple(identity(hwnd)), gui.GetWindowText(hwnd)
    except OSError, gui.error:
        raise StopFocus("[TARGET_CHANGED] 原窗口已关闭、最小化或不可操作。") from None


_pending_lock = threading.Lock()
_pending = None
_readers = 0
_last_read = 0.0


def reading(start):
    """A read or wait is still part of the desktop task. Status probes are not."""
    global _readers, _last_read
    with _pending_lock:
        _readers += 1 if start else -1
        if not start:
            _last_read = time.monotonic()


def cancel_pending():
    global _pending
    with _pending_lock:
        if _pending is not None:
            _pending.set()
            _pending = None


def _wait_for_client(client, stop, order=None, target=None, delay=0, cancelled=None):
    """No task, tool arguments or replay callback are retained."""
    global _pending
    started = time.monotonic()

    def ready():
        return not _readers and time.monotonic() >= max(started, _last_read) + delay

    def still_valid():
        if stop.is_set() or (cancelled is not None and cancelled.is_set()):
            return False
        if target is None:
            return True
        hwnd = target[0][0]
        return gui.GetForegroundWindow() == hwnd and window_key(hwnd) == target and not input_warning(hwnd)

    try:
        while not stop.wait(0.15):
            if order is not None and operation_queue.shared().superseded(order):
                return
            if ctypes.windll.user32.GetAsyncKeyState(27) & 0x8001:
                return
            fg = gui.GetForegroundWindow()
            if fg == client.hwnd or not gui.IsWindow(client.hwnd):
                return
            if cancelled is not None and cancelled.is_set():
                return
            if target is not None:
                if fg != target[0][0]:
                    return
                with _pending_lock:
                    if not ready():
                        continue
                # Avoid a surprise switch long after the last interaction.
                if time.monotonic() > max(started, _last_read) + delay + 120:
                    return
            if not idle():
                continue
            if ai_client.Client.read(client.hwnd) != client:
                return
            with _pending_lock:
                if _pending is not stop or not still_valid():
                    return
                if target is not None and not ready():
                    continue
                if not idle():
                    continue
                if order is not None:
                    # Do not steal focus from another client's newer operation.
                    with operation_queue.shared().turn(expected=order):
                        if (idle() and ai_client.Client.read(client.hwnd) == client
                                and still_valid() and not operation_queue.superseded()):
                            if not activate(client.hwnd) and idle():
                                gui.FlashWindow(client.hwnd, True)
                    return
                if not activate(client.hwnd):
                    if not idle():
                        continue
                    gui.FlashWindow(client.hwnd, True)
                return
    except Exception:
        # Never try another client if the original one is gone.
        return
    finally:
        with _pending_lock:
            if _pending is stop:
                _pending = None


def defer_return(client, *, target=None, delay=0):
    global _pending
    stop = threading.Event()
    with _pending_lock:
        if _pending is not None:
            _pending.set()
        _pending = stop
    threading.Thread(
        target=_wait_for_client,
        args=(client, stop, operation_queue.ticket(), target, delay, activity.cancel_flag.get()),
        daemon=True, name="MCP delayed return"
    ).start()


def arm_fallback(client, target, delay):
    """Only the still-visible, original task may yield to the identified host."""
    if not client or not target or operation_queue.superseded() or activity.cancelled():
        return
    hwnd = target[0][0]
    if hwnd == client.hwnd or gui.GetForegroundWindow() != hwnd:
        return
    try:
        current = window_key(hwnd)
        # A successful save can legitimately have changed the title.
        if current[0][:4] == target[0][:4]:
            defer_return(client, target=current, delay=delay)
    except (StopFocus, OSError, gui.error):
        return


def minimize_task(target, client):
    if not target:
        return False
    hwnd = target[0][0]
    try:
        if client and client.hwnd == hwnd:
            return False
        if gui.GetForegroundWindow() == hwnd or gui.IsIconic(hwnd):
            return False
        if input_warning(hwnd) or window_key(hwnd) != target:
            return False
        if gui.GetForegroundWindow() == hwnd:
            return False
        # SW_SHOWMINNOACTIVE: do not activate the task while minimizing.
        return bool(ctypes.windll.user32.ShowWindowAsync(hwnd, 7))
    except Exception:
        return False


class Session:
    def __init__(self, owner, guard, should_return=True):
        cancel_pending()
        enabled = os.getenv("WINDOWS_MCP_CLIENT", "auto").lower() != "off"
        self.owner = owner
        self.guard = guard
        self.client = ai_client.locate(activity.client_name.get()) if enabled else None
        self.should_return = should_return and enabled
        self.return_enabled = enabled
        self.budget = LIMIT
        self.target = None
        self.resumes = 0
        self.expired = False
        self.returned = False

    def checkpoint(self):
        self.guard.check()
        self.owner.checkpoint_current()
        if activity.cancelled():
            raise StopFocus("[CANCELLED] 客户端已取消。")

    def pin(self, hwnd):
        self.target = window_key(hwnd)

    def before(self, hwnd, op):
        self.checkpoint()
        if self.target is None:
            self.pin(hwnd)
        original, title = self.target
        if original[0] != hwnd:
            raise StopFocus("[TARGET_CHANGED] 目标窗口已更换。")
        if gui.GetForegroundWindow() == hwnd:
            current, current_title = window_key(hwnd)
            if original[:4] != current[:4]:
                raise StopFocus("[TARGET_CHANGED] 原进程已更换。")
            # Title and layout can legitimately change during uninterrupted work.
            self.target = current, current_title
            return
        start = time.monotonic()
        deadline = start + self.budget
        try:
            next_check = start + INTERVAL
            while self.budget > 0:
                now = time.monotonic()
                if now >= deadline:
                    break
                activity.waiting(deadline - now)
                due = min(deadline, next_check)
                while (remaining := due - time.monotonic()) > 0:
                    self.checkpoint()
                    time.sleep(min(0.05, remaining))
                self.checkpoint()
                if next_check > deadline or time.monotonic() > deadline + 0.1:
                    break
                next_check += INTERVAL
                if not idle() or time.monotonic() >= deadline:
                    continue
                if window_key(hwnd) != (original, title) or input_warning(hwnd):
                    raise StopFocus(
                        "[TARGET_CHANGED] 原窗口内容标识、位置或权限已变化，请重新观察。"
                    )
                self.checkpoint()
                if not activate(hwnd, deadline):
                    continue
                self.checkpoint()
                if not idle() or gui.GetForegroundWindow() != hwnd:
                    continue
                if window_key(hwnd) != self.target:
                    raise StopFocus("[TARGET_CHANGED] 恢复后窗口已变化。")
                self.resumes += 1
                activity.nested(op)
                return
            self.expired = True
            raise StopFocus("[FOCUS_TIMEOUT] 累计等待已达 15 秒，未执行下一步。")
        finally:
            self.budget = max(0, self.budget - (time.monotonic() - start))

    def _settle(self):
        # The final keyboard shortcut also advances GetLastInputInfo. Give it a
        # single quiet interval, but abandon the switch on any fresh user input.
        if self.expired or idle() or not self.target:
            return
        hwnd = self.target[0][0]
        if gui.GetForegroundWindow() != hwnd:
            return
        stamp = win32api.GetLastInputInfo()
        end = time.monotonic() + min(INTERVAL, self.budget)
        while time.monotonic() < end and not idle():
            if (
                activity.cancelled()
                or self.guard.pressed()
                or win32api.GetLastInputInfo() != stamp
                or gui.GetForegroundWindow() != hwnd
            ):
                return
            time.sleep(0.05)

    def finish(self, report):
        if self.returned or activity.cancelled() or self.guard.pressed():
            return report
        self.returned = True
        if self.resumes:
            report += f"\n[RESUMED] {self.resumes}"
        if self.expired:
            if minimize_task(self.target, self.client):
                report += "\n[MINIMIZE_REQUESTED]"
            else:
                report += "\n[MINIMIZE_SKIPPED]"
            if not self.return_enabled:
                return report
        elif not self.should_return:
            if self.return_enabled and (delay := return_after()):
                arm_fallback(self.client, self.target, delay)
            return report
        if operation_queue.superseded():
            return report + "\n[RETURN_SKIPPED] 已有其他桌面操作排队。"
        c = self.client
        if not c:
            return report + "\n[RETURN_SKIPPED] 未唯一识别客户端。"
        try:
            self._settle()
            if activity.cancelled() or self.guard.pressed() or operation_queue.superseded():
                return report
            if ai_client.Client.read(c.hwnd) != c:
                return report + "\n[RETURN_SKIPPED] 客户端窗口已变化。"
            if gui.GetForegroundWindow() == c.hwnd:
                return report
            if idle() and activate(c.hwnd):
                return report + f"\n[RETURNED] {c.tag}"
            if self.expired and not idle():
                defer_return(c)
                return report + f"\n[RETURN_PENDING] {c.tag}"
            if not self.expired and not idle() and return_after():
                arm_fallback(c, self.target, 0)
            gui.FlashWindow(c.hwnd, True)
            return report + f"\n[RETURN_NOTICE] {c.tag} 用户忙或系统限制，未抢焦点。"
        except Exception:
            return report + "\n[RETURN_SKIPPED] 无法确认客户端。"
