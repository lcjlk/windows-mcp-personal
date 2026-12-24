"""R10: compact summaries, complete audit counters and disjoint outcomes, without desktop input."""

from collections import Counter
from copy import deepcopy
from types import SimpleNamespace as Obj

import pytest
from fastmcp import Client, FastMCP

from windows_mcp import vision
from windows_mcp.desktop import control_overlay, focus_recovery, operation_queue
from windows_mcp.infrastructure import activity
from windows_mcp.tools import control_status
from windows_mcp.tools.control_notifications import ControlNotifier, ControlToolGate


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(activity, "_counts", Counter())
    monkeypatch.setattr(activity, "_baseline", None)
    monkeypatch.setattr(activity, "_task_id", 0)
    monkeypatch.setattr(activity, "_task_since", 0.0)
    monkeypatch.setenv("WINDOWS_MCP_POINTER", "virtual")
    monkeypatch.setenv("WINDOWS_MCP_COMPACT", "1")
    monkeypatch.setenv("WINDOWS_MCP_COOPERATIVE", "1")


def sample():
    # Same shape as an R9 session after 12 window reads and 3 returned images.
    totals = dict(status_calls=2, responses=14, request_utf8_bytes=654, response_utf8_bytes=4443,
                  image_bytes=22914, calls=15, batches=0, images=3, issues=0, tool_ms=350,
                  text_tokens_estimate=1699)
    return dict(
        state="ready", enabled=True, wait_seconds=0.0, idle_timeout_seconds=10.0, generation=1,
        policy="relaxed", desktop_queue=dict(policy="fifo", active=None, waiting=0, this_server=0),
        vision=dict(enabled=True, tag="[Vision=ON]", provider="modelscope", model="Qwen/Qwen3.8-Flash-Next",
                    fallback="Qwen/Qwen4-35B-A3B", mode="explicit_full_window"),
        task=dict(id=1, elapsed_ms=2164, metrics=totals.copy()), consent_countdown_seconds=0,
        metrics=totals, notice=dict(visible=0, panel=None, layout="top_center", exit="physical_esc"),
        capture_policy="explicit_full_window_only", cooperative=True, pointer_mode="virtual",
        timing=dict(resume_idle_seconds=3, batch_wait_limit_seconds=15, auto_return_seconds=8,
                    wait_mode="intervention", takeover_idle_seconds=10.0, lease_expirations=0,
                    stall_seconds=30, last_input_monotonic_ms=0, last_input_kind="", events=[]),
        ui_busy=False, uia_worker=dict(busy=False, busy_seconds=0.0, abandoned_calls=0,
                                      queued_calls=0, last_completed_age_seconds=0.116),
        build="coop-3.15.8-r10",
    )


def test_typical_compact_status_budget_and_counter_identity():
    original = sample()
    brief = control_status._compact_status(deepcopy(original))
    assert activity._json_bytes(brief) <= 950
    assert activity._json_bytes(brief) < 0.7 * activity._json_bytes(original)
    assert brief["metrics_match_task"] is True
    assert brief["task"] == original["task"]
    assert brief["task"]["metrics"] == original["metrics"]
    for k in ("calls", "batches", "images", "issues", "status_calls"):
        assert brief["metrics"][k] == original["metrics"][k]
    for k in ("state", "pointer_mode", "cooperative", "wait_seconds", "idle_timeout_seconds",
              "capture_policy", "consent_countdown_seconds", "ui_busy", "enabled"):
        assert brief[k] == original[k]
    for field in ("resume_idle_seconds", "batch_wait_limit_seconds", "auto_return_seconds", "wait_mode"):
        assert brief["timing"][field] == original["timing"][field]


@pytest.mark.parametrize("case", ["no task", "earlier calls", "issues"])
def test_different_intervals_never_merge(case):
    result = sample()
    if case == "no task":
        result["task"] = None
    elif case == "earlier calls":
        # Identical call counts alone do not authorize merging.
        result["metrics"]["response_utf8_bytes"] += 5
    else:
        for m in (result["metrics"], result["task"]["metrics"]):
            m.update(issues=1, confirmed_rejections=1)
    brief = control_status._compact_status(deepcopy(result))
    assert "metrics_match_task" not in brief
    assert brief["metrics"] == result["metrics"]
    assert brief["task"] == result["task"]


@pytest.mark.parametrize("field", ["busy", "queued_calls", "abandoned_calls"])
def test_running_queue_and_busy_worker_are_not_suppressed(field):
    result = sample()
    result["state"] = "user"
    result["wait_seconds"] = 1.95
    result["desktop_queue"].update(active="codex", waiting=1, this_server=2)
    result["uia_worker"][field] = 1
    result["ui_busy"] = bool(result["uia_worker"]["busy"])
    brief = control_status._compact_status(deepcopy(result))
    for k in ("wait_seconds", "state", "desktop_queue", "uia_worker", "ui_busy"):
        assert brief[k] == result[k]


@pytest.mark.parametrize(("report", "expected", "category"), [
    ("Batch 中止 0/1 [PASTE_UNCONFIRMED] 原值变化", "PASTE_UNCONFIRMED", "guard_stops"),
    ("Batch 中止 0/1 [PASTE_UNCONFIRMED] [DISPATCHED_ONCE]\n后置截图失败: [VIEW_MISMATCH]",
     "PASTE_UNCONFIRMED", "dispatched_unconfirmed"),
    ("Batch 中止 0/1 [EXCEL_PASTE_REJECTED] [DISPATCHED_ONCE]\n后置截图失败: [VIEW_MISMATCH]",
     "EXCEL_PASTE_REJECTED", "confirmed_rejections"),
    ("Batch 中止 0/1 [EXCEL_PASTE_PROMPT] [DISPATCHED_ONCE]", "EXCEL_PASTE_PROMPT", "dispatched_unconfirmed"),
    ("Batch 中止 1/3 [CONTEXT_LOST]\n1. read([DISPATCHED_ONCE])", "CONTEXT_LOST", "guard_stops"),
    ("Batch 中止 0/1\n1. FAILED(paste): [EXCEL_PASTE_REJECTED] [DISPATCHED_ONCE]",
     "EXCEL_PASTE_REJECTED", "confirmed_rejections"),
    ("Batch 完成 1/1\n1. read([EXCEL_PASTE_REJECTED])\n后置截图失败: [WINDOW_CAPTURE_FAILED]",
     "WINDOW_CAPTURE_FAILED", "faults"),
])
def test_single_primary_failure(report, expected, category):
    activity.start_task()
    activity.record_result("Batch-Tool", report, True, 1)
    totals, task = activity.status_metrics()
    for counts in (totals, task["metrics"]):
        assert counts["issues"] == counts["issue_" + expected] == counts[category] == 1
        assert sum(counts[key] for key in (
            "guard_stops", "confirmed_rejections", "dispatched_unconfirmed", "faults"
        )) == 1
        assert counts["paste_preflight_stops"] == int(
            expected == "PASTE_UNCONFIRMED" and category == "guard_stops"
        )


def test_verified_recovery_is_not_an_issue_and_mirror_counts_are_independent():
    activity.start_task()
    for key in ("formula_bar", "formula_exact", "formula_bar_rechecks", "paste_selection_rechecks",
                "clipboard_preflight_rechecks", "paste_grid_settles", "resumes", "paste_readback_recoveries"):
        activity.count(key)
    activity.record_result("Batch-Tool", "Batch 完成 1/1\n[RESUMED] 1", True, 10)
    totals, task = activity.status_metrics()
    assert totals == task["metrics"]
    assert totals["formula_bar"] == totals["formula_exact"] == totals["resumes"] == 1
    assert totals["paste_readback_recoveries"] == 1
    assert not totals["issues"]


async def test_release_and_details_keep_complete_diagnostics(monkeypatch):
    source = sample()
    events = [dict(event="focus_resume", monotonic_ms=i*3000, elapsed_ms=9,
                   activation_ms=4, input_times_ms={"move": i}) for i in range(6)]
    source["timing"]["events"] = events
    source["notice"]["panel"] = dict(width=700)
    owner = Obj(enabled=True, policy="relaxed", shared_input_at=0, consent_countdown_seconds=0)
    owner.status = owner.release = lambda: {key: source[key] for key in (
        "state", "enabled", "policy", "generation", "idle_timeout_seconds", "wait_seconds"
    )}
    monkeypatch.setattr(control_status, "get_controller", lambda: owner)
    monkeypatch.setattr(control_status, "uia_worker_status", lambda: source["uia_worker"])
    monkeypatch.setattr(vision, "status", lambda: source["vision"])
    monkeypatch.setattr(control_overlay, "notice_status", lambda: source["notice"])
    monkeypatch.setattr(operation_queue, "enabled", False)
    monkeypatch.setattr(focus_recovery, "diagnostics", lambda _: source["timing"])
    monkeypatch.setattr(focus_recovery, "cancel_pending", lambda: None)
    app = FastMCP("r10-offline")
    app.add_middleware(ControlToolGate(owner, ControlNotifier(owner)))
    control_status.register(app, get_desktop=None, get_analytics=None)
    async with Client(app) as client:
        brief = (await client.call_tool("ControlStatus", {"start_task": True})).data
        full = (await client.call_tool("ControlStatus", {"details": True})).data
        end = (await client.call_tool("ControlStatus", {"release": True})).data
    assert len(brief["timing"]["events"]) == brief["timing"]["events_omitted"] == 3
    assert "input_times_ms" not in brief["timing"]["events"][0]
    assert end["metrics"]["calls"] == end["task"]["metrics"]["calls"] == 3
    assert end["metrics"]["responses"] == 2
    assert "panel" not in brief["notice"]
    for reply in (full, end):
        assert reply["build"] == "coop-3.15.8-r11-dsh-dev"
        assert reply["timing"] == source["timing"]
        assert reply["timing"]["events"][0]["input_times_ms"] == {"move": 0}
        for key in ("vision", "notice", "uia_worker"):
            assert reply[key] == source[key]
        for key in ("formula_bar", "formula_bar_rechecks", "paste_grid_settles",
                    "excel_paste_rejected", "excel_paste_prompts", "confirmed_rejections"):
            assert reply["metrics"][key] == reply["task"]["metrics"][key] == 0
