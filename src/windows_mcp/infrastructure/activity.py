"""Local-only desktop activity. No tool arguments or return values cross the pipe."""
import asyncio
import atexit
from collections import Counter
import contextvars
from dataclasses import dataclass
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
_task_limit = None
_request = contextvars.ContextVar("mcp_metrics", default=None)


@dataclass(frozen=True)
class _TaskLimit:
    seconds: int
    deadline: float

    def expired(self):
        # A new task must not grant time to a worker from the old task.
        return self is not _task_limit or time.monotonic() >= self.deadline


@dataclass
class _Request:
    """Numbers only. Context copies share this marker with the tool worker."""

    request_bytes: int
    task_id: int | None = None
    desktop_op: bool = False
    limit: _TaskLimit | None = None


def _json_bytes(value):
    try:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        # In-process fixtures may contain objects that did not arrive as MCP JSON.
        return 0


def _received(name, req):
    if req is not None:
        if req.task_id is not None:
            return
        req.task_id = _task_id
        if name != "ControlStatus":
            req.limit = _task_limit
        _counts["request_utf8_bytes"] += req.request_bytes
    _counts["calls"] += 1
    if name == "Batch":
        _counts["batches"] += 1
    elif name == "ControlStatus":
        _counts["status_calls"] += 1


def enter_call(name, arguments):
    """Count requests before ownership checks, even when the tool never starts."""
    req = _Request(_json_bytes(arguments if arguments is not None else {}))
    if name != "ControlStatus":
        with _stats_lock:
            _received(name, req)
    return _request.set(req)


def leave_call(token, name, result=None, error=None):
    req = _request.get()
    try:
        # Count invalid ControlStatus arguments too, without resetting the task.
        if req.task_id is None:
            with _stats_lock:
                _received(name, req)
        if error is not None:
            code = "CANCELLED" if isinstance(error, asyncio.CancelledError) else getattr(error, "control_code", None)
            _record_response(name, str(error), False, code)
        else:
            _record_response(name, getattr(result, "content", result), not getattr(result, "is_error", False))
    finally:
        _request.reset(token)


def _start_task(timeout_seconds=None):
    global _baseline, _task_id, _task_since, _task_limit
    now = time.monotonic()
    limit = _TaskLimit(timeout_seconds, now + timeout_seconds) if timeout_seconds is not None else None
    _baseline = _counts.copy()
    _task_id += 1
    _task_since = now
    _task_limit = limit


def start_task():
    with _stats_lock:
        _start_task()


def status_requested(start, timeout_seconds=None):
    # Start only after FastMCP validates arguments. Include the current request
    # in the snapshot. Its response size becomes known on the next call.
    with _stats_lock:
        if start:
            _start_task(timeout_seconds)
        _received("ControlStatus", _request.get())


def request_limit():
    req = _request.get()
    return req.limit if req else None


def task_expired():
    """For the idle ownership watchdog only. Workers check their pinned limit."""
    limit = _task_limit
    return limit is not None and limit.expired()


def check_task_deadline():
    limit = request_limit()
    if limit is not None and limit.expired():
        from windows_mcp.desktop.control import ControlBlocked
        from windows_mcp.desktop.control_context import get_step_count
        raise ControlBlocked("TASK_TIMEOUT", {
            "state": "expired", "executed_steps": get_step_count(),
            "reason": "[TASK_TIMEOUT] 任务时限已到或旧任务已结束。停止操作，勿重放或自动重置，ControlStatus(release=true) 后汇报。",
        })


def task_metrics(*, brief=False):
    with _stats_lock:
        return _task_locked(brief)


def _task_locked(brief):
    if _baseline is None:
        return None
    delta = {k: v - _baseline[k] for k, v in _counts.items()}
    now = time.monotonic()
    result = {"id": _task_id, "elapsed_ms": round((now - _task_since)*1000),
              "metrics": _summary(delta, brief)}
    if _task_limit is not None:
        result.update(timeout_seconds=_task_limit.seconds, expired=now >= _task_limit.deadline,
                      remaining_ms=max(0, round((_task_limit.deadline - now)*1000)))
    return result


def _accumulate(delta):
    _counts.update(delta)
    # A long call can complete after a new start_task. It belongs to the
    # lifetime totals, but must not add an orphan response to the new task.
    req = _request.get()
    if _baseline is not None and req and req.task_id is not None and req.task_id != _task_id:
        _baseline.update(delta)


def count(event, amount=1):
    with _stats_lock:
        _accumulate({event: amount})


_GUARDS = (
    "TASK_TIMEOUT",
    "QUERY_LIMIT", "EXCEL_RECOVERY_GUARD", "CELL_SELECTION_UNCONFIRMED",
    "USER_CONTROL", "TAKEOVER_PENDING", "CONTROL_DENIED", "PHYSICAL_INPUT_HELD",
    "CONTROL_PREEMPTED", "ESC_ABORT", "CANCELLED", "FOCUS_TIMEOUT", "EXCEL_PASTE_PROMPT", "PASTE_UNCONFIRMED",
    "CONTEXT_LOST", "POPUP_FOCUS", "VIEW_MISMATCH", "FOCUS_CHANGED", "TARGET_CHANGED",
    "VIRTUAL_POINTER", "WINDOW_AMBIGUOUS", "WINDOW_TIMEOUT", "EXCEL_NAME_CONFLICT",
    "WINDOW_BUSY", "WINDOW_ONLY", "WINDOW_REQUIRED", "QUEUE_BUSY", "QUEUE_FULL",
    "QUEUE_TIMEOUT", "REVIEW_CANCELLED", "REVIEW_EXPIRED", "ACCESS_UNKNOWN", "UIPI",
)
_CODES = ("EXCEL_PASTE_REJECTED",) + _GUARDS + (
    "CONTROL_UNAVAILABLE", "INPUT_FAILED", "WINDOW_CAPTURE_FAILED", "VISION_ERROR",
    "REVIEW_FAILED", "INVALID_ARGUMENT",
)
_FAILURE_PREFIXES = ("Error", *(f"[{code}]" for code in _CODES))


def _issue(name, value, completed, code):
    head = value.partition("\n")[0]
    source = head
    failed = not completed or head.startswith(_FAILURE_PREFIXES)
    if name in {"Screenshot", "Snapshot"} and head.startswith('["Error capturing screenshot:'):
        # The image tools serialize some errors as a one-element JSON array.
        failed = True
    if name == "Batch":
        failed |= (any(s in head for s in ("Batch 中止", "Batch 暂停", "Batch 部分失败"))
                   or "\n后置截图失败:" in value or "\n[State 抓取失败:" in value)
        # A later read can contain literal error codes or an unrelated shot
        # failure. Prefer the original stop; inspect only failure lines.
        if failed and not any(f"[{key}]" in head for key in _CODES):
            for line in value.splitlines()[1:]:
                number, sep, detail = line.partition(". ")
                if (line.startswith(("后置截图失败:", "[State 抓取失败:")) or
                        (sep and number.isdecimal() and detail.startswith(("FAILED(", "YIELD:")))):
                    source = line
                    break
    if not failed:
        return None
    # Use only fixed labels. Never derive metric keys from the caller's data.
    if code not in _CODES:
        code = next((key for key in _CODES if f"[{key}]" in source), "OTHER")
    if code == "EXCEL_PASTE_REJECTED":
        # Distinct from a missing readback even if Ctrl+V was dispatched.
        return code, "confirmed_rejections"
    if "[DISPATCHED_ONCE]" in source:
        return code, "dispatched_unconfirmed"
    if code == "OTHER" and name == "Batch" and ("steps[" in head or "快捷键无效" in head):
        return "INVALID_ARGUMENT", "guard_stops"
    if code in _GUARDS or "Batch 暂停" in head:
        return code, "guard_stops"
    return code, "faults"


def _record_response(name, result, completed, code=None):
    """Measure MCP content once. Exclude protocol wrappers and duplicate structuredContent."""
    from fastmcp.utilities.types import Image
    text_bytes = image_bytes = images = 0
    first = None
    for part in result if isinstance(result, list) else (result,):
        if isinstance(part, Image):
            images += 1
            image_bytes += len(part.data or b"")
        elif getattr(part, "type", None) == "image" and isinstance(getattr(part, "data", None), str):
            # MCP uses unwrapped base64. Account for padding without decoding a screenshot.
            images += 1
            data = part.data
            image_bytes += len(data) * 3 // 4 - data.endswith("=") - data.endswith("==")
        else:
            text = part if isinstance(part, str) else getattr(part, "text", None)
            if isinstance(text, str):
                text_bytes += len(text.encode("utf-8", errors="replace"))
                if first is None:
                    first = text
            elif isinstance(part, dict):
                text_bytes += _json_bytes(part)
    issue = _issue(name, first or "", completed, code)
    delta = dict(responses=1, response_utf8_bytes=text_bytes, images=images,
                 image_bytes=image_bytes, issues=int(bool(issue)))
    request = _request.get()
    if not issue and (name in {"Click", "Type", "Shortcut", "Scroll", "App", "Move"}
                      or (name == "Batch" and request and request.desktop_op)):
        delta["desktop_actions"] = 1
    if issue:
        category, group = issue
        delta["issue_" + category] = delta[group] = 1
        if category == "PASTE_UNCONFIRMED" and group == "guard_stops":
            delta["paste_preflight_stops"] = 1
    with _stats_lock:
        _accumulate(delta)


def record_result(tool, result, completed, elapsed_ms):
    """Retain direct invocation support. With MCP, only the gate counts replies."""
    name = tool.removesuffix("-Tool")
    with _stats_lock:
        _accumulate({"tool_ms": elapsed_ms})
        if _request.get() is not None:
            return
        _received(name, None)
    _record_response(name, result, completed)


_REQUIRED = ("calls", "batches", "images", "issues", "status_calls")


def _summary(values, brief):
    # A local heuristic only. Model-reported vision tokens stay separate.
    for name in (_REQUIRED if brief else _METRIC_KEYS):
        values.setdefault(name, 0)
    size = values.get("request_utf8_bytes", 0) + values.get("response_utf8_bytes", 0)
    values["text_tokens_estimate"] = (size + 2) // 3
    if brief:
        return {k: v for k, v in values.items() if v or k in _REQUIRED}
    return values


_METRIC_KEYS = (
    "desktop_actions", "query_hints", "query_stops",
    "status_calls", "responses", "request_utf8_bytes", "response_utf8_bytes", "image_bytes",
    "guard_stops", "dispatched_unconfirmed", "faults", "paste_linked_grid",
    "confirmed_rejections", "paste_preflight_stops", "excel_paste_rejected", "excel_paste_prompts",
    "formula_bar", "formula_bar_rechecks", "paste_selection_rechecks",
    "clipboard_preflight_rechecks", "paste_grid_settles",
    "explorer_renames", "rename_rechecks", "rename_unconfirmed",
    "vision_requests", "vision_cache_hits", "vision_upload_bytes", "vision_429",
    "vision_timeouts", "vision_usage_reports", "vision_prompt_tokens",
    "vision_completion_tokens", "vision_total_tokens",
    "calls", "batches", "images", "issues", "tool_ms", "resumes", "timeouts",
    "restores", "parent_returns", "virtual_clicks", "virtual_double_clicks",
    "paste_verified", "paste_unverified", "paste_rejected", "clipboard_restore_skipped",
    "menu_steps", "context_stops", "auto_returns", "return_delay_ms", "view_polls",
    "frame_retries", "vision_calls", "vision_fallbacks", "vision_errors", "return_failures",
    "formula_exact", "formula_presence", "paste_focus_rechecks",
    "ribbon_stops", "ribbon_resets", "excel_conflicts", "excel_instances", "sheet_renames", "excel_redraws",
    "chart_grid_navigation", "chart_grid_returns",
    "paste_readback_rechecks", "paste_readback_recoveries", "paste_foreground_recoveries",
    "paste_after_dispatch_unconfirmed", "clipboard_busy_rechecks",
)


def _metrics_locked(brief):
    values = {key: _counts[key] for key in _METRIC_KEYS}
    values.update((k, v) for k, v in _counts.items() if k.startswith("issue_"))
    return _summary(values, brief)


def metrics(*, brief=False):
    with _stats_lock:
        return _metrics_locked(brief)


def status_metrics(*, brief=False):
    """Take both views under the same lock, including during concurrent calls."""
    with _stats_lock:
        return _metrics_locked(brief), _task_locked(brief)


def compact():
    default = "1" if os.getenv("WINDOWS_MCP_POINTER") == "virtual" else "0"
    return os.getenv("WINDOWS_MCP_COMPACT", default) == "1"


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


def hide_pointer():
    """Stop feedback without starting a helper or waiting inside the lease lock."""
    if _thread is not None and _thread.is_alive():
        _events.put(("pointer_hide",))


def begin(tool):
    if sys.platform != "win32" or os.getenv("WINDOWS_MCP_PROGRESS") != "1":
        return None
    label = _LABELS.get(tool.removesuffix("-Tool"), "操作电脑")
    state = [next(_IDS), label, 0, 0, "running"]
    _emit(tuple(state))
    return _current.set(state)


_DESKTOP_OPS = frozenset({
    "click", "click_idx", "click_text", "invoke_text", "expand_text", "set_value",
    "shortcut", "type", "paste", "select_cell", "rename_sheet", "rename_item", "exit_chart",
    "switch", "ensure_window", "drag", "move", "scroll",
})


def step(op, completed, total):
    # A read-only Batch (including a long wait) must not renew the search budget.
    req = _request.get()
    if req is not None and op in _DESKTOP_OPS:
        req.desktop_op = True
    state = _current.get()
    if state and state[-1] == "running":
        state[1:4] = [_LABELS.get(op, _LABELS.get(str(op).capitalize(), "执行操作")), completed, total]
        _emit(tuple(state))


def nested(op):
    state = _current.get()
    step(op, state[2] if state else 0, state[3] if state else 0)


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
