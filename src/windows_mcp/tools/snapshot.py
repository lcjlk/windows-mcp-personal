"""Snapshot and Screenshot tools — desktop state capture."""

import logging

from mcp.types import ToolAnnotations
from windows_mcp.desktop.utils import as_bool as _as_bool
from windows_mcp.desktop.utils import as_int_list as _as_int_list
from windows_mcp.infrastructure import with_analytics
from fastmcp import Context

from windows_mcp.tools._snapshot_helpers import (
    _as_region,
    capture_desktop_state,
    build_snapshot_response,
)
from windows_mcp.desktop.screenshot_file import save_screenshot

logger = logging.getLogger(__name__)

# Populated by register(); exposed for backward-compatible test imports.
state_tool = None
screenshot_tool = None


def register(mcp, *, get_desktop, get_analytics):
    global state_tool, screenshot_tool
    @mcp.tool(
        name='Snapshot',
        description="Inspect UI elements. For use_vision or save_path specify window=title or hwnd:number. Only complete application windows are permitted. Optional grid: width_reference_line and height_reference_line.",
        annotations=ToolAnnotations(
            title="Snapshot",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
        # A UI tree can pass 50,000 characters, where Claude Code saves a tool result
        # to a file instead of showing it. Element ids are only useful inline. 100,000
        # characters stays near Claude Code's default 25,000-token output cap.
        meta={"anthropic/maxResultSizeChars": 100_000},
    )
    @with_analytics(get_analytics(), "State-Tool", run_sync_in_thread=False)
    def _state_tool(
        use_vision: bool | str = False,
        use_dom: bool | str = False,
        use_annotation: bool | str = True,
        use_ui_tree: bool | str = True,
        width_reference_line: int | None = None,
        height_reference_line: int | None = None,
        display: list[int] | str | None = None,
        region: list[int] | str | None = None,
        save_path: str | None = None,
        window: str | None = None,
        ctx: Context = None,
    ):
        try:
            capture_result = capture_desktop_state(
                get_desktop(),
                use_vision=_as_bool(use_vision, "use_vision") or bool(save_path),
                use_dom=_as_bool(use_dom, "use_dom"),
                use_annotation=_as_bool(use_annotation, "use_annotation"),
                use_ui_tree=_as_bool(use_ui_tree, "use_ui_tree"),
                width_reference_line=width_reference_line,
                height_reference_line=height_reference_line,
                display=_as_int_list(display, "display"),
                region=_as_region(region),
                window=window,
                tool_name="Snapshot tool",
                preserve_native=bool(save_path),
            )
        except Exception as e:
            logger.warning(
                "Snapshot failed with display=%s region=%s use_vision=%s use_dom=%s",
                display,
                region,
                use_vision if 'use_vision' in locals() else None,
                use_dom if 'use_dom' in locals() else None,
                exc_info=True,
            )
            return [f'Error capturing desktop state: {str(e)}. Please try again.']

        saved_path = None
        if save_path:
            try:
                saved_path = save_screenshot(
                    capture_result.get("native_png") or capture_result["screenshot_bytes"], save_path
                )
            except (OSError, ValueError) as e:
                return [f"Error saving screenshot: {e}"]

        return build_snapshot_response(
            capture_result, include_ui_details=True, saved_path=saved_path
        )

    @mcp.tool(
        name='Screenshot',
        description="Capture only the entire specified application window. Use window=title or hwnd:number. No display, region, desktop, or overlays. Optional save_path saves PNG without overwriting. For opt-in external analysis ONLY when authorized, set vision_query and vision_title (exact full title) with window=hwnd:number. This sends the complete window and question to the configured provider and returns untrusted text only, without disk or image output.",
        annotations=ToolAnnotations(
            title="Screenshot",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=True,
        ),
    )
    @with_analytics(get_analytics(), "Screenshot-Tool")
    def _screenshot_tool(
        use_annotation: bool | str = False,
        width_reference_line: int | None = None,
        height_reference_line: int | None = None,
        display: list[int] | str | None = None,
        region: list[int] | str | None = None,
        save_path: str | None = None,
        window: str | None = None,
        vision_query: str | None = None,
        vision_title: str | None = None,
        ctx: Context = None,
    ):
        from windows_mcp.desktop.focus_recovery import observing
        if vision_query is not None or vision_title is not None:
            from windows_mcp.vision import observe
            if (region is not None or display is not None or save_path is not None
                    or width_reference_line or height_reference_line or _as_bool(use_annotation, "use_annotation")):
                return "[VISION_ERROR] 仅支持完整软件窗口，不可附加区域、标注或保存路径。"
            return observe(window, vision_title, vision_query)
        try:
            with observing():
                capture_result = capture_desktop_state(
                    get_desktop(),
                    use_vision=True,
                    use_dom=False,
                    use_annotation=_as_bool(use_annotation, "use_annotation"),
                    use_ui_tree=False,
                    width_reference_line=width_reference_line,
                    height_reference_line=height_reference_line,
                    display=_as_int_list(display, "display"),
                    region=_as_region(region),
                    window=window,
                    tool_name="Screenshot tool",
                    preserve_native=bool(save_path),
                )
        except Exception as e:
            logger.warning(
                "Screenshot failed with display=%s region=%s",
                display,
                region,
                exc_info=True,
            )
            return [f'Error capturing screenshot: {str(e)}. Please try again.']

        saved_path = None
        if save_path:
            try:
                saved_path = save_screenshot(
                    capture_result.get("native_png") or capture_result["screenshot_bytes"], save_path
                )
            except (OSError, ValueError) as e:
                return [f"Error saving screenshot: {e}"]

        return build_snapshot_response(
            capture_result,
            include_ui_details=False,
            saved_path=saved_path,
            ui_detail_note="UI Tree: Skipped for fast screenshot-only capture. Call Snapshot when you need interactive or scrollable elements.",
        )

    state_tool = _state_tool
    screenshot_tool = _screenshot_tool
