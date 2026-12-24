"""Human takeover and independent cross-process desktop queue status."""

import os
from typing import Annotated

from mcp.types import ToolAnnotations
from pydantic import Field

from windows_mcp.desktop.ai_client import family
from windows_mcp.desktop.control import get_controller
from windows_mcp.infrastructure import activity
from windows_mcp.infrastructure.thread_affinity import uia_worker_status


def _compact_status(report):
    """Keep ownership and task information. Full diagnostics are opt-in."""
    report.pop("generation", None)
    queue = report.get("desktop_queue")
    if queue and not (queue.get("active") or queue.get("waiting") or queue.get("this_server")):
        report["desktop_queue"] = {"waiting": 0, "this_server": 0}
    worker = report["uia_worker"]
    if not (report["ui_busy"] or worker.get("queued_calls") or worker.get("abandoned_calls")):
        report["uia_worker"] = {"abandoned_calls": 0}
    report["notice"] = {k: v for k, v in report["notice"].items() if k != "panel"}
    report["vision"] = {k: v for k, v in report["vision"].items() if k in ("enabled", "provider")}
    timing = dict(report["timing"])
    for key in ("takeover_idle_seconds", "stall_seconds", "last_input_kind", "last_input_monotonic_ms"):
        timing.pop(key, None)
    events = timing.get("events", [])
    if len(events) > 3:
        timing["events_omitted"] = len(events) - 3
    if events:
        timing["events"] = [
            {k: v for k, v in row.items() if k not in ("input_times_ms", "attempt_ms", "activation_ms")}
            for row in events[-3:]
        ]
    report["timing"] = timing

    task, totals = report["task"], report["metrics"]
    if task and not totals["issues"] and totals == task["metrics"]:
        # Keep all per-task counters and the conventional lifetime overview.
        # Never perform a lossy merge of different intervals.
        report["metrics_match_task"] = True
        report["metrics"] = {k: v for k, v in totals.items() if k not in (
            "request_utf8_bytes", "response_utf8_bytes", "image_bytes", "responses", "tool_ms", "text_tokens_estimate"
        )}
    return report


def register(mcp, *, get_desktop, get_analytics):
    @mcp.tool(
        name="ControlStatus",
        description='start_task=true begins a new process-local task counter without clearing cumulative metrics. Get the desktop control owner (state), enabled, policy, idle_timeout_seconds and wait_seconds. state="disabled" (enabled=false) means control coordination is turned off, not that AI may not act: every listed tool (including Click, Type and Shortcut when enabled) still works, just without ownership gating, the consent prompt or user-takeover detection, and there is nothing to take or release. AI control has no time limit: once AI has the desktop it keeps it until the user takes over or release=true hands it back, so release when the desktop work is done or before waiting on the user. idle_timeout_seconds is a different setting: after the user takes the desktop back, AI may take it again only once the user has been idle that many seconds; wait_seconds is the time left. These settings are read when the server starts and cannot be changed at runtime: set them in the [control] table of ~/.windows-mcp/config.toml (enabled, policy, idle_timeout_seconds), with the serve options --control/--no-control, --control-policy and --control-idle-timeout, or with WINDOWS_MCP_CONTROL, WINDOWS_MCP_CONTROL_POLICY and WINDOWS_MCP_CONTROL_IDLE_TIMEOUT, then restart the server.',
        annotations=ToolAnnotations(
            title="ControlStatus",
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    def control_status_tool(
        release: bool = False, start_task: bool = False, details: bool = False,
        task_timeout_seconds: Annotated[int, Field(strict=True, gt=0, le=2**53-1)] | None = None,
    ) -> dict:
        if task_timeout_seconds is not None:
            if not start_task or family(os.getenv("WINDOWS_MCP_CLIENT", "")) != "deepseek":
                raise ValueError("task_timeout_seconds 仅限 DSH 专用进程开启新任务时配合 start_task=true 使用。")
        activity.status_requested(start_task, task_timeout_seconds)
        controller = get_controller()
        status = controller.release() if release else controller.status()
        worker = uia_worker_status()
        from windows_mcp.desktop import operation_queue, focus_recovery, control_overlay
        if release and status.get("state") == "ready":
            focus_recovery.cancel_pending()
        if release and status.get("state") == "ready" and control_overlay.notice_status()["visible"]:
            # Acknowledge the hide before returning visibility to the caller.
            # A newer generation wins if another request already started.
            control_overlay.set_active(False, generation=status.get("generation"))
        if operation_queue.enabled:
            status = {**status, "desktop_queue": operation_queue.shared().status()}
        from windows_mcp import vision
        brief = activity.compact() and not details and not release
        timing = focus_recovery.diagnostics(controller) if hasattr(controller, "shared_input_at") else {}
        totals, task = activity.status_metrics(brief=brief)
        report = {
            **status,
            "build": "coop-3.15.8-r11-dsh-dev",
            "vision": vision.status(),
            "task": task,
            "consent_countdown_seconds": getattr(controller, "consent_countdown_seconds", None),
            "metrics": totals,
            "notice": control_overlay.notice_status(),
            "capture_policy": "explicit_full_window_only",
            "timing": timing,
            "cooperative": bool(status.get("enabled") and os.getenv("WINDOWS_MCP_COOPERATIVE") == "1"),
            "pointer_mode": os.getenv("WINDOWS_MCP_POINTER", "system"),
            "ui_busy": worker["busy"],
            "uia_worker": worker,
        }
        if not brief and task:
            # Preserve R9's sparse task counters. Every positive observation,
            # R10 diagnostic and distinct interval is retained. Zero totals
            # need not be serialized twice when the task also recorded zero.
            retain = {"calls", "batches", "images", "issues", "status_calls", "responses",
                      "request_utf8_bytes", "response_utf8_bytes", "image_bytes", "tool_ms",
                      "text_tokens_estimate", "guard_stops", "dispatched_unconfirmed", "faults",
                      "confirmed_rejections", "paste_preflight_stops", "excel_paste_rejected",
                      "excel_paste_prompts", "formula_bar", "formula_bar_rechecks",
                      "paste_selection_rechecks", "clipboard_preflight_rechecks", "paste_grid_settles"}
            task["metrics"] = {k: v for k, v in task["metrics"].items()
                               if v or k in retain or totals.get(k)}
        return _compact_status(report) if brief else report
