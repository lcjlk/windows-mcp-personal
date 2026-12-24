"""Bounded pre-dispatch recovery. No synthetic mouse/keyboard events or step replay."""

import ctypes
from collections import deque
from contextlib import contextmanager
import os
import threading
import time

import win32api
import win32gui as gui
import win32process

from windows_mcp.desktop import ai_client, operation_queue
from windows_mcp.desktop.window_access import identity, input_warning, process_info, window_pid
from windows_mcp.infrastructure import activity

_events = deque(maxlen=64)
_event_lock = threading.Lock()


def trace(event, **fields):
    if event in ("focus_resume", "input_resume", "switch_resume"):
        activity.count("resumes")
    if event == "timeout":
        activity.count("timeouts")
    if event == "restore":
        activity.count("restores")
    if event == "returned":
        activity.count("auto_returns")
        activity.count("return_delay_ms", fields.get("delay_ms", 0))
    if event == "return_failed":
        activity.count("return_failures")
    with _event_lock:
        _events.append(dict(event=event, monotonic_ms=round(time.monotonic()*1000), **fields))


def diagnostics(owner):
    with _event_lock:
        events = list(_events)
    return dict(resume_idle_seconds=INTERVAL, batch_wait_limit_seconds=LIMIT,
                wait_mode=wait_mode(),
                auto_return_seconds=return_after(), takeover_idle_seconds=owner.idle_timeout_seconds,
                last_input_monotonic_ms=round(owner.shared_input_at*1000),
                last_input_kind=owner.shared_input_kind,
                lease_expirations=getattr(owner, "lease_expirations", 0),
                stall_seconds=getattr(owner, "call_lease_timeout_seconds", None), events=events)


INTERVAL = 3
LIMIT = 15
# Additionally require a settled pointer after a full shared quiet period.
# This exception never applies to the automatic return or an explicit switch.
MOTION_SETTLE = .35
READS = frozenset({"WindowState-Tool", "State-Tool"})
STANDALONE = frozenset({"Click-Tool", "Type-Tool", "Shortcut-Tool", "Scroll-Tool", "Move-Tool"})


def wait_mode():
    """Use an independent budget per safe recovery unless r8 compatibility is requested."""
    value = os.getenv("WINDOWS_MCP_WAIT_MODE", "intervention").strip().lower()
    return "batch" if value == "batch" else "intervention"


def return_after():
    try:
        return max(0, min(120, int(os.getenv("WINDOWS_MCP_RETURN_AFTER", "8"))))
    except ValueError:
        return 8


class StopFocus(RuntimeError):
    pass


def _buttons_up():
    return not any(
        ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000
        for k in (1, 2, 4, 5, 6, 16, 17, 18, 91, 92)
    )


def idle():
    """Last input includes movement, wheel and keys, including some synthetic input."""
    try:
        tick = win32api.GetLastInputInfo()
        elapsed = (win32api.GetTickCount() - tick) & 0xFFFFFFFF
        # Concurrent or future input must not look like 49 days of idleness.
        return (INTERVAL * 1000 <= elapsed < 0x80000000
                and _buttons_up() and win32api.GetLastInputInfo() == tick)
    except (OSError, gui.error, TypeError, ValueError, ctypes.ArgumentError):
        return False


def _only_own_shortcut(owner):
    """Never use for a fallback, return-to-client, or involuntary focus loss."""
    if owner is None:
        return False
    try:
        proof = getattr(owner, "last_input_was_shortcut", None)
        return bool(proof and proof(win32api.GetLastInputInfo(), INTERVAL) is True and _buttons_up())
    except (OSError, gui.error):
        return False


def _moving(owner):
    # A pointer against the edge can still send WM_INPUT without changing
    # GetLastInputInfo. Do not activate while either source is moving.
    times = getattr(owner, "_shared_times", None)
    if not isinstance(times, dict):
        return False
    stamp = max(times.get("move", 0), getattr(owner, "_raw_motion_at", 0))
    return bool(stamp and time.monotonic() - stamp < MOTION_SETTLE)


def _settled_motion(owner, shared_at):
    if not shared_at:
        return False
    try:
        proof = getattr(owner, "settled_motion", None)
        if not proof:
            return False
        tick = win32api.GetLastInputInfo()
        elapsed = (win32api.GetTickCount() - tick) & 0xffffffff
        return bool(
            MOTION_SETTLE * 1000 <= elapsed < INTERVAL * 1000
            and _buttons_up()
            and win32api.GetLastInputInfo() == tick
            and proof(tick, shared_at, INTERVAL, MOTION_SETTLE) is True
        )
    except (OSError, gui.error, TypeError, ValueError, ctypes.ArgumentError):
        return False


def activate(hwnd, deadline=None, *, shortcut_owner=None, motion=None):
    if gui.GetForegroundWindow() == hwnd and not gui.IsIconic(hwnd):
        return True
    try:
        restoring = gui.IsIconic(hwnd)
        if not idle() and not _only_own_shortcut(shortcut_owner) and not (
                motion and not restoring and _settled_motion(*motion)):
            return False
        if motion and _moving(motion[0]):
            return False
        # Respect the foreground lock. Never inject Alt, click or attach input queues.
        if restoring:
            ctypes.windll.user32.ShowWindowAsync(hwnd, 9)
        ctypes.windll.user32.SetForegroundWindow(hwnd)
        # Foreground requests across input queues can complete asynchronously.
        until = time.monotonic() + (0.8 if restoring else 0.25)
        if deadline is not None:
            until = min(until, deadline)
        first_poll = time.monotonic() + .012
        while gui.GetForegroundWindow() != hwnd or gui.IsIconic(hwnd):
            remaining = until - time.monotonic()
            if remaining <= 0 or activity.cancelled():
                return False
            time.sleep(min(.002 if time.monotonic() < first_poll else .01, remaining))
        return True
    except OSError, gui.error:
        return False


def window_key(hwnd):
    try:
        return tuple(identity(hwnd)), gui.GetWindowText(hwnd)
    except OSError, gui.error:
        raise StopFocus("[TARGET_CHANGED] 原窗口已关闭、最小化或不可操作。") from None


def window_stamp(hwnd):
    """Identity only, including disabled owners and minimized windows. Never authorizes input."""
    try:
        pid = window_pid(hwnd)
        birth, level, _ = process_info(pid)
        return hwnd, pid, birth, level
    except (OSError, gui.error):
        raise StopFocus("[TARGET_CHANGED] 无法确认原窗口身份。") from None


def dialog_owner(key):
    try:
        # Office uses invisible owner proxies. Follow only the same process
        # through those proxies, never past another visible dialog.
        hwnd = key[0]
        for _ in range(6):
            hwnd = gui.GetWindow(hwnd, 4)
            if not hwnd or hwnd == key[0]:
                break
            stamp = window_stamp(hwnd)
            if stamp[1:] != key[1:4]:
                break
            if gui.IsWindowVisible(hwnd):
                return stamp if gui.GetAncestor(hwnd, 2) == hwnd else None
    except (StopFocus, OSError, gui.error):
        pass
    return None


def modal_predecessor(dialog, previous):
    """Excel Zoom is owned by a hidden XLMAIN proxy, not the workbook.
    Only the disabled, just-bound workbook in the very same UI thread may
    be considered. await_parent still requires its exact foreground stamp.
    """
    try:
        proxy = gui.GetWindow(dialog, 4)
        hwnd = previous[0]
        if (proxy and proxy != hwnd and gui.GetClassName(dialog) == "NUIDialog"
                and gui.GetClassName(proxy) == gui.GetClassName(hwnd) == "XLMAIN"
                and not gui.IsWindowVisible(proxy) and not gui.IsWindowEnabled(proxy)
                and gui.IsWindowVisible(hwnd) and not gui.IsWindowEnabled(hwnd)
                and win32process.GetWindowThreadProcessId(dialog)
                == win32process.GetWindowThreadProcessId(proxy)
                == win32process.GetWindowThreadProcessId(hwnd)
                and window_stamp(hwnd) == previous[:4]):
            return previous[:4]
    except (StopFocus, OSError, gui.error):
        pass
    return None


def owned_menu(hwnd, target):
    """Only unnamed native menus in the pinned window's owner chain."""
    try:
        parent = target[0][0]
        if (not hwnd or hwnd == parent or gui.GetClassName(hwnd) not in
                {"Net UI Tool Window", "#32768", "MsoCommandBarPopup"}
                or gui.GetWindowText(hwnd) or not gui.IsWindowEnabled(parent)
                or not gui.IsWindowVisible(hwnd) or not gui.IsWindowEnabled(hwnd)
                or window_stamp(hwnd)[1:] != target[0][1:4] or window_key(parent) != target
                or input_warning(hwnd)):
            return False
        if gui.GetAncestor(hwnd, 3) == parent:
            return True
        # Excel may use a hidden XLMAIN proxy. Require proof that this exact
        # workbook is the last active popup's owner, never just a matching PID.
        proxy = gui.GetWindow(hwnd, 4)
        return bool(proxy and not gui.IsWindowVisible(proxy)
                    and gui.GetClassName(proxy) == gui.GetClassName(parent) == "XLMAIN"
                    and win32process.GetWindowThreadProcessId(hwnd)
                    == win32process.GetWindowThreadProcessId(proxy)
                    == win32process.GetWindowThreadProcessId(parent)
                    and ctypes.windll.user32.GetLastActivePopup(parent) == hwnd)
    except (StopFocus, OSError, gui.error):
        return False


def unsafe_continuation(shortcut):
    key = shortcut.strip().lower()
    return len(key) == 1 or key in {"enter", "space", "delete", "backspace", "tab"}


_pending_lock = threading.Lock()
_pending = None
_returned_host = None
_readers = 0


def reading(start):
    """Never switch mid-read. Observation does not restart the write deadline."""
    global _readers
    with _pending_lock:
        _readers += 1 if start else -1


@contextmanager
def observing():
    """Protect just the live read. Never pin foreground across sleeps or HTTP."""
    reading(True)
    try:
        yield
    finally:
        reading(False)


def returned_to_host():
    """An unbound keyboard continuation must not spill into the client."""
    global _returned_host
    with _pending_lock:
        client = _returned_host
        if client is None:
            return False
        if gui.GetForegroundWindow() != client.hwnd or ai_client.Client.read(client.hwnd) != client:
            _returned_host = None
            return False
        return True


def cancel_pending():
    global _pending
    with _pending_lock:
        if _pending is not None:
            _pending.set()
            _pending = None


def _wait_for_client(client, stop, order=None, target=None, delay=0, cancelled=None, serial=None, armed=None,
                     limit=None):
    from windows_mcp.desktop.control import escape_since
    """No task, tool arguments or replay callback are retained."""
    global _pending, _returned_host
    started = time.monotonic() if armed is None else armed
    blocked = set()

    def attempt():
        requested = round((time.monotonic() - started) * 1000)
        ok = activate(client.hwnd)
        elapsed = round((time.monotonic() - started) * 1000)
        trace("returned" if ok else "return_failed", elapsed_ms=elapsed,
              requested_ms=requested, delay_ms=max(0, elapsed - round(delay * 1000)),
              blocked_by=sorted(blocked), reason="confirmed" if ok else "foreground_unconfirmed")
        return ok

    def ready():
        if time.monotonic() < started + delay:
            return False
        if _readers:
            blocked.add("read")
            return False
        return True

    def still_valid():
        if stop.is_set() or (cancelled is not None and cancelled.is_set()) or (limit and limit.expired()):
            return False
        if target is None:
            return True
        hwnd = target[0][0]
        return gui.GetForegroundWindow() == hwnd and window_key(hwnd) == target and not input_warning(hwnd)

    try:
        while not stop.wait(min(.15, max(.005, started + delay - time.monotonic())) if delay else .15):
            if order is not None and operation_queue.shared().superseded(order):
                return
            if escape_since(serial):
                return
            if limit and limit.expired():
                return
            fg = gui.GetForegroundWindow()
            if fg == client.hwnd or not gui.IsWindow(client.hwnd):
                return
            if cancelled is not None and cancelled.is_set():
                return
            if target is not None:
                if fg != target[0][0]:
                    return
                if time.monotonic() > started + delay + 120:
                    return
                with _pending_lock:
                    if not ready():
                        continue
            if not idle():
                blocked.add("input")
                if delay and stop.wait(.045):
                    return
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
                            ok = attempt()
                            if ok:
                                _returned_host = client
                            if not ok and idle():
                                gui.FlashWindow(client.hwnd, True)
                    return
                ok = attempt()
                if ok:
                    _returned_host = client
                if not ok:
                    if not idle():
                        continue
                    gui.FlashWindow(client.hwnd, True)
                return
    except operation_queue.QueueError:
        trace("return_cancelled", reason="queue_changed")
        return
    except Exception:
        # Never try another client if the original one is gone.
        trace("return_failed", reason="target_unavailable",
              elapsed_ms=round((time.monotonic()-started)*1000))
        return
    finally:
        with _pending_lock:
            if _pending is stop:
                _pending = None


def defer_return(client, *, target=None, delay=0):
    global _pending
    from windows_mcp.desktop.control import physical_escape_serial
    serial = physical_escape_serial()
    armed = time.monotonic()
    trace("return_armed", delay_s=delay, due_ms=round((armed + delay)*1000))
    stop = threading.Event()
    with _pending_lock:
        if _pending is not None:
            _pending.set()
        _pending = stop
    threading.Thread(
        target=_wait_for_client,
        args=(client, stop, operation_queue.ticket(), target, delay, activity.cancel_flag.get(), serial, armed,
              activity.request_limit()),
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
        self.wait_mode = wait_mode()
        self.budget = LIMIT
        self._pause_start = None
        self._shared_since = None
        self._quiet_stamp = None
        self._blocked = set()
        self._attempt_at = None
        self.target = None
        self.parent = None
        self.resumes = 0
        self.expired = False
        self.returned = False
        self.last_input = getattr(owner, "shared_input_at", 0)

    def _timing(self):
        """Bounded metadata on completion only. No per-poll events or input content."""
        values = {}
        times = getattr(self.owner, "_shared_times", None)
        if self._shared_since is not None and isinstance(times, dict):
            recent = {name: round(stamp * 1000) for name, stamp in times.copy().items()
                      if name in {"key", "button", "wheel", "move"} and stamp >= self._shared_since}
            if recent:
                values["input_times_ms"] = recent
        if self._blocked:
            values["blocked_by"] = sorted(self._blocked)
        if self._attempt_at is not None:
            values["attempt_ms"] = round(self._attempt_at * 1000)
            values["activation_ms"] = round((time.monotonic() - self._attempt_at) * 1000)
        return values

    def timeout(self, reason, start):
        self.expired = True
        trace("timeout", reason=reason, budget_s=LIMIT, wait_mode=self.wait_mode,
              elapsed_ms=round((time.monotonic()-start)*1000),
              cumulative_ms=round((LIMIT-self.budget+time.monotonic()-start)*1000),
              last_input_ms=round(getattr(self.owner, "shared_input_at", 0)*1000)
              if reason == "input" else None, **self._timing())

    def checkpoint(self):
        self.guard.check()
        self.owner.checkpoint_current()
        if activity.cancelled():
            raise StopFocus("[CANCELLED] 客户端已取消。")

    def pin(self, hwnd):
        self.target = window_key(hwnd)
        self.parent = dialog_owner(self.target[0])

    def _verified_resume(self, hwnd):
        """Only a confirmed destination ends a pause; polling never renews it."""
        if self._pause_start is None:
            return
        self.checkpoint()
        if self.expired or not self.budget:
            raise StopFocus("[FOCUS_TIMEOUT] 已用完等待预算，未继续。")
        if (gui.GetForegroundWindow() != hwnd or input_warning(hwnd)
                or self._input_active()):
            raise StopFocus("[FOCUS_CHANGED] 恢复时焦点、权限或用户输入变化，未继续。")
        self._pause_start = None
        self._quiet_stamp = None
        self._shared_since = None
        self._blocked.clear()
        self._attempt_at = None
        if self.wait_mode == "intervention":
            self.budget = LIMIT

    def _input_active(self):
        stamp = getattr(self.owner, "shared_input_at", 0)
        return bool(isinstance(stamp, (float, int)) and stamp and (
            time.monotonic() - stamp < INTERVAL or self.owner._pressed or self.owner._mouse_down
        ))

    def _charge(self, start):
        self.budget = max(0, self.budget - (time.monotonic() - start))

    def switch_to(self, hwnd, title, op):
        """Explicit switch or initial restore. Only activation can be retried."""
        self.checkpoint()
        stamp = window_stamp(hwnd)
        start = time.monotonic()
        deadline = start + self.budget
        attempts = 0
        resumed = False
        restored = bool(gui.IsIconic(hwnd))
        try:
            while time.monotonic() < deadline:
                self.checkpoint()
                if (window_stamp(hwnd) != stamp or gui.GetWindowText(hwnd) != title
                        or not gui.IsWindowVisible(hwnd) or not gui.IsWindowEnabled(hwnd)
                        or input_warning(hwnd)):
                    raise StopFocus("[TARGET_CHANGED] 切换目标、标题或权限发生变化。")
                ready = gui.GetForegroundWindow() == hwnd and not gui.IsIconic(hwnd)
                # GetLastInputInfo also advances for our own shortcuts. The
                # exception is limited to explicit, verified switches.
                active = ready
                requested = False
                if not ready and not self._input_active():
                    if idle():
                        requested = True
                        active = activate(hwnd, deadline)
                    elif _only_own_shortcut(self.owner):
                        requested = True
                        active = activate(hwnd, deadline, shortcut_owner=self.owner)
                if active:
                    self.checkpoint()
                    key, current = window_key(hwnd)
                    if (key[:4] != stamp or current != title or gui.GetForegroundWindow() != hwnd
                            or input_warning(hwnd) or self._input_active()):
                        raise StopFocus("[TARGET_CHANGED] 切换后窗口身份不匹配。")
                    if time.monotonic() >= deadline:
                        break
                    if restored:
                        trace("restore", elapsed_ms=round((time.monotonic()-start)*1000))
                    if attempts:
                        trace("switch_resume", elapsed_ms=round((time.monotonic()-start)*1000))
                        self.resumes += 1
                        activity.nested(op)
                    self._verified_resume(hwnd)
                    resumed = True
                    return
                attempts += 1
                if self._pause_start is None:
                    self._pause_start = start
                # A busy desktop is polled without activation. An actual
                # denied request still backs off for the full interval.
                due = min(deadline, time.monotonic() + (INTERVAL if requested else .05))
                if attempts == 1 or requested or attempts % 20 == 0:
                    activity.waiting(deadline - time.monotonic())
                while (remaining := due - time.monotonic()) > 0:
                    self.checkpoint()
                    time.sleep(min(.05, remaining))
            # A failed explicit switch must not minimize the image of the previous app.
            self.target = None
            self.parent = None
            self.timeout("switch", start)
            raise StopFocus("[FOCUS_TIMEOUT] 切换未获确认，已用完等待预算。")
        finally:
            if (attempts or restored) and (not resumed or self.wait_mode == "batch"):
                self._charge(start)

    def wait_shared(self, op):
        """Charge the pause and any subsequent focus recovery to one budget."""
        stamp = getattr(self.owner, "shared_input_at", 0)
        if not self._input_active():
            return
        start = time.monotonic()
        if self._pause_start is None:
            self._pause_start = start
        if self._shared_since is None:
            self._shared_since = stamp
        deadline = start + self.budget
        kind = getattr(self.owner, "shared_input_kind", "")
        trace("input_pause", input_ms=round(stamp*1000), kind=kind if isinstance(kind, str) else "",
              remaining_ms=round(self.budget*1000))
        refresh = start
        try:
            while (now := time.monotonic()) < deadline:
                self.checkpoint()
                if now >= refresh:
                    activity.waiting(deadline - now)
                    refresh = now + 1
                last_shared = self.owner.shared_input_at
                if (now - last_shared >= INTERVAL
                        and not self.owner._pressed and not self.owner._mouse_down):
                    # A quiet user who switched away is only half a recovery.
                    # Report one resume after the correct window is confirmed.
                    displaced = self.target and gui.GetForegroundWindow() != self.target[0][0]
                    self._quiet_stamp = last_shared if displaced else None
                    trace("input_quiet" if displaced else "input_resume",
                          elapsed_ms=round((now-start)*1000),
                          quiet_ms=round((now-last_shared)*1000),
                          **({} if displaced else self._timing()))
                    if not displaced:
                        self.resumes += 1
                        activity.nested(op)
                    return
                remaining = INTERVAL - (now - self.owner.shared_input_at)
                time.sleep(min(.05, deadline - now, remaining if remaining > 0 else .05))
            self.timeout("input", start)
            raise StopFocus("[FOCUS_TIMEOUT] 用户持续操作，累计等待已达 15 秒。")
        finally:
            self._charge(start)

    def before(self, hwnd, op):
        self.checkpoint()
        if self.target is None:
            if gui.IsIconic(hwnd):
                self.wait_shared(op)
                self.switch_to(hwnd, gui.GetWindowText(hwnd), op)
            self.pin(hwnd)
        original, title = self.target
        if original[0] != hwnd:
            raise StopFocus("[TARGET_CHANGED] 目标窗口已更换。")
        self.wait_shared(op)
        if gui.GetForegroundWindow() == hwnd:
            current, current_title = window_key(hwnd)
            if original[:4] != current[:4]:
                raise StopFocus("[TARGET_CHANGED] 原进程已更换。")
            if self._pause_start is not None and (current, current_title) != self.target:
                raise StopFocus("[TARGET_CHANGED] 暂停期间目标窗口已变化，请重新核对。")
            self._verified_resume(hwnd)
            # Title and layout can legitimately change during uninterrupted work.
            self.target = current, current_title
            return
        # A modal dialog or menu may own focus. Never dismiss it by reactivating
        # its parent and then sending the pending keystroke into the document.
        def check_popup():
            fg = gui.GetForegroundWindow()
            if not fg or fg == hwnd:
                return
            if gui.IsWindow(hwnd) and (not gui.IsWindowEnabled(hwnd) or
                    gui.GetAncestor(fg, 3) == gui.GetAncestor(hwnd, 3)):
                raise StopFocus("[POPUP_FOCUS] 弹窗占用焦点，未派发。请按完整标题或句柄 await_window。")

        check_popup()
        trace("focus_pause")
        start = time.monotonic()
        shared_pause = self._pause_start is not None
        if self._pause_start is None:
            self._pause_start = start
        deadline = start + self.budget
        resumed = False

        def focus_ready():
            if self._input_active():
                self._blocked.add("input")
                return False
            if _moving(self.owner):
                self._blocked.add("motion")
                return False
            if idle():
                return True
            if self._quiet_stamp and not gui.IsIconic(hwnd) and _settled_motion(self.owner, self._quiet_stamp):
                return True
            self._blocked.add("system_idle")
            return False

        def confirm():
            total = time.monotonic() - self._pause_start
            details = self._timing()
            self._verified_resume(hwnd)
            trace("focus_resume", elapsed_ms=round((time.monotonic()-start)*1000),
                  total_ms=round(total*1000), **details)
            self.resumes += 1
            activity.nested(op)

        try:
            # Alt+Tab already spent its quiet interval in wait_shared().
            # A focus loss without user input still waits three seconds.
            next_check = start if shared_pause else start + INTERVAL
            refresh = start
            while self.budget > 0:
                now = time.monotonic()
                if now >= deadline:
                    break
                if now >= refresh:
                    activity.waiting(deadline - now)
                    refresh = now + INTERVAL
                due = min(deadline, next_check)
                while (remaining := due - time.monotonic()) > 0:
                    self.checkpoint()
                    check_popup()
                    if (gui.GetForegroundWindow() == hwnd and window_key(hwnd) == self.target
                            and focus_ready()):
                        if input_warning(hwnd):
                            raise StopFocus("[TARGET_CHANGED] 窗口权限已变化。")
                        confirm()
                        resumed = True
                        return
                    time.sleep(min(0.05, remaining))
                self.checkpoint()
                if next_check > deadline or time.monotonic() > deadline + 0.1:
                    break
                next_check += INTERVAL
                if not focus_ready() or time.monotonic() >= deadline:
                    # GetLastInputInfo uses a coarser Win32 clock. A one-tick
                    # disagreement must not charge another full quiet period.
                    if shared_pause or self._input_active():
                        shared_pause = True
                        next_check = time.monotonic() + .04
                    continue
                check_popup()
                if gui.IsIconic(hwnd):
                    unchanged = (window_stamp(hwnd) == original[:4] and gui.GetWindowText(hwnd) == title
                                 and gui.IsWindowEnabled(hwnd) and gui.IsWindowVisible(hwnd))
                else:
                    unchanged = window_key(hwnd) == (original, title)
                if not unchanged or input_warning(hwnd):
                    raise StopFocus(
                        "[TARGET_CHANGED] 原窗口内容标识、位置或权限已变化，请重新观察。"
                    )
                self.checkpoint()
                check_popup()
                if not focus_ready():
                    next_check = time.monotonic() + .04
                    continue
                self._attempt_at = time.monotonic()
                if self._attempt_at >= deadline:
                    break
                if self._quiet_stamp and isinstance(getattr(self.owner, "_shared_times", None), dict):
                    switched = activate(hwnd, deadline, motion=(self.owner, self._quiet_stamp))
                else:
                    switched = activate(hwnd, deadline)
                if not switched:
                    self._blocked.add("activation")
                    self._attempt_at = None
                    continue
                self.checkpoint()
                if time.monotonic() >= deadline:
                    break
                if not focus_ready() or gui.GetForegroundWindow() != hwnd:
                    self._attempt_at = None
                    continue
                if window_key(hwnd) != self.target:
                    raise StopFocus("[TARGET_CHANGED] 恢复后窗口已变化。")
                confirm()
                resumed = True
                return
            self.timeout("focus", start)
            raise StopFocus("[FOCUS_TIMEOUT] 累计等待已达 15 秒，未执行下一步。")
        finally:
            if not resumed or self.wait_mode == "batch":
                self._charge(start)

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
