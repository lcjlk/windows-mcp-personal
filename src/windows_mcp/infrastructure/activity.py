"""Local-only desktop activity. No tool arguments or return values cross the pipe."""
import atexit
import contextvars
import itertools
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading

_LABELS = {
    "WindowState": "读取窗口控件", "State": "查看桌面布局", "Screenshot": "截取屏幕",
    "DisplayInventory": "检查显示器", "Batch": "执行批量操作", "Click": "点击控件",
    "Move": "移动鼠标", "Scroll": "滚动页面", "Type": "输入文字", "Shortcut": "使用快捷键",
    "Wait": "等待", "WaitFor": "等待界面变化", "App": "切换应用",
    "click_idx": "点击指定控件", "click_text": "定位并点击文字", "invoke_text": "调用控件",
    "expand_text": "展开或收起控件", "set_value": "填写表单", "read": "读取内容",
    "expect": "核对结果", "if_text": "检查条件", "while_not_text": "查找目标文字",
    "wait_text": "等待文字出现", "switch": "切换窗口", "ensure_window": "定位目标窗口",
    "finalize": "整理操作结果", "paste": "粘贴内容", "drag": "拖动鼠标", "yield": "暂停等待确认",
}
client_name = contextvars.ContextVar("mcp_host", default="")
cancel_flag = contextvars.ContextVar("mcp_cancel", default=None)


def cancelled():
    event = cancel_flag.get()
    return event is not None and event.is_set()


def waiting(seconds):
    state = _current.get()
    if state and state[-1] == "running":
        state[1] = f"等待空闲 · 剩余 {int(seconds + 0.999)} 秒"
        _emit(tuple(state))


_IDS = itertools.count(1)
_current = contextvars.ContextVar("desktop_progress", default=None)
_events = queue.SimpleQueue()
_lock = threading.Lock()
_thread = None


def compact():
    return os.getenv("WINDOWS_MCP_COMPACT", "0") == "1"


def _worker():
    proc = None
    try:
        while (event := _events.get()) is not None:
            if proc is None or proc.poll() is not None:
                proc = subprocess.Popen(
                    [sys.executable, "-I", str(Path(__file__).with_name("progress_window.py")),
                     str(os.getpid())],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            try:
                proc.stdin.write((json.dumps(event) + "\n").encode("ascii"))
                proc.stdin.flush()
            except OSError:
                proc.stdin.close()
                proc = None
    except OSError:
        pass
    finally:
        if proc and proc.stdin:
            proc.stdin.close()


def _emit(event):
    global _thread
    with _lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_worker, daemon=True, name="mcp-progress")
            try:
                _thread.start()
            except RuntimeError:
                return
    _events.put(event)


atexit.register(_events.put, None)


def pointer(x, y):
    if os.getenv("WINDOWS_MCP_PROGRESS") == "1":
        _emit(("pointer", x, y))


def begin(tool):
    if sys.platform != "win32" or os.getenv("WINDOWS_MCP_PROGRESS") != "1":
        return None
    label = _LABELS.get(tool.removesuffix("-Tool"), "操作电脑")
    state = [next(_IDS), label, 0, 0, "running"]
    _emit(tuple(state))
    return _current.set(state)


def step(op, completed, total):
    state = _current.get()
    if state and state[-1] == "running":
        state[1:4] = [_LABELS.get(op, _LABELS.get(str(op).capitalize(), "执行操作")), completed, total]
        _emit(tuple(state))


def nested(op):
    state = _current.get()
    if state:
        step(op, state[2], state[3])


def finish(token, result=None, *, failed=False):
    if token is None:
        return
    state = _current.get()
    _current.reset(token)
    value = result[0] if isinstance(result, list) and result else result
    head = value.split("\n", 1)[0] if isinstance(value, str) else ""
    if failed or head.startswith(("Error", "[REVIEW_FAILED]", "[TARGET_CHANGED]")):
        status = "error"
    elif head.startswith("[ESC_ABORT]") or "Batch 中止" in head:
        status = "stopped"
    elif "Batch 暂停" in head:
        status = "paused"
    elif "Batch 部分失败" in head or (isinstance(value, str) and "\n后置截图失败:" in value):
        status = "partial"
    else:
        status = "done"
    if state[3] and status in ("done", "partial"):
        state[1] = "批量操作"
    state[-1] = status
    _emit(tuple(state))
