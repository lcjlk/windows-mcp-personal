"""Local-only desktop activity. No tool arguments or return values cross the pipe."""
import atexit
from collections import Counter
import contextvars
import itertools
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

_LABELS = {
    "WindowState": "读取窗口控件", "State": "查看桌面布局", "Screenshot": "截取屏幕",
    "DisplayInventory": "检查显示器", "Batch": "执行批量操作", "Click": "点击控件",
    "Move": "移动鼠标", "Scroll": "滚动页面", "Type": "输入文字", "Shortcut": "使用快捷键",
    "Wait": "等待", "WaitFor": "等待界面变化", "App": "切换应用",
    "click_idx": "点击指定控件", "click_text": "定位并点击文字", "invoke_text": "调用控件",
    "expand_text": "展开或收起控件", "set_value": "填写表单", "read": "读取内容",
    "expect": "核对结果", "if_text": "检查条件", "while_not_text": "查找目标文字",
    "wait_text": "等待文字出现", "switch": "切换窗口", "ensure_window": "定位目标窗口",
    "await_focus": "核对输入焦点", "await_window": "确认新窗口", "await_parent": "确认返回原窗口",
    "rename_sheet": "更改并核对工作表名称",
    "await_excel": "确认独立 Excel 实例",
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
_stats_lock = threading.Lock()
_counts = Counter()
_baseline = None
_task_id = 0
_task_since = 0.0


def start_task():
    global _baseline, _task_id, _task_since
    with _stats_lock:
        _baseline = _counts.copy()
        _task_id += 1
        _task_since = time.monotonic()


def task_metrics():
    with _stats_lock:
        if _baseline is None:
            return None
        return {"id": _task_id, "elapsed_ms": round((time.monotonic() - _task_since)*1000), "metrics": {k: v - _baseline[k] for k, v in _counts.items()}}


def count(event, amount=1):
    with _stats_lock:
        _counts[event] += amount


def record_result(tool, result, completed, elapsed_ms):
    """Local counters only. Never retain arguments, text, window names or images."""
    from fastmcp.utilities.types import Image
    parts = result if isinstance(result, list) else [result]
    value = parts[0] if parts and isinstance(parts[0], str) else ""
    head = value.partition("\n")[0]
    failed = not completed or head.startswith(("Error", "[REVIEW_FAILED]", "[VISION_ERROR]", "[TARGET_CHANGED]",
                                              "[FOCUS_CHANGED]", "[FOCUS_TIMEOUT]", "[ESC_ABORT]"))
    batch = tool == "Batch-Tool"
    if batch:
        failed |= (any(s in head for s in ("Batch 中止", "Batch 暂停", "Batch 部分失败"))
                   or "\n后置截图失败:" in value or "\n[State 抓取失败:" in value)
    with _stats_lock:
        if failed:
            category = next((code for code in ("ESC_ABORT", "FOCUS_TIMEOUT", "PASTE_UNCONFIRMED",
                "CONTEXT_LOST", "POPUP_FOCUS", "VIEW_MISMATCH", "FOCUS_CHANGED", "TARGET_CHANGED",
                "VIRTUAL_POINTER", "WINDOW_AMBIGUOUS", "WINDOW_TIMEOUT", "VISION_ERROR",
                "EXCEL_NAME_CONFLICT", "WINDOW_CAPTURE_FAILED", "WINDOW_BUSY")
                if "[" + code + "]" in value), "OTHER")
            _counts["issue_" + category] += 1
        _counts.update(calls=1, batches=int(batch), images=sum(isinstance(p, Image) for p in parts),
                       issues=int(failed), tool_ms=elapsed_ms)


def metrics():
    with _stats_lock:
        return {key: _counts[key] for key in (
            "calls", "batches", "images", "issues", "tool_ms", "resumes", "timeouts",
            "restores", "parent_returns", "virtual_clicks", "virtual_double_clicks",
            "paste_verified", "paste_unverified", "paste_rejected", "clipboard_restore_skipped",
            "menu_steps", "context_stops", "auto_returns", "return_delay_ms", "view_polls",
            "frame_retries", "vision_calls", "vision_fallbacks", "vision_errors", "return_failures",
            "formula_exact", "formula_presence", "paste_focus_rechecks",
            "ribbon_stops", "ribbon_resets", "excel_conflicts", "excel_instances", "sheet_renames", "excel_redraws",
            "chart_grid_navigation", "chart_grid_returns",
            "paste_readback_rechecks", "paste_readback_recoveries",
            "paste_after_dispatch_unconfirmed", "clipboard_busy_rechecks",
            *(k for k in _counts if k.startswith("issue_")))}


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
    if event[0] != "pointer" and os.getenv("WINDOWS_MCP_COOPERATIVE") == "1":
        from windows_mcp.desktop import control_overlay
        if control_overlay.post_progress(event):
            return
    with _lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_worker, daemon=True, name="mcp-progress")
            try:
                _thread.start()
            except RuntimeError:
                return
    _events.put(event)


atexit.register(_events.put, None)


def pointer(x, y, *, clicked=False):
    if os.getenv("WINDOWS_MCP_PROGRESS") == "1":
        _emit(("pointer", x, y, clicked))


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
