"""Offline MCP counter tests. The server uses a fake owner and no UI workers."""

import asyncio
from collections import Counter
import json
from types import SimpleNamespace

from fastmcp import Client, FastMCP
from fastmcp.utilities.types import Image
import pytest

from windows_mcp import vision
from windows_mcp.desktop import control_overlay, focus_recovery, operation_queue
from windows_mcp.infrastructure import activity
from windows_mcp.infrastructure.analytics import with_analytics
from windows_mcp.tools import control_status
from windows_mcp.tools.control_notifications import ControlNotifier, ControlToolGate


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(activity, "_counts", Counter())
    monkeypatch.setattr(activity, "_baseline", None)
    monkeypatch.setattr(activity, "_task_id", 0)
    monkeypatch.setattr(activity, "_task_since", 0.0)
    monkeypatch.setenv("WINDOWS_MCP_POINTER", "virtual")
    monkeypatch.setenv("WINDOWS_MCP_PROGRESS", "0")
    monkeypatch.delenv("WINDOWS_MCP_COMPACT", raising=False)
    monkeypatch.setattr(operation_queue, "enabled", False)
    monkeypatch.setattr(control_overlay, "notice_status", lambda: {"visible": 0})
    monkeypatch.setattr(vision, "status", lambda: {"enabled": False})
    monkeypatch.setattr(control_status, "uia_worker_status", lambda: {"busy": False})
    monkeypatch.setattr(focus_recovery, "diagnostics", lambda _: {
        "events": [{"event": "resume", "index": i} for i in range(64)],
        "wait_mode": "intervention",
    })


@pytest.mark.parametrize("tool,line,code", [
    ("Screenshot", '["Error capturing screenshot: [WINDOW_ONLY]"]', "WINDOW_ONLY"),
    ("Snapshot", '["Error capturing screenshot: [WINDOW_REQUIRED]"]', "WINDOW_REQUIRED"),
    ("Batch", "Error calling tool 'Batch': steps[1][0] 快捷键无效", "INVALID_ARGUMENT"),
])
def test_serialized_guard_errors(tool, line, code):
    assert activity._issue(tool, line, True, None) == (code, "guard_stops")


@pytest.fixture
def endpoint(monkeypatch):
    owner = SimpleNamespace(enabled=True, policy="strict", state="user", shared_input_at=0)
    owner.status = lambda: {"state": owner.state, "enabled": owner.enabled}
    monkeypatch.setattr(control_status, "get_controller", lambda: owner)
    mcp = FastMCP("local-metrics")
    mcp.add_middleware(ControlToolGate(owner, ControlNotifier(owner)))
    control_status.register(mcp, get_desktop=None, get_analytics=None)
    executed = []

    @mcp.tool(name="Batch")
    @with_analytics(None, "Batch-Tool")
    def batch(text: str):
        executed.append(1)
        return ["Batch 完成 1/1\n" + text, Image(data=b"1234", format="png")]

    return mcp, owner, executed


async def test_refusal_before_dispatch_and_count_once(endpoint):
    mcp, owner, executed = endpoint
    args = {"text": "私密内容 🚲"}
    async with Client(mcp) as client:
        start = await client.call_tool("ControlStatus", {"start_task": True})
        assert start.data["task"]["metrics"]["calls"] == 1
        denied = await client.call_tool("Batch", args, raise_on_error=False)
        assert denied.is_error and not executed
        owner.enabled = False
        ok = await client.call_tool("Batch", args)
        assert not ok.is_error and executed == [1]
        check = await client.call_tool("ControlStatus")
        metrics = check.data["metrics"]
        assert metrics["calls"] == 4 and metrics["responses"] == 3
        assert metrics["status_calls"] == metrics["batches"] == 2
        assert metrics["issues"] == metrics["issue_USER_CONTROL"] == metrics["guard_stops"] == 1
        assert metrics["images"] == 1 and metrics["image_bytes"] == 4
        assert metrics["request_utf8_bytes"] == sum(
            len(json.dumps(item, separators=(",", ":"), ensure_ascii=False).encode())
            for item in ({"start_task": True}, args, args, {})
        )
        assert metrics["response_utf8_bytes"] == sum(
            len(reply.content[0].text.encode()) for reply in (start, denied, ok)
        )
        assert metrics["text_tokens_estimate"] == (
            metrics["request_utf8_bytes"] + metrics["response_utf8_bytes"] + 2
        ) // 3
        assert metrics == check.data["task"]["metrics"]
        assert args["text"] not in repr(activity._counts)
        assert args["text"] not in check.content[0].text
        assert activity.metrics()["responses"] == 4
        again = await client.call_tool("ControlStatus", {"start_task": True})
        assert again.data["task"]["metrics"]["calls"] == 1
        assert again.data["metrics"]["calls"] == 5


async def test_invalid_status_does_not_reset_task(endpoint):
    mcp, _, _ = endpoint
    async with Client(mcp) as client:
        await client.call_tool("ControlStatus", {"start_task": True})
        rejected = await client.call_tool("ControlStatus", {"start_task": "not-a-bool"}, raise_on_error=False)
        assert rejected.is_error
        assert activity.task_metrics()["id"] == 1
        assert activity.metrics()["calls"] == activity.metrics()["status_calls"] == 2
        assert activity.metrics()["faults"] == 1


async def test_compact_preserves_nonzero_metrics_and_full_diagnostics(endpoint):
    mcp, _, _ = endpoint
    vision._record_usage({"prompt_tokens": 25, "completion_tokens": 7, "total_tokens": 32})
    activity.count("vision_cache_hits", 3)
    activity.count("paste_linked_grid")
    async with Client(mcp) as client:
        brief = await client.call_tool("ControlStatus")
        full = await client.call_tool("ControlStatus", {"details": True})
    assert len(brief.content[0].text) < len(full.content[0].text) / 2
    assert [row["index"] for row in brief.data["timing"]["events"]] == [61, 62, 63]
    assert brief.data["timing"]["events_omitted"] == 61
    assert len(full.data["timing"]["events"]) == 64
    assert brief.data["timing"]["wait_mode"] == "intervention"
    assert "vision_429" not in brief.data["metrics"]
    assert full.data["metrics"]["vision_429"] == 0
    for reply in (brief, full):
        metrics = reply.data["metrics"]
        assert metrics["paste_linked_grid"] == 1
        assert metrics["vision_total_tokens"] == 32
        assert metrics["vision_cache_hits"] == 3
        assert metrics["vision_usage_reports"] == 1


@pytest.mark.parametrize(("report", "group"), [
    ("Batch 中止 0/2 [PASTE_UNCONFIRMED]", "guard_stops"),
    ("Batch 中止 1/2 [PASTE_UNCONFIRMED] [DISPATCHED_ONCE]", "dispatched_unconfirmed"),
    ("Batch 完成 1/1\n后置截图失败: [WINDOW_CAPTURE_FAILED]", "faults"),
    ("[ESC_ABORT] Batch 急停", "guard_stops"),
    ("[VISION_ERROR] timeout", "faults"),
    ("[FOCUS_TIMEOUT] timeout", "guard_stops"),
    ("Batch 完成 1/1\n1. read([ESC_ABORT])", None),
])
def test_failures_are_disjoint(report, group):
    activity.record_result("Batch-Tool", report, True, 2)
    metrics = activity.metrics()
    assert metrics["issues"] == int(bool(group))
    assert sum(metrics[k] for k in ("faults", "guard_stops", "dispatched_unconfirmed")) == metrics["issues"]
    assert group is None or metrics[group] == 1


async def test_parallel_cancel_and_error_are_counted_once():
    owner = SimpleNamespace(enabled=True, policy="desktop-only")
    gate = ControlToolGate(owner, SimpleNamespace(remember=lambda _: None))
    ctx = SimpleNamespace(message=SimpleNamespace(name="ControlStatus"))

    async def cancel(_):
        await asyncio.sleep(0)
        raise asyncio.CancelledError

    async def failed(_):
        await asyncio.sleep(0)
        raise ValueError("private")

    results = await asyncio.gather(gate.on_call_tool(ctx, cancel), gate.on_call_tool(ctx, failed),
                                   return_exceptions=True)
    assert isinstance(results[0], asyncio.CancelledError)
    assert isinstance(results[1], ValueError)
    metrics = activity.metrics()
    assert metrics["calls"] == metrics["responses"] == metrics["issues"] == 2
    assert metrics["faults"] == metrics["issue_CANCELLED"] == 1
    assert "private" not in repr(metrics)
    assert activity._request.get() is None


async def test_previous_task_late_response_excluded_from_new_task():
    gate = ControlToolGate(SimpleNamespace(enabled=False), SimpleNamespace(remember=lambda _: None))
    ctx = SimpleNamespace(message=SimpleNamespace(name="Batch"))
    entered, proceed = asyncio.Event(), asyncio.Event()

    async def delayed(_):
        entered.set()
        await proceed.wait()
        activity.count("paste_linked_grid")
        activity.record_result("Batch-Tool", "Batch 完成 1/1", True, 20)
        return "Batch 完成 1/1"

    activity.start_task()
    previous = asyncio.create_task(gate.on_call_tool(ctx, delayed))
    await asyncio.wait_for(entered.wait(), 2)
    activity.start_task()
    proceed.set()
    await previous
    cumulative = activity.metrics()
    current = activity.task_metrics()["metrics"]
    for k in ("batches", "paste_linked_grid", "responses", "tool_ms", "response_utf8_bytes"):
        assert cumulative[k] > 0 and current[k] == 0


def test_compact_explicit_opt_out(monkeypatch):
    assert activity.compact()
    monkeypatch.setenv("WINDOWS_MCP_COMPACT", "0")
    assert not activity.compact()
