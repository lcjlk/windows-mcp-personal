"""Replay DSH's changing search strings against a fake, stationary Excel tree."""

from collections import Counter, OrderedDict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from windows_mcp.infrastructure import activity
from windows_mcp.tools import query_budget as budget, window_state as state


@pytest.fixture
def excel(monkeypatch):
    sample = SimpleNamespace(
        now=0, name="文档恢复", selected=False, x=100, ctx=SimpleNamespace(session_id="dsh-1"),
        stamp=(42, 900, 4, 128), title="工作簿1 - Excel", rect=(0, 0, 1024, 768),
    )
    monkeypatch.setenv("WINDOWS_MCP_CLIENT", "deepseek-harness")
    monkeypatch.setenv("WINDOWS_MCP_COMPACT", "1")
    monkeypatch.setattr(budget, "_RUNS", OrderedDict())
    monkeypatch.setattr(budget, "monotonic", lambda: sample.now)
    monkeypatch.setattr(activity, "_counts", Counter())
    monkeypatch.setattr(activity, "_baseline", None)
    monkeypatch.setattr(activity, "_task_id", 0)
    monkeypatch.setattr(activity, "_task_since", 0.0)
    monkeypatch.setattr(state, "_CACHE", OrderedDict())
    monkeypatch.setattr(state, "_LAST_HWND", None)
    monkeypatch.setattr(state, "_REV_SEQ", 0)
    monkeypatch.setattr(state, "input_warning", lambda hwnd: "")
    monkeypatch.setattr(state, "_state_stamp", lambda *_: sample.stamp)
    monkeypatch.setattr(state, "resolve_window_hwnd", lambda _: (
        sample.stamp[0], sample.title, sample.rect))
    monkeypatch.setattr(state, "get_window_capture_region", lambda _: list(sample.rect))
    monkeypatch.setattr(state.vision, "status", lambda: {"enabled": False})
    monkeypatch.setattr(state.escape_guard, "check", lambda: None)
    monkeypatch.setattr(state.window_capture, "bind", lambda _: state.window_capture.Target(
        sample.stamp + sample.rect, sample.title))
    monkeypatch.setattr(state, "_inline_window", lambda target, text, **kw: text + " [image]")

    def tree(hwnd, **kwargs):
        # UIA may regenerate its runtime ID without a visible screen change.
        key = f"temporary-{sample.tree.call_count}"
        entry = dict(index=0, key=key, name=sample.name, x=sample.x, y=10, desc="[#0] title")
        return {0: entry}, {key: f"{sample.name}|{sample.selected}"}, "", True

    sample.tree = Mock(side_effect=tree)
    monkeypatch.setattr(state, "_extract_settled_tree", sample.tree)
    registry = {}
    server = SimpleNamespace(tool=lambda **kw: lambda fn: registry.update(
        {kw["name"]: fn.__wrapped__}))
    state.register(server, get_desktop=None, get_analytics=lambda: None)

    def read(query="A4", **kw):
        return registry["WindowState"](window=f"hwnd:{sample.stamp[0]}", query=query,
                                       diff=False, ctx=sample.ctx, **kw)

    sample.read = read
    return sample


def exhaust(excel):
    replies = [excel.read(q) for q in ["文档恢复", "任务窗格", "恢复", "关闭", "状态栏", "A4", "翻页", "A3"]]
    assert "QUERY_HINT" in replies[3] and "partial=True" in replies[3]
    assert all("QUERY_LIMIT" not in reply for reply in replies[:7])
    assert replies[-1].startswith("[QUERY_LIMIT]") and "release=true" in replies[-1]


def test_changing_query_does_not_renew_budget_or_publish_stale_revision(excel):
    exhaust(excel)
    assert state._REV_SEQ == 7
    for i in range(101):
        assert excel.read(f"A{i}").startswith("[QUERY_LIMIT]")
    assert excel.tree.call_count == 8 and state._REV_SEQ == 7
    assert "文档恢复" not in repr(budget._RUNS)
    assert activity.metrics()["query_hints"] == 1
    assert activity.metrics()["query_stops"] == 102
    assert "[image]" in excel.read(include_screenshot=True)
    assert "Full" in state.capture_window_state_text("hwnd:42", diff=False)[0]
    assert excel.read().startswith("[QUERY_LIMIT]")
    excel.selected = True
    assert "Full" in excel.read("")
    assert "Full" in excel.read()


def test_real_time_bursts_probe_changes_and_expire_after_idle(excel):
    for i in range(109):
        excel.now += 3.5
        result = excel.read(f"控件{i}")
        assert ("QUERY_LIMIT" in result) == (i >= 7)
    assert excel.tree.call_count < 45
    excel.now += 10
    excel.x += 1
    assert "Full" in excel.read()
    for _ in range(7):
        excel.read()
    assert "QUERY_LIMIT" in excel.read()
    excel.now += 30
    assert "Full" in excel.read()


def test_isolation_and_no_shared_budget_for_unknown_session(excel, monkeypatch):
    exhaust(excel)
    excel.ctx.session_id = "dsh-2"
    assert "Full" in excel.read()
    excel.ctx.session_id = "dsh-1"
    first = excel.stamp
    for stamp in [(43, 900, 4, 128), (42, 901, 4, 128), (42, 900, 5, 128)]:
        excel.stamp = stamp
        assert "Full" in excel.read()
    excel.stamp = first
    assert "QUERY_LIMIT" in excel.read()
    activity.start_task()
    assert "Full" in excel.read()
    excel.ctx.session_id = ""
    assert all("Full" in excel.read() for _ in range(20))
    excel.ctx.session_id = "dsh-1"
    monkeypatch.setenv("WINDOWS_MCP_CLIENT", "codex")
    assert all("Full" in excel.read() for _ in range(20))
    assert len(budget._RUNS) <= 6


def test_modern_stdio_uses_lifespan_with_fresh_connection_ids(excel):
    excel.ctx._is_modern_protocol = lambda: True
    excel.ctx.transport = "stdio"
    excel.ctx.lifespan_context = {"windows_mcp_stdio_session": "A"}
    for i in range(8):
        excel.ctx.session_id = f"request-{i}"
        result = excel.read(f"行{i}")
    assert "QUERY_LIMIT" in result and "hwnd:42" in result
    assert "WindowState(" not in excel.read()
    excel.ctx.lifespan_context["windows_mcp_stdio_session"] = "B"
    assert "Full" in excel.read()


def test_esc_and_cancel_take_precedence_during_cooldown(excel, monkeypatch):
    exhaust(excel)
    monkeypatch.setattr(activity, "cancelled", lambda: True)
    assert excel.read().startswith("[CANCELLED]")
    monkeypatch.setattr(state.escape_guard, "check", Mock(side_effect=state.EscapeAbortedError()))
    with pytest.raises(state.EscapeAbortedError):
        excel.read()
    assert activity.metrics()["query_stops"] == 1


def test_only_successful_actions_renew_budget(excel):
    activity.start_task()
    exhaust(excel)
    for op, report in [("wait", "Batch 完成 1/1"), ("read", "Batch 完成 1/1"),
                       ("click_idx", "Batch 中止 0/1 [VIRTUAL_POINTER]")]:
        token = activity.enter_call("Batch", {})
        activity.step(op, 0, 1)
        activity.leave_call(token, "Batch", report)
        assert "QUERY_LIMIT" in excel.read()
    token = activity.enter_call("Batch", {})
    activity.nested("paste")
    activity.leave_call(token, "Batch", "Batch 完成 1/1")
    assert activity.task_metrics()["metrics"]["desktop_actions"] == 1
    assert "Full" in excel.read()
    for _ in range(7):
        excel.read()
    assert "QUERY_LIMIT" in excel.read()
    token = activity.enter_call("Shortcut", {})
    activity.leave_call(token, "Shortcut", "Pressed ctrl+home.")
    assert "Full" in excel.read()


@pytest.mark.parametrize("code", ["QUERY_LIMIT", "EXCEL_RECOVERY_GUARD", "CELL_SELECTION_UNCONFIRMED"])
def test_dsh_guards_counted_as_protection(code):
    assert activity._issue("WindowState", f"[{code}] skipped", True, None) == (code, "guard_stops")
