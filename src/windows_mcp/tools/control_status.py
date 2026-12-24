"""Human takeover and independent cross-process desktop queue status."""

import os

from mcp.types import ToolAnnotations

from windows_mcp.desktop.control import get_controller
from windows_mcp.infrastructure import activity
from windows_mcp.infrastructure.thread_affinity import uia_worker_status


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
    def control_status_tool(release: bool = False, start_task: bool = False, details: bool = False) -> dict:
        activity.status_requested(start_task)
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
        brief = activity.compact() and not details
        timing = focus_recovery.diagnostics(controller) if hasattr(controller, "shared_input_at") else {}
        if brief and len(timing.get("events", [])) > 3:
            timing["events_omitted"] = len(timing["events"]) - 3
            timing["events"] = timing["events"][-3:]
        return {
            **status,
            "build": "coop-3.15.8-r9",
            "vision": vision.status(),
            "task": activity.task_metrics(brief=brief),
            "consent_countdown_seconds": getattr(controller, "consent_countdown_seconds", None),
            "metrics": activity.metrics(brief=brief),
            "notice": control_overlay.notice_status(),
            "capture_policy": "explicit_full_window_only",
            "timing": timing,
            "cooperative": bool(status.get("enabled") and os.getenv("WINDOWS_MCP_COOPERATIVE") == "1"),
            "pointer_mode": os.getenv("WINDOWS_MCP_POINTER", "system"),
            "ui_busy": worker["busy"],
            "uia_worker": worker,
        }
