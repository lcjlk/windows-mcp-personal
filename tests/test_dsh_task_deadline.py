"""Isolated DSH deadlines. No desktop input, live observer or real sleeps."""

from collections import Counter
from types import SimpleNamespace as NS
from unittest.mock import Mock

from fastmcp import Client, FastMCP
import pytest

from windows_mcp import vision
from windows_mcp.desktop import control, control_overlay, focus_recovery, operation_queue, screenshot_file
from windows_mcp.infrastructure import activity
from windows_mcp.tools import batch, control_status, input
from windows_mcp.tools.control_notifications import ControlNotifier, ControlToolGate


@pytest.fixture
def world(monkeypatch):
    clock = NS(now=100.0)

    def advance(seconds):
        clock.now += seconds

    clock.advance = advance
    monkeypatch.setattr(activity, "time", NS(monotonic=lambda: clock.now, sleep=advance))
    monkeypatch.setattr(activity, "_counts", Counter())
    monkeypatch.setattr(activity, "_baseline", None)
    monkeypatch.setattr(activity, "_task_id", 0)
    monkeypatch.setattr(activity, "_task_limit", None)
    monkeypatch.setattr(activity, "_task_since", 0.0)
    monkeypatch.setenv("WINDOWS_MCP_CLIENT", "deepseek-harness")
    monkeypatch.setenv("WINDOWS_MCP_POINTER", "virtual")
    monkeypatch.setenv("WINDOWS_MCP_PROGRESS", "0")
    monkeypatch.setattr(operation_queue, "enabled", False)
    monkeypatch.setattr(vision, "status", lambda: {"enabled": False})
    monkeypatch.setattr(control_overlay, "notice_status", lambda: {"visible": 0})
    monkeypatch.setattr(control_status, "uia_worker_status", lambda: {"busy": False})
    monkeypatch.setattr(focus_recovery, "diagnostics", lambda _: {"events": []})
    monkeypatch.setattr(focus_recovery, "cancel_pending", Mock())
    owner = control.ControlCoordinator()
    owner.enabled = False
    owner.status = lambda: {"state": "ready", "enabled": owner.enabled}
    owner.release = Mock(side_effect=owner.status)
    monkeypatch.setattr(control_status, "get_controller", lambda: owner)
    monkeypatch.setattr(control, "get_controller", lambda: owner)
    mcp = FastMCP("fake-dsh")
    mcp.add_middleware(ControlToolGate(owner, ControlNotifier(owner)))
    control_status.register(mcp, get_desktop=None, get_analytics=None)
    actions = []

    @mcp.tool(name="Batch")
    def batch_tool():
        actions.append("write")
        return "ok"

    @mcp.tool(name="WindowState")
    def read_tool():
        actions.append("read")
        return "ok"

    return NS(clock=clock, owner=owner, server=mcp, actions=actions)


async def test_dsh_limit_survives_status_and_release_until_new_task(world):
    async with Client(world.server) as client:
        start = await client.call_tool("ControlStatus", {"start_task": True, "task_timeout_seconds": 600})
        assert start.data["task"]["timeout_seconds"] == 600
        assert start.data["task"]["remaining_ms"] == 600000
        assert start.data["task"]["expired"] is False
        world.clock.advance(599.5)
        await client.call_tool("Batch")
        status = await client.call_tool("ControlStatus", {"details": True})
        assert status.data["task"]["remaining_ms"] == 500
        world.clock.advance(.5)
        for tool in ["WindowState", "Batch"]:
            denied = await client.call_tool(tool, raise_on_error=False)
            assert denied.is_error and "[TASK_TIMEOUT]" in denied.content[0].text
        end = await client.call_tool("ControlStatus", {"release": True})
        world.owner.release.assert_called_once()
        assert end.data["task"]["expired"] and end.data["task"]["remaining_ms"] == 0
        assert end.data["task"]["metrics"]["issue_TASK_TIMEOUT"] == 2
        blocked = await client.call_tool("Batch", raise_on_error=False)
        assert blocked.is_error and world.actions == ["write"]
        fresh = await client.call_tool("ControlStatus", {"start_task": True})
        assert "timeout_seconds" not in fresh.data["task"]
        world.clock.advance(100000)
        await client.call_tool("WindowState")
        assert world.actions == ["write", "read"]


@pytest.mark.parametrize("args", [
    {"task_timeout_seconds": 600},
    {"start_task": True, "task_timeout_seconds": 0},
    {"start_task": True, "task_timeout_seconds": -1},
    {"start_task": True, "task_timeout_seconds": True},
    {"start_task": True, "task_timeout_seconds": 1.5},
])
async def test_invalid_limit_cannot_reset_task(world, args):
    async with Client(world.server) as client:
        await client.call_tool("ControlStatus", {"start_task": True, "task_timeout_seconds": 60})
        world.clock.advance(2)
        result = await client.call_tool("ControlStatus", args, raise_on_error=False)
        assert result.is_error
        task = (await client.call_tool("ControlStatus")).data["task"]
        assert task["id"] == 1 and task["remaining_ms"] == 58000


async def test_other_client_unchanged(world, monkeypatch):
    monkeypatch.setenv("WINDOWS_MCP_CLIENT", "codex")
    async with Client(world.server) as client:
        result = await client.call_tool("ControlStatus", {"start_task": True, "task_timeout_seconds": 60},
                                        raise_on_error=False)
        assert result.is_error
        await client.call_tool("ControlStatus", {"start_task": True})
        world.clock.advance(9999)
        await client.call_tool("Batch")
        assert world.actions == ["write"]


@pytest.mark.parametrize("name", ["WindowState", "Batch"])
async def test_takeover_first(world, name):
    world.owner.enabled = True
    world.owner.status = lambda: {"state": "user", "enabled": True}
    activity.status_requested(True, 1)
    world.clock.advance(1)
    async with Client(world.server) as client:
        reply = await client.call_tool(name, raise_on_error=False)
        assert reply.is_error and "USER_CONTROL" in reply.content[0].text
        assert world.actions == []


def test_deadline_pinned_for_inflight_calls(world):
    activity.status_requested(True, 5)
    token = activity.enter_call("Batch", {})
    try:
        activity.check_task_deadline()
        activity.start_task()
        with pytest.raises(control.ControlBlocked, match="TASK_TIMEOUT"):
            world.owner.checkpoint_current()
    finally:
        activity.leave_call(token, "Batch")


def test_expired_task_releases_idle_lease(world):
    activity.status_requested(True, 5)
    world.owner._state = "ai"
    world.clock.advance(4)
    assert not world.owner._tick_locked(world.clock.now)
    world.clock.advance(1)
    assert world.owner._tick_locked(world.clock.now)
    assert world.owner._state == "ready"


@pytest.mark.parametrize("serial", [None, 1])
@pytest.mark.parametrize("tool", ["Wait", "WaitFor", "Batch"])
def test_interrupt_long_wait(world, monkeypatch, serial, tool):
    registry = {}
    mcp = NS(tool=lambda **kw: lambda fn: registry.update({kw["name"]: fn.__wrapped__}))
    input.register(mcp, get_desktop=lambda: NS(get_state=lambda **kw: None), get_analytics=lambda: None)
    monkeypatch.setattr(control, "physical_escape_serial", lambda: serial)
    monkeypatch.setattr(control, "escape_since", lambda _: False)
    monkeypatch.setattr(input, "_matches_wait_condition", lambda **kw: (False, ""))
    monkeypatch.setattr(input, "time", activity.time)
    monkeypatch.setattr(batch, "time", activity.time)
    monkeypatch.setattr(batch, "get_controller", lambda: world.owner)
    monkeypatch.setattr(batch.escape_guard, "pressed", lambda: False)
    activity.status_requested(True, 1)
    token = activity.enter_call(tool, {})
    try:
        with pytest.raises(control.ControlBlocked, match="TASK_TIMEOUT"):
            if tool == "Wait":
                registry[tool](60)
            elif tool == "Batch":
                batch._sleep_interruptible(60)
            else:
                registry[tool]("text_exists", text="missing", timeout=60, interval=5)
        assert 101 <= world.clock.now < 101.03
    finally:
        activity.leave_call(token, tool)


def test_expired_screenshot_does_not_create_directory(world, tmp_path):
    activity.status_requested(True, 1)
    token = activity.enter_call("Screenshot", {})
    try:
        world.clock.advance(1)
        target = tmp_path / "absent" / "out.png"
        with pytest.raises(control.ControlBlocked, match="TASK_TIMEOUT"):
            screenshot_file.save_screenshot(b"data", str(target))
        assert not target.parent.exists()
    finally:
        activity.leave_call(token, "Screenshot")


def test_timeout_or_esc_prevents_vision_dispatch(world, monkeypatch):
    from windows_mcp.desktop import window_capture

    target = NS(title="test", key=(12,))
    cfg = NS(token=Mock(side_effect=AssertionError("no credentials needed")))
    monkeypatch.setattr(vision, "configured", lambda: cfg)
    monkeypatch.setattr(control, "physical_escape_serial", lambda: 10)
    monkeypatch.setattr(control, "escape_since", lambda _: False)
    monkeypatch.setattr(window_capture, "bind", lambda _: target)
    monkeypatch.setattr(window_capture, "capture", lambda _: world.clock.advance(1))
    monkeypatch.setattr(window_capture, "inspect_window", lambda _: target)
    activity.status_requested(True, 1)
    token = activity.enter_call("Screenshot", {})
    try:
        with pytest.raises(control.ControlBlocked, match="TASK_TIMEOUT"):
            vision.observe("hwnd:12", "test", "layout")
        monkeypatch.setattr(control, "escape_since", lambda _: True)
        assert "ESC_ABORT" in vision.observe("hwnd:12", "test", "layout")
        cfg.token.assert_not_called()
    finally:
        activity.leave_call(token, "Screenshot")
