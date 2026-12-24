"""FIFO desktop turns shared by Personal servers in one Windows login session.

A named mutex protects only metadata. Every live ticket owns a kernel event,
held exclusively by the worker executing the call. Windows drops that handle
on crash. Nothing here stores a window title, request arguments or results.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
import mmap
import os
import struct
import time

import win32api
import win32con
import win32event as event
import win32gui

from windows_mcp.infrastructure import activity

WRITES = frozenset(
    {
        "Batch-Tool",
        "Click-Tool",
        "Type-Tool",
        "Move-Tool",
        "Scroll-Tool",
        "Shortcut-Tool",
        "App-Tool",
        "Clipboard-Tool",
        "Multi-Edit-Tool",
        "Multi-Select-Tool",
    }
)
CLIENTS = (
    "MCP",
    "codex",
    "deepseek",
    "vscode",
    "antigravity",
    "claude",
    "chatgpt",
    "cursor",
    "gemini",
)
_LIMIT = 64
_ROW = struct.Struct("<QII")  # order, pid, client index
_HEADER = struct.Struct("<QQQ")  # last issued, last aborted, current owner
_current = ContextVar("desktop_ticket", default=None)
enabled = False


class QueueError(RuntimeError):
    pass


def _client():
    from windows_mcp.desktop.ai_client import family

    tag = family(os.getenv("WINDOWS_MCP_CLIENT", "")) or family(activity.client_name.get())
    tag = tag or _parent_client()
    return CLIENTS.index(tag) if tag in CLIENTS else 0


@cache
def _parent_client():
    """The process parent is fixed. Do not rescan it on every FIFO reservation."""
    import psutil
    from windows_mcp.desktop.ai_client import _DESKTOP
    try:
        for parent in psutil.Process().parents():
            if tag := _DESKTOP.get(parent.name().lower()):
                return tag
    except psutil.Error:
        pass
    return ""


class Queue:
    def __init__(self, name):
        self.name = name
        self.gate = event.CreateMutex(None, False, name + ".gate")
        self.data = mmap.mmap(-1, _HEADER.size + _LIMIT * _ROW.size, tagname=name + ".data")

    @contextmanager
    def locked(self, timeout_ms=1500):
        state = event.WaitForSingleObject(self.gate, timeout_ms)
        if state not in (event.WAIT_OBJECT_0, event.WAIT_ABANDONED):
            raise QueueError("[QUEUE_BUSY] Desktop queue unavailable. No input sent.")
        try:
            yield
        finally:
            event.ReleaseMutex(self.gate)

    def _name(self, order):
        return f"{self.name}.ticket.{order}"

    def _live(self):
        # Always called inside locked(). Probe handles must close before unlocking.
        live = []
        for slot in range(_LIMIT):
            offset = _HEADER.size + _ROW.size * slot
            order, pid, client = _ROW.unpack_from(self.data, offset)
            if not order:
                continue
            try:
                probe = event.OpenEvent(win32con.SYNCHRONIZE, False, self._name(order))
            except win32api.error as exc:
                if exc.winerror != 2:  # only ERROR_FILE_NOT_FOUND proves death
                    raise
                _ROW.pack_into(self.data, offset, 0, 0, 0)
            else:
                probe.Close()
                live.append((order, slot, pid, client))
        return sorted(live)

    def status(self, pid=None, *, timeout_ms=1500):
        if pid is None:
            pid = os.getpid()
        with self.locked(timeout_ms):
            live = self._live()
            _, _, owner = _HEADER.unpack_from(self.data)
        active = bool(live) and live[0][0] == owner
        return {
            "policy": "fifo",
            "active": CLIENTS[live[0][3]] if active else None,
            "waiting": len(live) - int(active),
            "this_server": next((i for i, row in enumerate(live, 1) if row[2] == pid), 0),
        }

    def superseded(self, order):
        with self.locked():
            return _HEADER.unpack_from(self.data)[0] != order

    def abort_waiters(self):
        with self.locked():
            last, _, owner = _HEADER.unpack_from(self.data)
            _HEADER.pack_into(self.data, 0, last, last, owner)

    def _register(self, expected):
        client = _client()
        with self.locked():
            live = self._live()
            last, aborted, owner = _HEADER.unpack_from(self.data)
            if expected is not None and (last != expected or live or expected <= aborted):
                raise QueueError("Superseded delayed return")
            if len(live) >= _LIMIT:
                raise QueueError("[QUEUE_FULL] No input sent.")
            used = {row[1] for row in live}
            slot = next(i for i in range(_LIMIT) if i not in used)
            order = last + 1
            handle = event.CreateEvent(None, True, False, self._name(order))
            _HEADER.pack_into(self.data, 0, order, aborted, owner)
            _ROW.pack_into(self.data, _HEADER.size + slot * _ROW.size, order, os.getpid(), client)
            return order, handle, bool(live)

    @contextmanager
    def turn(self, *, timeout=45, expected=None, target=None):
        deadline = time.monotonic() + timeout
        from windows_mcp.desktop.control import physical_escape_serial, escape_since, get_controller
        serial = physical_escape_serial()
        order, handle, queued = self._register(expected)
        try:
            original = target() if queued and target else None
            while True:
                if activity.cancelled():
                    raise QueueError("[CANCELLED] No input sent.")
                if (escape_since(serial) if serial is not None else win32api.GetAsyncKeyState(27) & 0x8000):
                    self.abort_waiters()
                elif queued:
                    get_controller().checkpoint_current()
                with self.locked():
                    last, aborted, _ = _HEADER.unpack_from(self.data)
                    if order <= aborted:
                        raise QueueError("[ESC_ABORT] Desktop queue stopped.")
                    if time.monotonic() >= deadline:
                        raise QueueError("[QUEUE_TIMEOUT] No input sent.")
                    if self._live()[0][0] == order:
                        _HEADER.pack_into(self.data, 0, last, aborted, order)
                        break
                time.sleep(0.05)
            if activity.cancelled():
                raise QueueError("[CANCELLED] No input sent.")
            if queued and target and (not original or original != target()):
                raise QueueError("[TARGET_CHANGED] 排队期间目标已变化，请重新读取窗口。")
            if activity.cancelled():
                raise QueueError("[CANCELLED] No input sent.")
            activity.check_task_deadline()
            token = _current.set(order)
            try:
                yield
            finally:
                _current.reset(token)
        finally:
            # Even when asyncio cancels its future, only the worker releases its turn.
            handle.Close()


@cache
def shared():
    return Queue(r"Local\WindowsMCP.Personal.Desktop.v1")


def ticket():
    return _current.get()


def superseded():
    order = ticket()
    return order is not None and shared().superseded(order)


def aborted():
    order = ticket()
    if order is None:
        return False
    queue = shared()
    with queue.locked():
        return order <= _HEADER.unpack_from(queue.data)[1]


def _target(tool, kwargs):
    from windows_mcp.desktop.focus_recovery import window_key

    try:
        hwnd = win32gui.GetForegroundWindow()
        if tool == "Batch-Tool":
            from windows_mcp.tools.batch import _parse_expect_windows, find_matching_windows

            patterns = _parse_expect_windows(kwargs.get("expect_window") or kwargs.get("window"))
            if patterns:
                found = find_matching_windows("|".join(patterns))
                if len(found) != 1:
                    return None
                hwnd = found[0]["hwnd"]
        return window_key(hwnd) if hwnd else None
    except RuntimeError:
        return None


def run(tool, func, *args, **kwargs):
    from windows_mcp.desktop import focus_recovery as focus, virtual_pointer

    try:
        timeout = max(1, min(90, int(os.getenv("WINDOWS_MCP_QUEUE_TIMEOUT", "45"))))
    except ValueError:
        timeout = 45
    with shared().turn(timeout=timeout, target=lambda: _target(tool, kwargs)):
        focus.cancel_pending()
        if ((tool == "Shortcut-Tool" or (tool == "Batch-Tool" and not kwargs.get("window")
                                        and not kwargs.get("expect_window")))
                and virtual_pointer.enabled() and focus.returned_to_host()):
            activity.count("context_stops")
            return "[FOCUS_CHANGED] 已自动返回客户端，请用 Batch(window=原目标句柄) 重新绑定。"
        client = target = None
        if (tool in focus.STANDALONE and virtual_pointer.enabled() and focus.return_after()
                and os.getenv("WINDOWS_MCP_CLIENT", "auto").lower() != "off"):
            target = _target(tool, kwargs)
            if target:
                client = focus.ai_client.locate(activity.client_name.get())
        token = activity.begin(tool)
        result = None
        completed = False
        try:
            if tool in focus.STANDALONE and os.getenv("WINDOWS_MCP_COOPERATIVE") == "1":
                from windows_mcp.desktop.control import get_controller
                from windows_mcp.desktop.text_finder import escape_guard
                owner = get_controller()
                if (owner.enabled and owner.shared_input_at and
                        (time.monotonic() - owner.shared_input_at < focus.INTERVAL
                         or owner._pressed or owner._mouse_down)):
                    initial = target or _target(tool, kwargs)
                    pause = focus.Session(owner, escape_guard, False)
                    try:
                        pause.wait_shared(tool)
                    except focus.StopFocus as exc:
                        return str(exc)
                    if not initial or initial != _target(tool, kwargs):
                        return "[FOCUS_CHANGED] 等待期间窗口变化，未执行输入。"
                    if (tool == "Shortcut-Tool" and pause.resumes
                            and focus.unsafe_continuation(str(kwargs.get("shortcut", args[0] if args else "")))):
                        activity.count("context_stops")
                        return "[FOCUS_CHANGED] 暂停后快捷键上下文不确定，请重新读取窗口。"
                if target and target != _target(tool, kwargs):
                    return "[FOCUS_CHANGED] 目标已变化，请用 Batch 重新绑定。"
            result = func(*args, **kwargs)
            if isinstance(result, str) and result.startswith("[ESC_ABORT]"):
                shared().abort_waiters()
            elif client:
                focus.arm_fallback(client, target, focus.return_after())
            completed = True
            return result
        finally:
            activity.finish(token, result, failed=not completed)
