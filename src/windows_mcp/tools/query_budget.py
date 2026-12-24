"""Bound DSH's repeated text-only searches without authorizing any desktop action."""

from collections import OrderedDict
from dataclasses import dataclass
import os
from threading import Lock
from time import monotonic

from windows_mcp.desktop.ai_client import family
from windows_mcp.infrastructure import activity

_HINT_AT = 4
_LIMIT = 8
_PROBE_INTERVAL = 10
_IDLE_RESET = 30
_LOCK = Lock()


@dataclass
class _Run:
    view: int
    count: int
    last_read: float
    last_call: float


_RUNS: OrderedDict[tuple, _Run] = OrderedDict()


class QueryLimit(Exception):
    """Return a guard receipt without publishing an undelivered cache revision."""


def _stop(hwnd, *, repeated=False):
    if repeated:
        raise QueryLimit("[QUERY_LIMIT] 停止轮询，ControlStatus(release=true) 后汇报。")
    raise QueryLimit(
        f"[QUERY_LIMIT] hwnd={hwnd} 同一界面反复查询。停止换词，勿重试。"
        f"可用一次 WindowState(window='hwnd:{hwnd}',include_screenshot=true,diff=false) 核对整窗，"
        "仍不确定则 ControlStatus(release=true) 并汇报。"
    )


def begin(session, stamp, title, region, *, filtered):
    """Limit rapid re-scans. Unfiltered reads can always probe for a view change."""
    client = family(os.getenv("WINDOWS_MCP_CLIENT", "")) or family(activity.client_name.get())
    if not session or client != "deepseek":
        return None
    task = activity.task_metrics(brief=True)
    metrics = task["metrics"] if task else activity.metrics(brief=True)
    key = (session, stamp, task["id"] if task else 0, metrics.get("desktop_actions", 0),
           hash((title, tuple(region or ()))))
    now = monotonic()
    with _LOCK:
        old = _RUNS.get(key)
        if (filtered and old and old.count >= _LIMIT
                and now - old.last_read < _PROBE_INTERVAL):
            old.last_call = now
        else:
            return key
    _stop(stamp[0], repeated=True)


def observe(key, elements, signatures):
    """Compare the unfiltered view, ignoring query, revision and volatile UIA IDs."""
    if key is None:
        return ""
    # Store no text, addresses, or user inputs. A new selection, value or position
    # must be visible as progress even if the current query would hide it.
    view = hash(tuple(sorted(
        (signatures[e["key"]], e.get("x", 0), e.get("y", 0)) for e in elements.values()
    )))
    now = monotonic()
    with _LOCK:
        old = _RUNS.get(key)
        same = old and old.view == view and now - old.last_call < _IDLE_RESET
        count = old.count + 1 if same else 1
        _RUNS[key] = _Run(view, count, now, now)
        _RUNS.move_to_end(key)
        if len(_RUNS) > 32:
            _RUNS.popitem(last=False)
    if count >= _LIMIT:
        _stop(key[1][0], repeated=count > _LIMIT)
    if count == _HINT_AT:
        activity.count("query_hints")
        return (
            "[QUERY_HINT] 界面未变，query 仅匹配连续子串，partial 表示未列全。"
            "停止逐项枚举。请用一次整窗截图核对，等待变化用 WaitFor。"
        )
    return ""
