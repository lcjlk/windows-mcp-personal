"""Batch 工具：单次 MCP 调用按顺序执行多步桌面操作，兼顾极速、省额度与稳定性。

设计原则（个人私有增强模块，尽量零侵入上游代码）：
- 单次调用可顺序执行最多 100 步：
  基础动作：click / click_text / wait_text / click_idx / drag / move / type / paste / shortcut / scroll / wait / switch
  UIA 原生直调：invoke_text / expand_text / set_value（优先 1ms Pattern 直调，失败自动回落 click_text / paste）
  轻量流程控制：if_text / while_not_text（有界嵌套深度 2，循环上限 20，全程受 Esc 急停保护）
- 传入 `window`（如 `"设置"` 或 `"微信|Weixin"`）时：
  若未显式传 `expect_window` 则默认用 `window` 防误点；
  后置截图只绘制已绑定的完整软件窗口；
  单步文字定位也优先在该窗口 UIA 子树和矩形内查找，更快更稳。
- `click_text` 与 `wait_text` 采用“UIA 控件名优先 + Windows 自带离线中文 OCR 兜底”，
  抗窗口移动/缩放/弹窗改标题，大幅砍掉“截图→肉眼猜坐标→再点”的 LLM 往返。
- 全流程内置零开销物理 `Esc` 急停（GetAsyncKeyState）：执行途中按下 Esc 立即松开按键并中止，
  返回 `[ESC_ABORT]`；AI 自身发送 `esc` 快捷键时自动屏蔽 0.35s 避免误触发。
- `op` 同时兼容别名 `action`，减少 LLM 拼写失误导致的重试轮次。
- `expect_window` 支持单个字符串、`"a|b"` 或字符串数组（如 `["微信", "Weixin"]`），
  解决部分软件弹窗改标题导致的误拦截，同时失焦立即中止防误点。
- `paste` 专治微信等自绘输入控件 `clear=True` 失效或输入法吞字问题（自动保存并恢复原剪贴板）。
- `screenshot_after=True` 默认启用自适应 JPEG 内联压缩（`inline_max_bytes=8000`），
  稳稳卡在 Antigravity 宿主 ~10 KB 图片内联阈值以下，避免图被落盘而多跑一轮 `read_file`！
  传 `inline_max_bytes=0` 或 `image_format="png"` 可关闭自适应压缩获取原图。
- 返回精简元数据文本（不再输出冗长 Desktop/Window 占位信息），进一步节省 token。
"""

from __future__ import annotations

import ctypes
import io
import json
import logging
import math
import re
import time
from typing import Any

from fastmcp import Context
from fastmcp.utilities.types import Image
from mcp.types import ToolAnnotations
from PIL import Image as PILImage

from windows_mcp import uia
from windows_mcp.desktop import control_overlay, recipes as recipe_store
from windows_mcp.desktop import virtual_pointer as vp
from windows_mcp.desktop import excel_guard, excel_select, focus_recovery as focus, paste_verify
from windows_mcp.desktop.control import ControlBlocked, get_controller
from windows_mcp.desktop.screenshot_file import save_screenshot
from windows_mcp.desktop.window_access import input_warning, request_pointer, session_request
from windows_mcp.desktop.text_finder import (
    EscapeAbortedError,
    click_target,
    escape_guard,
    find_ocr_lines,
    find_text,
    uia_action_by_point,
    uia_action_by_text,
)
from windows_mcp.desktop.utils import as_bool as _as_bool
from windows_mcp.desktop.utils import as_int_list as _as_int_list
from windows_mcp.infrastructure import activity, with_analytics
from windows_mcp.tools._snapshot_helpers import (
    _as_region,
    _image_origin,
    capture_desktop_state,
)
from windows_mcp.tools.window_state import (
    capture_window_state_text,
    extract_window_section_text,
    find_matching_windows,
    get_cached_element,
    get_window_capture_region,
    resolve_window_hwnd,
)

logger = logging.getLogger(__name__)

_MAX_BATCH_STEPS = 100
_MAX_NESTED_STEPS = 30
_MAX_TOTAL_OPS = 120
_MAX_CONTROL_DEPTH = 2
_MAX_WHILE_ITERS = 20
_DEFAULT_WAIT_AFTER = 0.04
_MAX_WAIT_SECONDS = 10.0
# 按保守值 8000B 严格卡死硬上限（低于实测可内联样本 8552B），防止超限图被宿主落盘 offload
_DEFAULT_INLINE_MAX_BYTES = 8000


class _BatchYield(RuntimeError):
    """Encountered an intentional yield or ambiguity pause; preserve collected data."""


def _charge_op(ctx_cfg: dict[str, Any], count: int = 1) -> None:
    """共享总动作预算计数器，防止嵌套循环展开出海量动作。"""
    if not ctx_cfg:
        return
    used = int(ctx_cfg.get("ops_used", 0)) + count
    limit = int(ctx_cfg.get("ops_limit", _MAX_TOTAL_OPS))
    ctx_cfg["ops_used"] = used
    if used > limit:
        raise RuntimeError(f"超出单批次总动作预算上限 ({limit} 次)，已自动停止。")


def _check_binding(value):
    parts = _parse_expect_windows(value)
    if any(s.lower().startswith("hwnd:") for s in parts):
        if (len(parts) != 1 or not re.fullmatch(r"hwnd:[0-9]{1,10}", parts[0], re.I)
                or not 0 < int(parts[0][5:]) <= 0xffffffff):
            raise ValueError("窗口句柄须为单个有效十进制 hwnd:编号。")


_TEXT_OPS = {"click_text", "invoke_text", "expand_text", "wait_text", "if_text", "while_not_text"}
_TIMED_OPS = _TEXT_OPS | {"expect", "set_value", "ensure_window", "await_window", "await_parent"}
_POINTER_OPS = {"reviewed_pointer", "pointer_begin", "pointer_send", "pointer_end"}
_STEP_OPS = _TEXT_OPS | _POINTER_OPS | {
    "click", "click_idx", "move", "drag", "scroll", "shortcut", "type", "paste", "set_value",
    "switch", "ensure_window", "await_window", "await_parent", "await_focus", "await_excel",
    "expect", "read", "yield", "wait", "rename_item", "rename_sheet", "exit_chart", "select_cell",
}
_SHORTCUT_HELP = '{"op":"shortcut","shortcut":"enter"}'
_PASTE_HELP = '{"op":"paste","text":"…","expected_sheet":"Sheet1","expected_cell":"A1"}'
_INDEX_HELP = '{"op":"click_idx","index":5,"rev":2}'


def _missing_op_hint(step):
    # Never interpolate a user's unparsed values into repair instructions.
    if "key" in step or "shortcut" in step:
        return _SHORTCUT_HELP
    if "paste" in step or "text" in step:
        return _PASTE_HELP
    if "click_idx" in step or "index" in step:
        return _INDEX_HELP
    return '{"op":"wait","duration":0.2}'


def _check_step_fields(item, path, previous, depth):
    """Check static dispatch requirements for the whole batch, including nested branches."""
    op = item["op"]
    if op not in _STEP_OPS:
        hint = f"按键用 {_SHORTCUT_HELP}。" if op in {"key", "hotkey", "press"} else "请查看 Batch 支持的操作。"
        raise ValueError(f"{path} 不支持此 op。{hint}")
    if op in _POINTER_OPS and depth:
        raise ValueError(f"{path} 管理员指针操作仅支持独立请求。")
    if op in {"ensure_window", "switch", "await_window"}:
        name = item.get("name") or (item.get("window") if op != "await_window" else None)
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f'{path} {op} 需要 name，如 {{"op":"{op}","name":"窗口标题"}}。')
        if op == "await_window" and "|" in name:
            raise ValueError(f"{path} await_window 需要单个完整窗口标题或 hwnd:编号。")
    if op in _TEXT_OPS and (item.get("text") is None or not str(item["text"]).strip()):
        raise ValueError(f'{path} {op} 需要 text，如 {{"op":"{op}","text":"控件名"}}。')
    if op == "expect" and not any(str(item.get(k) or "").strip() for k in ("text", "absent")):
        raise ValueError(f"{path} expect 需要 text 或 absent。")
    if op in {"click_idx", "set_value"}:
        for field in ("index", "rev"):
            value = item.get(field)
            if value is None and (field == "rev" or op == "set_value"):
                continue
            if not re.fullmatch(r"[0-9]+", str(value).strip()):
                hint = f"参考 {_INDEX_HELP}。" if op == "click_idx" else ""
                raise ValueError(f"{path} {op} 需要非负整数 {field}。{hint}")
    if op == "set_value":
        if "value" not in item or (item.get("index") is None and item.get("loc") is None
                                   and not any(item.get(k) for k in ("name", "text", "target"))):
            raise ValueError(f"{path} set_value 需要 value 和 index、target、name、text 或 loc。")
    if op in {"click", "drag", "move", "type"} or (
            op in {"set_value", "paste", "scroll"} and item.get("loc") is not None):
        _parse_point(item.get("loc"), f"{path}.loc")
    if op == "drag" and item.get("from_loc") is not None:
        _parse_point(item["from_loc"], f"{path}.from_loc")
    if op in {"click", "click_idx", "click_text", "invoke_text"}:
        if str(item.get("button", "left")).lower() not in {"left", "right", "middle"}:
            raise ValueError(f"{path} button 仅支持 left、right、middle。")
        if not re.fullmatch(r"[0-3]", str(item.get("clicks", 1)).strip()):
            raise ValueError(f"{path} clicks 需要 0~3 的整数。")
    if op in _TIMED_OPS:
        _parse_wait(item.get("timeout"))
    if op == "while_not_text":
        _parse_wait(item.get("wait_between"))
        try:
            limit = int(item.get("max_iters", 8))
        except (ValueError, TypeError, OverflowError):
            limit = 0
        if not 1 <= limit <= _MAX_WHILE_ITERS:
            raise ValueError(f"{path} max_iters 必须在 1~{_MAX_WHILE_ITERS} 之间。")
    if op == "select_cell":
        excel_select.check_step(item)
    if op == "paste" and previous and previous["op"] == "select_cell":
        if any(previous[field] != item.get(field) for field in ("expected_sheet", "expected_cell")):
            raise ValueError(f"{path} paste 须与前一步 select_cell 的 expected_sheet 和 expected_cell 一致。")


def _parse_steps(
    value: list[dict[str, Any]] | str,
    *,
    allow_empty: bool = False,
    max_steps: int = _MAX_BATCH_STEPS,
    depth: int = 0,
    template: bool = False,
) -> list[dict[str, Any]]:
    parsed = json.loads(value) if isinstance(value, str) else value
    if not isinstance(parsed, list) or (not allow_empty and not parsed):
        raise ValueError("steps 必须是非空数组，每项为包含 'op'（或别名 'action'）的对象。")
    # A nested all-string group is shortcut shorthand. Validate every
    # key before the first dispatch. Mixed groups and bare text are invalid.
    flat = []
    for i, entry in enumerate(parsed):
        group = entry if isinstance(entry, list) else [entry]
        if not group:
            raise ValueError(f"steps[{i}] 为空组。")
        shorthand = isinstance(entry, list) and all(isinstance(k, str) for k in group)
        for j, item in enumerate(group):
            if shorthand:
                item = {"op": "shortcut", "shortcut": item}
            if not isinstance(item, dict):
                path = f"steps[{i}]" + (f"[{j}]" if isinstance(entry, list) else "")
                raise ValueError(path + ' 必须是操作对象，例如 {"op":"shortcut","shortcut":"ctrl+home"}。')
            flat.append((item, f"steps[{i}][{j}]" if isinstance(entry, list) else f"steps[{i}]"))
    parsed = flat
    if len(parsed) > max_steps:
        raise ValueError(f"steps 数量不能超过 {max_steps} 步，当前为 {len(parsed)} 步。")
    normalized: list[dict[str, Any]] = []
    for idx, (step, path) in enumerate(parsed):
        if not isinstance(step, dict):
            raise ValueError(f"第 {idx + 1} 步格式无效：必须是对象。")
        op_raw = step.get("op")
        if op_raw is None:
            op_raw = step.get("action")
        if not isinstance(op_raw, str) or not op_raw.strip():
            raise ValueError(f"{path} 缺少字符串 op 或 action。如 {_missing_op_hint(step)}。")
        item = dict(step)
        item["op"] = op_raw.strip().lower()
        _check_binding(item.get("window"))
        if item["op"] in {"ensure_window", "switch", "await_window"}:
            _check_binding(item.get("name"))
        if item["op"] == "rename_item":
            from windows_mcp.desktop import explorer_rename
            explorer_rename.validate(item)
        if item["op"] == "await_excel":
            if depth or idx != len(parsed) - 1 or not idx:
                raise ValueError("await_excel 只能作为显式打开操作后的批次末步。")
            excel_guard.workbook_name(item.get("name"))
            _parse_wait(item.get("timeout"), 8)
        if item["op"] == "exit_chart":
            if (not isinstance(item.get("expected_sheet"), str) or not item["expected_sheet"].strip()
                    or not isinstance(item.get("name"), str) or not item["name"].strip()
                    or item.keys() - {"op", "action", "expected_sheet", "name"}):
                raise ValueError("exit_chart 需要图表对象名 name 和返回的工作表 expected_sheet。")
        if item["op"] == "rename_sheet":
            excel_guard.check_sheet_names(item.get("expected_sheet"), item.get("name"))
            if item.keys() - {"op", "action", "expected_sheet", "name"}:
                raise ValueError("rename_sheet 只接受 expected_sheet 和 name。")
        if item["op"] == "type" and item.get("loc") is None:
            raise ValueError(f'{path} type 需要 loc=[x,y]。当前焦点用 {{"op":"paste","text":"…"}}。')
        if item["op"] == "shortcut":
            from windows_mcp.desktop.service import _shortcut_to_vks
            try:
                _shortcut_to_vks(str(item.get("shortcut", "")).strip())
            except ValueError:
                raise ValueError(f"{path} 快捷键无效。参考 {_SHORTCUT_HELP}。") from None
        if item["op"] == "await_focus":
            if not any(item.get(k) for k in ("class_name", "automation_id", "control_type", "name")):
                raise ValueError("await_focus 需要至少一个焦点目标条件。")
            _parse_wait(item.get("timeout"), 1.5)
        if item["op"] == "paste":
            _parse_wait(item.get("verify_timeout"), 1.5)
            if any(k in item for k in ("strict_formulas", "expected_before", "expected_results")):
                if item.get("loc") is not None:
                    raise ValueError("网格核验须使用 loc=null。")
                if "strict_formulas" in item:
                    item["strict_formulas"] = _as_bool(item["strict_formulas"], "strict_formulas")
                if "expected_before" in item and not isinstance(item["expected_before"], str):
                    raise ValueError("expected_before 需要原值字符串。")
                if "expected_results" in item:
                    values = item["expected_results"]
                    n = sum(len(line.split("\t")) for line in
                            paste_verify.normalized(str(item.get("text", ""))).removesuffix("\n").split("\n"))
                    if (not isinstance(values, list) or len(values) != n or
                            any(v is not None and not isinstance(v, str) for v in values)):
                        raise ValueError("expected_results 需逐格提供按行排列的字符串或 null。")
            if item.get("loc") is not None and (item.get("expected_sheet") or item.get("expected_cell")):
                raise ValueError("工作表粘贴必须使用 loc=null 和当前网格焦点。")
            for flag in ("require_verified", "clear", "press_enter"):
                if flag in item:
                    _as_bool(item[flag], flag)
            if item.get("text") is None or not str(item["text"]) or "\x00" in str(item["text"]):
                raise ValueError(f"{path} paste 需要非空、不含 NUL 的文本。参考 {_PASTE_HELP}。")
        for param in ("duration", "wait_after"):
            if param in item:
                _parse_wait(item[param])
        children = {"if_text": ("then", "else"), "while_not_text": ("steps",)}.get(item["op"], ())
        if children and depth >= _MAX_CONTROL_DEPTH:
            raise ValueError(f"steps[{idx}] 流程控制嵌套深度超过上限 {_MAX_CONTROL_DEPTH}。")
        if item["op"] == "while_not_text" and not item.get("steps"):
            raise ValueError(f"steps[{idx}].steps 不能为空。")
        for key in children:
            if item.get(key):
                try:
                    item[key] = _parse_steps(item[key], max_steps=_MAX_NESTED_STEPS, depth=depth+1,
                                             template=template)
                except ValueError as exc:
                    raise ValueError(f"steps[{idx}].{key}: {exc}") from exc
        if not template:
            _check_step_fields(item, path, normalized[-1] if normalized else None, depth)
        normalized.append(item)
    return normalized


def _parse_point(value: Any, name: str) -> tuple[int, int]:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{name} 必须是包含 2 个整数的 [x, y]。")
    x, y = value
    if any(isinstance(v, bool) or not isinstance(v, int) for v in (x, y)):
        raise ValueError(f"{name} 坐标必须是整数 [x, y]。")
    return x, y


def _parse_wait(value: Any, default: float = _DEFAULT_WAIT_AFTER) -> float:
    if value is None:
        return default
    if isinstance(value, bool):
        raise ValueError("wait_after / duration 必须是数字。")
    try:
        seconds = float(value)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("等待时间必须是数字。") from None
    if not math.isfinite(seconds) or seconds < 0 or seconds > _MAX_WAIT_SECONDS:
        raise ValueError(f"等待时间必须在 0 到 {_MAX_WAIT_SECONDS} 秒之间。")
    return seconds


def _parse_expect_windows(expect_window: str | list[str] | None) -> list[str]:
    if expect_window is None:
        return []
    if isinstance(expect_window, str):
        raw = expect_window.strip()
        if not raw:
            return []
        if raw.startswith("["):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if str(x).strip()]
            except json.JSONDecodeError:
                pass
        return [part.strip() for part in raw.split("|") if part.strip()]
    if isinstance(expect_window, list):
        return [str(x).strip() for x in expect_window if str(x).strip()]
    return [str(expect_window).strip()]


def _foreground_title() -> str:
    """读取当前前台窗口标题，用于 expect_window 安全校验。"""
    hwnd = ctypes.windll.user32.GetForegroundWindow()
    if not hwnd:
        return ""
    length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _check_expect_window(
    expect_window: str | list[str] | None, step_index: int
) -> str | None:
    """支持多个允许的窗口标题子串；只要命中任意一个即放行。"""
    patterns = _parse_expect_windows(expect_window)
    if not patterns:
        return None
    actual = _foreground_title()
    fg = int(ctypes.windll.user32.GetForegroundWindow() or 0)
    candidates = find_matching_windows("|".join(patterns))
    if len(candidates) > 1:
        return f"[WINDOW_AMBIGUOUS] 第 {step_index} 步前中止，请指定完整窗口标题。"
    if candidates:
        target = candidates[0]["hwnd"]
        if target == fg:
            return None
        return input_warning(target) or f"[FOCUS_CHANGED] 第 {step_index} 步前中止，前台 HWND 与目标不符。"
    return (
        f"第 {step_index} 步前中止：前台窗口已变为 {actual!r}，"
        f"不包含预期的 {patterns!r}。"
    )


def _fast_click(desktop: Any, owner: Any, step: dict[str, Any], wait_after: float, *, target=None) -> str:
    """低延迟点击实现：保留边界校验、移动对齐与控制权检查，支持自定义 wait_after。"""
    x, y = _parse_point(step.get("loc"), "loc")
    button = str(step.get("button", "left")).lower()
    clicks = int(step.get("clicks", 1))
    if button not in ("left", "right", "middle"):
        raise ValueError(f"无效 button: {button}")
    if clicks < 0 or clicks > 3:
        raise ValueError(f"clicks 必须在 0~3 之间: {clicks}")
    desktop._validate_screen_point(x, y)
    if vp.enabled():
        note = desktop.click((x, y), button, clicks, target=target)
        _sleep_interruptible(wait_after)
        return f"click({x},{y},{note})"
    if clicks == 0:
        owner.checkpoint_current()
        uia.SetCursorPos(x, y)
        uia.AbsoluteMouseEvent(0, x, y)
        owner.record_step_current()
        return f"hover({x},{y})"

    uia.AbsoluteMouseEvent(0, x, y)
    control_overlay.ripple(x, y)
    dbl_wait = uia.GetDoubleClickTime() / 2000.0
    for i in range(clicks):
        owner.checkpoint_current()
        pause = dbl_wait if i < clicks - 1 else wait_after
        if button == "left":
            uia.Click(x, y, waitTime=pause)
        elif button == "right":
            uia.RightClick(x, y, waitTime=pause)
        else:
            uia.MiddleClick(x, y, waitTime=pause)
        owner.record_step_current()
    return f"click({x},{y},{button}x{clicks})"


def _clipboard_seq() -> int:
    try:
        return int(ctypes.windll.user32.GetClipboardSequenceNumber())
    except Exception:
        return -1


def _fast_scroll(
    desktop: Any,
    owner: Any,
    *,
    loc: tuple[int, int] | None = None,
    scroll_type: str = "vertical",
    direction: str = "down",
    wheel_times: int = 3,
    interval: float = 0.04,
) -> str:
    """低延迟滚动封装：显式传 waitTime=0 避开上游 uia.WheelDown 每格 500ms 隐藏睡眠，保留逐格急停检查。"""
    st = (scroll_type or "vertical").strip().lower()
    dr = (direction or "down").strip().lower()
    n = max(1, min(30, int(wheel_times)))
    if vp.enabled():
        if loc:
            desktop._validate_screen_point(*loc)
        def checkpoint():
            escape_guard.check()
            owner.checkpoint_current()
        vp.scroll(loc, st, dr, n, checkpoint)
        owner.record_step_current()
        return f"scroll({st},{dr}x{n})"
    if loc is not None:
        desktop._validate_screen_point(*loc)
        uia.SetCursorPos(*loc)
        uia.AbsoluteMouseEvent(0, *loc)

    if st == "vertical":
        if dr not in ("up", "down"):
            raise ValueError(f"垂直滚动 direction 仅支持 'up'/'down'，收到 {direction!r}")
        fn = uia.WheelUp if dr == "up" else uia.WheelDown
        for _ in range(n):
            escape_guard.check()
            owner.checkpoint_current()
            fn(1, interval=max(0.01, interval), waitTime=0)
            owner.record_step_current()
        return f"scroll(vertical,{dr}x{n})"

    # 水平滚动走 Desktop.scroll 复用 Shift 键账本管理
    desktop.scroll(loc=None, type=st, direction=dr, wheel_times=n)
    return f"scroll({st},{dr}x{n})"


def _clipboard_before_write(guard):
    before = _clipboard_seq()
    deadline = time.monotonic() + .48
    for attempt in range(3):
        guard()
        prior = uia.GetClipboardSnapshot()
        if before < 0 or _clipboard_seq() != before:
            paste_verify.reject("剪贴板已变化，未粘贴")
        if prior is not None:
            return before, prior
        if attempt == 2 or time.monotonic() >= deadline:
            break
        activity.count("clipboard_busy_rechecks")
        _sleep_interruptible(.016 if not attempt else .035)
    paste_verify.reject("剪贴板仍被占用，未粘贴")


def _clipboard_ready(receipt, seq):
    """Wait only for a temporary reader of our own clipboard sequence."""
    deadline = time.monotonic() + .23
    waited = False
    while ctypes.windll.user32.GetOpenClipboardWindow():
        receipt.guard()
        if _clipboard_seq() != seq:
            paste_verify.reject("等待期间剪贴板发生变化，未粘贴")
        if time.monotonic() >= deadline:
            paste_verify.reject("派发前剪贴板仍被占用，未粘贴")
        activity.count("clipboard_preflight_rechecks")
        waited = True
        _sleep_interruptible(.008)
    if waited:
        receipt.guard(check_element=True, before_write=True)


def _restore_clipboard(seq, text, prior):
    try:
        if seq >= 0 and _clipboard_seq() == seq and uia.GetClipboardText() == text:
            if not uia.SetClipboardSnapshot(prior, expected_sequence=seq):
                activity.count("clipboard_restore_skipped")
    except Exception:
        activity.count("clipboard_restore_skipped")


def _paste_text(desktop: Any, owner: Any, step: dict[str, Any], wait_after: float, *, expected=None) -> str:
    """Paste once, verify before Enter, and restore only our own clipboard."""
    loc_raw = step.get("loc")
    text = str(step.get("text", ""))
    clear_all = _as_bool(step.get("clear", step.get("clear_all", False)), "clear")
    press_enter = _as_bool(step.get("press_enter", False), "press_enter")

    if loc_raw is not None:
        x, y = _parse_point(loc_raw, "loc")
        desktop._validate_screen_point(x, y)
        if vp.enabled():
            desktop.type(loc=(x, y), text=text, clear=clear_all, press_enter=press_enter)
            _sleep_interruptible(wait_after)
            return f"paste(UIA,len={len(text)})"
        uia.AbsoluteMouseEvent(0, x, y)
        uia.Click(x, y, waitTime=0.04)

    if not text or "\x00" in text:
        raise ValueError("paste 需要非空、不含 NUL 的文本。")
    timeout = _parse_wait(step.get("verify_timeout"), 1.5)
    required = _as_bool(step.get("require_verified", True), "require_verified") or press_enter
    receipt = paste_verify.Receipt.prepare(owner, text, clear_all, required, expected, step=step)
    excel_guard.guard_save_as(receipt.hwnd, text)
    if step.get("expected_sheet"):
        _sheet_context(receipt.hwnd, step["expected_sheet"], cell_id=step.get("expected_cell") or "A1")
    if step.get("expected_cell"):
        control = receipt.element
        if (control is None or control.ClassName != "XLSpreadsheetCell"
                or control.AutomationId != step["expected_cell"]):
            paste_verify.reject("粘贴起点不符，未写入")
    before, prior = _clipboard_before_write(receipt.guard)
    receipt.guard(check_element=True)
    if not uia.SetClipboardText(text, expected_sequence=before, transient=bool(receipt.grid_address)):
        paste_verify.reject("剪贴板写入失败")
    seq = _clipboard_seq()
    try:
        if clear_all:
            receipt.guard(check_element=True)
            desktop.shortcut("ctrl+a")
            _sleep_interruptible(.02)
            receipt.guard(check_element=True)
        if seq < 0 or _clipboard_seq() != seq or uia.GetClipboardText() != text:
            paste_verify.reject("剪贴板内容变化")
        receipt.guard(check_element=True, before_write=True)
        if _clipboard_seq() != seq:
            paste_verify.reject("派发前剪贴板已变化")
        if receipt.grid_address and vp.enabled():
            _clipboard_ready(receipt, seq)

            def preflight():
                # No waiting or UI navigation with Ctrl held.
                escape_guard.check()
                receipt.guard()
                if _clipboard_seq() != seq:
                    paste_verify.reject("派发前剪贴板变化")
                return not ctypes.windll.user32.GetOpenClipboardWindow()

            for attempt in range(3):
                if desktop.shortcut("ctrl+v", grid_preflight=preflight) is not False:
                    break
                # A reader raced the Ctrl-down event. V has never gone down,
                # Ctrl is now up. Revalidate the cell and sequence from scratch.
                if attempt == 2:
                    paste_verify.reject("派发前剪贴板仍被占用，未粘贴")
                activity.count("clipboard_preflight_rechecks")
                _clipboard_ready(receipt, seq)
                receipt.guard(check_element=True, before_write=True)
                if _clipboard_seq() != seq:
                    paste_verify.reject("派发前剪贴板已变化")
        else:
            desktop.shortcut("ctrl+v")
        receipt.allow_tool_wait = "verify_timeout" not in step and bool(receipt.grid_address)
        result = receipt.verify(_sleep_interruptible, timeout)
        if press_enter:
            escape_guard.check()
            receipt.guard(check_element=True)
            desktop.shortcut("enter")
    finally:
        _restore_clipboard(seq, text, prior)
    owner.record_step_current()
    # A verified readback is a stronger barrier than a blind delay.
    if "wait_after" in step or press_enter or not receipt.grid_address:
        _sleep_interruptible(wait_after)
    return f"paste({result},len={len(text)})"


def _sleep_interruptible(seconds: float) -> None:
    """支持物理 Esc 毫秒级打断的睡眠。"""
    if seconds <= 0:
        escape_guard.check()
        return
    deadline = time.monotonic() + seconds
    while True:
        escape_guard.check()
        get_controller().checkpoint_current()
        rem = deadline - time.monotonic()
        if rem <= 0:
            break
        time.sleep(min(0.025, rem))


def _fast_drag(desktop: Any, owner: Any, step: dict[str, Any], wait_after: float) -> str:
    """支持物理 Esc 急停的拖拽实现（补发真实 MOUSEEVENTF_MOVE，兼容 Win11 画图/WinUI）。"""
    if vp.enabled():
        raise vp.Unavailable("虚拟模式不支持拖拽")
    end_loc = _parse_point(step.get("loc"), "loc")
    from_raw = step.get("from_loc")
    from_loc = _parse_point(from_raw, "from_loc") if from_raw is not None else uia.GetCursorPos()
    desktop._validate_screen_point(*from_loc)
    desktop._validate_screen_point(*end_loc)
    duration = float(step.get("duration", 0.08))
    duration = max(0.0, min(10.0, duration))

    cx, cy = from_loc
    ex, ey = end_loc
    steps_n = max(2, min(120, max(1, round(duration / 0.01)))) if duration > 0 else max(
        2, min(40, max(abs(ex - cx), abs(ey - cy)) // 25)
    )
    interval = (duration / steps_n) if duration > 0 else 0.008

    escape_guard.check()
    owner.checkpoint_current()
    uia.AbsoluteMouseEvent(0, cx, cy)
    _sleep_interruptible(0.02)
    uia.PressMouse(cx, cy, waitTime=0.03)
    try:
        for i in range(1, steps_n + 1):
            escape_guard.check()
            owner.checkpoint_current()
            tx = cx + round((ex - cx) * i / steps_n)
            ty = cy + round((ey - cy) * i / steps_n)
            uia.SetCursorPos(tx, ty)
            uia.AbsoluteMouseEvent(0, tx, ty)
            owner.record_step_current()
            if interval > 0:
                _sleep_interruptible(interval)
    finally:
        # 无论正常结束还是被 Esc 急停，都保证立刻松开左键！
        uia.ReleaseMouse(waitTime=0.04)
    if wait_after > 0:
        _sleep_interruptible(wait_after)
    return f"drag({from_loc}->{end_loc})"


def _resolve_step_scope(
    step: dict[str, Any], ctx_cfg: dict[str, Any]
) -> tuple[str | None, int | None, list[int] | None]:
    """解析当前步骤生效的窗口名、HWND 与查找区域（步内字段优先于 Batch 级默认值）。"""
    step_window_raw = step.get("window")
    eff_window = str(step_window_raw).strip() if step_window_raw is not None and str(step_window_raw).strip() else ctx_cfg.get("default_window")
    region_raw = step.get("region")
    eff_region = _as_region(region_raw) if region_raw is not None else ctx_cfg.get("default_region")
    eff_hwnd: int | None = None
    if eff_window:
        try:
            eff_hwnd, _, _ = resolve_window_hwnd(eff_window)
            if region_raw is None and eff_region is None:
                eff_region = get_window_capture_region(eff_window)
        except Exception as exc:
            raise RuntimeError(f"无法绑定目标窗口 {eff_window!r}，拒绝回退前台。") from exc
    return eff_window, eff_hwnd, eff_region


def _bind_foreground(cfg, hwnd, name):
    cfg.pop("excel_ribbon", None)
    cfg.pop("key_chain", None)
    session = cfg.get("focus")
    if session:
        session.checkpoint()
    if int(ctypes.windll.user32.GetForegroundWindow() or 0) != hwnd or input_warning(hwnd):
        raise focus.StopFocus("[FOCUS_CHANGED] 新窗口不在前台或权限不符。")
    if session:
        session.pin(hwnd)
        session.last_input = session.owner.shared_input_at
        cfg.pop("lost_context", None)
    cfg["default_window"] = name
    if not cfg.get("explicit_expect"):
        cfg["expect_window"] = name


def _await_window(cfg, step):
    """Follow an explicitly named dialog, return or rename without activating anything."""
    session = cfg.get("focus")
    parent = step.get("op") == "await_parent"
    name = str(step.get("name") or "").strip()
    if parent:
        if session and session.target and not session.parent:
            # The native owner can become available after the dialog first appears.
            candidate = focus.dialog_owner(session.target[0])
            if candidate and candidate in cfg.get("window_history", ()):
                session.parent = candidate
        if not session or not session.parent:
            raise focus.StopFocus("[TARGET_CHANGED] 未记录可验证的同进程直接父窗口。")
        name = f"hwnd:{session.parent[0]}"
    if not session or not session.target or not name or "|" in name:
        raise focus.StopFocus("[TARGET_CHANGED] await_window 需要已绑定的虚拟指针批次和完整标题。")
    previous = session.target[0]
    history = cfg.setdefault("window_history", set())
    history.add(previous[:4])
    deadline = time.monotonic() + min(15, _parse_wait(step.get("timeout"), 3))
    last = None
    while time.monotonic() < deadline:
        session.checkpoint()
        by_handle = name.lower().startswith("hwnd:")
        matches = [w for w in find_matching_windows(name) if by_handle or w["title"] == name]
        fg = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        if len(matches) > 1 and (fg, *previous[1:4]) in history:
            # Save As may rename the already pinned window to a duplicate title.
            matches = [w for w in matches if w["hwnd"] == fg]
        if len(matches) > 1:
            raise focus.StopFocus(f"[WINDOW_AMBIGUOUS] 指定 hwnd:编号 {[w['hwnd'] for w in matches[:8]]}")
        if (matches and matches[0]["hwnd"] == fg
                and (not parent or not focus.gui.IsWindowVisible(previous[0]))):
            if parent and (not focus.gui.IsWindowEnabled(fg) or focus.gui.IsIconic(fg)):
                last = None
                time.sleep(.04)
                continue
            key = focus.window_key(fg)
            if parent and key[0][:4] != session.parent:
                raise focus.StopFocus("[TARGET_CHANGED] 原父窗口身份已变化。")
            if key[0][1:4] != previous[1:4]:
                raise focus.StopFocus("[TARGET_CHANGED] 跨进程请显式 switch。")
            if key == last and (by_handle or key[1] == name):
                if parent and cfg.get("explicit_expect"):
                    error = _check_expect_window(cfg["expect_window"], 0)
                    if error:
                        raise focus.StopFocus(error)
                _bind_foreground(cfg, fg, f"hwnd:{fg}")
                if parent and focus.gui.GetClassName(fg) == "XLMAIN":
                    # The native owner can return before Excel finishes
                    # transferring keyboard focus out of its dialog.
                    _sleep_interruptible(.075)
                    excel_guard.check_target(session, fg)
                if not parent and not session.parent and fg != previous[0]:
                    session.parent = focus.modal_predecessor(fg, previous)
                if parent:
                    activity.count("parent_returns")
                return f"{'await_parent' if parent else 'await_window'}({name!r})"
            last = key
        else:
            last = None
        time.sleep(.04)
    fg = int(ctypes.windll.user32.GetForegroundWindow() or 0)
    raise focus.StopFocus(f"[WINDOW_TIMEOUT] 预期窗口未就绪，前台 hwnd:{fg}，未重放快捷键。")


def _follow_closed_dialog(cfg):
    """Only follow a previously bound, explicit owner for trailing waits/observation."""
    session = cfg.get("focus")
    if (not session or not session.target or not session.parent or cfg.get("explicit_expect")
            or session.parent not in cfg.get("window_history", ())
            or focus.gui.IsWindowVisible(session.target[0][0])):
        return
    _await_window(cfg, {"op": "await_parent", "timeout": 1.5})
    cfg["returned_owner"] = session.target[0][0]


def _sheet_context(hwnd, expected, *, settle=0, cell_id="A1"):
    deadline = time.monotonic() + settle
    owner = get_controller()
    stamp = owner.shared_input_at
    while True:
        if owner.shared_input_at != stamp:
            raise focus.StopFocus("[FOCUS_CHANGED] 核对工作表期间出现用户输入。")
        try:
            return _assert_sheet(hwnd, expected, cell_id)
        except focus.StopFocus:
            if time.monotonic() >= deadline or focus.gui.GetForegroundWindow() != hwnd:
                raise
            activity.count("view_polls")
            _sleep_interruptible(.035)


def _assert_sheet(hwnd, expected, cell_id="A1"):
    """A title alone cannot distinguish a sheet from Backstage or another tab."""
    if not expected:
        return
    try:
        desk = focus.gui.FindWindowEx(hwnd, 0, "XLDESK", None)
        if (desk and focus.gui.IsWindowVisible(desk)
                and focus.gui.GetForegroundWindow() == hwnd and not input_warning(hwnd)):
            cell = excel_guard.grid_focus(hwnd, uia.GetFocusedControl(), cell_id, expected)
            if (cell and cell.ProcessId == focus.window_pid(hwnd)
                    and cell.ClassName == "XLSpreadsheetCell" and not cell.IsOffscreen):
                sheet = cell.GetParentControl().GetParentControl()
                if (sheet.AutomationId == expected and focus.gui.GetForegroundWindow() == hwnd
                        and focus.gui.IsWindowVisible(desk)):
                    return
    except Exception:
        pass
    raise focus.StopFocus("[VIEW_MISMATCH] 无法确认目标工作表和网格焦点，操作已拦截。")


def _menu_closed(session, pinned):
    hwnd = pinned[0][0]
    for _ in range(2):
        _sleep_interruptible(.018)
        if (session.last_input != session.owner.shared_input_at
                or focus.gui.GetForegroundWindow() != hwnd or focus.window_key(hwnd) != pinned
                or input_warning(hwnd)):
            return False
    return True


def _before_step(cfg, step, idx):
    cfg.pop("menu", None)
    session = cfg.get("focus")
    expected = cfg.get("expect_window")
    if session:
        session.checkpoint()
    if step["op"] in ("switch", "ensure_window", "await_window", "await_parent", "await_excel"):
        if session:
            session.wait_shared(step["op"])
        return
    if session:
        patterns = _parse_expect_windows(expected)
        pinned = session.target if isinstance(session.target, tuple) else None
        if pinned and patterns == [f"hwnd:{pinned[0][0]}"] and focus.gui.IsWindow(pinned[0][0]):
            hwnd = pinned[0][0]
        elif patterns:
            found = find_matching_windows("|".join(patterns))
            if len(found) > 1:
                raise focus.StopFocus(f"[WINDOW_AMBIGUOUS] 请指定 hwnd:编号 {[w['hwnd'] for w in found[:8]]}")
            if not found:
                raise focus.StopFocus("[TARGET_CHANGED] 无法唯一确认原窗口。")
            hwnd = found[0]["hwnd"]
        elif session.target:
            hwnd = session.target[0][0]
        else:
            hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        if not hwnd:
            raise focus.StopFocus("[TARGET_CHANGED] 无可用前台窗口。")
        shortcut = step.get("shortcut", "") if step["op"] == "shortcut" else ""
        original_resumes = session.resumes
        fg = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        if ((shortcut or step["op"] == "wait") and pinned and hwnd == pinned[0][0] and not cfg.get("explicit_expect")
                and cfg.get("key_chain") == hwnd and not step.get("window")
                and "+" not in shortcut
                and focus.owned_menu(fg, pinned)):
            session.wait_shared(step["op"])
            if session.last_input != session.owner.shared_input_at or session.resumes != original_resumes:
                raise focus.StopFocus("[POPUP_FOCUS] 菜单交互已中断，未继续发送快捷键。")
            if focus.owned_menu(fg, pinned) and focus.gui.GetForegroundWindow() == fg:
                cfg["menu"] = fg
                return
            # A closing ribbon popup can disappear between the two read-only
            # checks. Only a passive wait or Escape can follow it back, never
            # a key tip, Enter or an action on a new popup.
            if (step["op"] != "wait" and shortcut.lower() != "esc") or not _menu_closed(session, pinned):
                raise focus.StopFocus("[POPUP_FOCUS] 菜单已变化，未继续发送快捷键。")
        session.before(hwnd, step["op"])
        if isinstance(session, focus.Session):
            if session.resumes != original_resumes or session.last_input != session.owner.shared_input_at:
                cfg["lost_context"] = True
                cfg.pop("key_chain", None)
            session.last_input = session.owner.shared_input_at
            if shortcut and cfg.get("lost_context") and focus.unsafe_continuation(shortcut):
                activity.count("context_stops")
                raise focus.StopFocus("[CONTEXT_LOST] 焦点恢复后菜单或选区不确定，未输入。")
        # HWND has already been resolved and checked against the live process.
        # Keep the final foreground check without repeating the same enumeration.
        if patterns == [f"hwnd:{hwnd}"] and int(ctypes.windll.user32.GetForegroundWindow() or 0) == hwnd:
            return
    error = _check_expect_window(expected, idx)
    if error:
        raise focus.StopFocus(error)


def _exit_chart(desktop, step, cfg):
    """Explicitly leave only the selected, named chart. Never dismiss edits."""
    session = cfg.get("focus")
    if not session or not session.target or not cfg.get("default_window") or cfg.get("lost_context"):
        raise focus.StopFocus("[CONTEXT_LOST] 需要连续绑定的 Excel 窗口。")
    hwnd, pid = session.target[0][:2]
    if focus.gui.GetClassName(hwnd) != "XLMAIN":
        raise focus.StopFocus("[TARGET_CHANGED] 目标不是 Excel。")
    expected = step["expected_sheet"]
    deadline = time.monotonic() + .45
    while True:
        excel_guard.check_target(session, hwnd)
        ctrl = uia.GetFocusedControl()
        if ctrl and ctrl.ProcessId == pid and ctrl.IsEnabled and not ctrl.IsOffscreen:
            if ctrl.ClassName == "XLSpreadsheetCell":
                _sheet_context(hwnd, expected)
                excel_guard.check_target(session, hwnd)
                return "exit_chart(already_grid)"
            if ctrl.ControlTypeName == "ImageControl" and ctrl.Name == step["name"]:
                break
        if time.monotonic() >= deadline:
            raise focus.StopFocus("[CONTEXT_LOST] 未确认指定图表或目标网格，未发送按键。")
        _sleep_interruptible(.035)
    vp.check_buttons()
    current = uia.GetFocusedControl()
    if (not current or not uia.ControlsAreSame(ctrl, current) or current.ProcessId != pid
            or current.ControlTypeName != "ImageControl" or current.Name != step["name"]
            or current.IsOffscreen or not current.IsEnabled):
        raise focus.StopFocus("[CONTEXT_LOST] 图表焦点变化，未发送按键。")
    excel_guard.check_target(session, hwnd)
    escape_guard.mark_ai_esc(.35)
    desktop.shortcut("esc")
    escape_guard.flush_after_ai_esc()
    try:
        _sheet_context(hwnd, expected, settle=.18)
    except focus.StopFocus as exc:
        if "[VIEW_MISMATCH]" not in str(exc):
            raise
        # A ribbon animation and UIA may finish in either order. Only accept a
        # stable native grid pane. Never reissue our Escape or repeat a write.
        previous_pane = False
        for _ in range(16):
            excel_guard.check_target(session, hwnd)
            pane = excel_guard.grid_pane(hwnd, pid)
            if pane and previous_pane:
                vp.check_buttons()
                excel_guard.check_target(session, hwnd)
                activity.count("chart_grid_navigation")
                desktop.shortcut("ctrl+home")
                _sheet_context(hwnd, expected, settle=.85)
                activity.count("chart_grid_returns")
                break
            if not pane:
                cell = uia.GetFocusedControl()
                if cell and cell.ClassName == "XLSpreadsheetCell":
                    _sheet_context(hwnd, expected)
                    break
                if cell and cell.ControlTypeName == "EditControl":
                    raise
            previous_pane = pane
            _sleep_interruptible(.04)
        else:
            raise focus.StopFocus("[VIEW_MISMATCH] 退出图表后未确认工作表窗格，未继续导航。") from exc
    excel_guard.check_target(session, hwnd)
    return "exit_chart(verified=grid)"


def _rename_sheet(desktop, owner, step, cfg, depth):
    """Excel exposes the tab editor as an opaque pane. Verify the committed
    sheet at the original grid anchor instead of treating Ctrl+V as success.
    """
    session = cfg.get("focus")
    if not session or not session.target or not cfg.get("default_window"):
        raise focus.StopFocus("[TARGET_CHANGED] rename_sheet 需要绑定 Excel 窗口及虚拟指针。")
    hwnd = session.target[0][0]
    original = session.target[0][:4]
    old, name = step["expected_sheet"], step["name"]
    excel_guard.check_sheet_names(old, name)
    _sheet_context(hwnd, old, settle=.45)
    start = paste_verify.address(uia.GetFocusedControl())
    if (focus.gui.GetClassName(hwnd) != "XLMAIN" or not start
            or start[:2] != (original[1], old)):
        raise focus.StopFocus("[VIEW_MISMATCH] 工作表原名或起点不符。")
    stamp = owner.shared_input_at

    def guard():
        excel_guard.check_target(session, hwnd)
        if owner.shared_input_at != stamp or session.target[0][:4] != original:
            raise focus.StopFocus("[CONTEXT_LOST] 改名期间用户操作或窗口身份变化。")

    guard()
    for key in ("alt", "h", "o", "r"):
        command = {"op": "shortcut", "shortcut": key}
        _before_step(cfg, command, 0)
        if owner.shared_input_at != stamp:
            raise focus.StopFocus("[CONTEXT_LOST] 改名期间用户操作。")
        _run_step(desktop, owner, command, ctx_cfg=cfg, depth=depth)
    cfg.pop("excel_ribbon", None)
    cfg.pop("key_chain", None)
    deadline = time.monotonic() + .6
    while True:
        guard()
        editor = excel_guard.tab_editor(hwnd)
        if editor:
            break
        if time.monotonic() >= deadline:
            raise focus.StopFocus("[CONTEXT_LOST] 无法确认表名编辑框，未写入。")
        _sleep_interruptible(.025)

    def in_editor():
        guard()
        if excel_guard.tab_editor(hwnd) != editor:
            raise focus.StopFocus("[CONTEXT_LOST] 工作表编辑框已变化，未继续。")

    before, prior = _clipboard_before_write(in_editor)
    in_editor()
    if not uia.SetClipboardText(name, expected_sequence=before):
        paste_verify.reject("剪贴板写入失败")
    seq = _clipboard_seq()
    try:
        if seq < 0 or uia.GetClipboardText() != name:
            paste_verify.reject("剪贴板内容变化")
        in_editor()
        if _clipboard_seq() != seq:
            paste_verify.reject("派发前剪贴板变化")
        desktop.shortcut("ctrl+v")
        _sleep_interruptible(.06)
        in_editor()
        desktop.shortcut("enter")
        deadline = time.monotonic() + 1.2
        while True:
            guard()
            try:
                after = paste_verify.address(uia.GetFocusedControl())
            except (OSError, AttributeError, ctypes.COMError):
                after = None
            if after == (original[1], name, start[2]):
                guard()
                activity.count("sheet_renames")
                return "rename_sheet(verified=sheet)"
            if time.monotonic() >= deadline:
                paste_verify.reject("改名已派发但未确认新表名及原单元格")
            _sleep_interruptible(.035)
    finally:
        _restore_clipboard(seq, name, prior)


def _run_nested_steps(
    desktop: Any,
    owner: Any,
    steps: list[dict[str, Any]],
    ctx_cfg: dict[str, Any],
    depth: int,
    label: str,
) -> list[str]:
    """执行 if_text / while_not_text 内部的子步骤，全程受 Esc 急停与 expect_window 约束。"""
    results: list[str] = []
    for s_idx, sub in enumerate(steps, start=1):
        escape_guard.check()
        owner.checkpoint_current()
        _before_step(ctx_cfg, sub, s_idx)
        activity.nested(sub["op"])
        summary = _run_step(desktop, owner, sub, ctx_cfg=ctx_cfg, depth=depth + 1)
        results.append(summary)
    return results


def _run_step(
    desktop: Any,
    owner: Any,
    step: dict[str, Any],
    *,
    ctx_cfg: dict[str, Any] | None = None,
    depth: int = 0,
) -> str:
    cfg = ctx_cfg if ctx_cfg is not None else {}
    op = step["op"]
    wait_after = _parse_wait(step.get("wait_after"), _DEFAULT_WAIT_AFTER)
    escape_guard.check()
    _charge_op(cfg, 1)
    if op != "wait":
        cfg.pop("verified_cell", None)
    if op in {"click", "click_idx", "click_text", "invoke_text", "expand_text", "set_value",
              "paste", "select_cell", "rename_item", "rename_sheet", "exit_chart", "type",
              "shortcut", "scroll", "drag", "move"}:
        excel_guard.guard_recovery_dialog()
    if op not in {"wait", "paste"}:
        cfg.pop("cell_anchor", None)

    if op not in ("wait", "shortcut"):
        cfg.pop("excel_ribbon", None)
        cfg.pop("key_chain", None)
    if op == "exit_chart":
        return _exit_chart(desktop, step, cfg)
    if op == "rename_sheet":
        return _rename_sheet(desktop, owner, step, cfg, depth)
    if op == "await_excel":
        if "excel_pids" not in cfg or not cfg.get("focus"):
            raise focus.StopFocus("[TARGET_CHANGED] 缺少独立实例预检。")
        hwnd, pid = excel_guard.await_instance(
            cfg["focus"], step["name"], cfg["excel_pids"], cfg["excel_input"],
            _parse_wait(step.get("timeout"), 8),
        )
        _bind_foreground(cfg, hwnd, f"hwnd:{hwnd}")
        activity.count("excel_instances")
        return f"await_excel(hwnd:{hwnd},pid={pid})"
    if op in ("await_window", "await_parent"):
        return _await_window(cfg, step)

    if op in {"click", "click_idx", "click_text", "invoke_text", "expand_text", "set_value",
              "paste", "select_cell", "rename_item", "type", "shortcut", "scroll", "drag", "move"}:
        if vp.enabled():
            vp.check_buttons()
        fg = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        bound = step.get("window") or cfg.get("default_window")
        verified = cfg.get("focus") and cfg["focus"].target and cfg["focus"].target[0][0] == fg
        if cfg.get("menu"):
            if fg != cfg["menu"] or not focus.owned_menu(fg, cfg["focus"].target):
                raise focus.StopFocus("[POPUP_FOCUS] 菜单退出，未继续发送快捷键。")
            dest = fg
        else:
            dest = fg if not bound or (verified and bound == f"hwnd:{fg}") else resolve_window_hwnd(bound)[0]
        warning = input_warning(dest)
        if warning or not fg or fg != dest:
            raise _BatchYield(warning or "[FOCUS_CHANGED] 目标窗口未在前台，未派发输入。")

    if op == "select_cell":
        session = cfg.get("focus")
        if not session or not session.target or not bound or cfg.get("menu"):
            raise focus.StopFocus("[CONTEXT_LOST] select_cell 需要虚拟模式和唯一 window。")
        result = excel_select.select(session, dest, step)
        cfg["cell_anchor"] = (dest, step["expected_sheet"], step["expected_cell"])
        owner.record_step_current()
        return result

    if op == "ensure_window":
        name = str(step.get("name") or step.get("window") or "").strip()
        if not name:
            raise ValueError("ensure_window 操作缺少 'name' 字段。")
        allow_launch = _as_bool(step.get("launch", True), "launch")
        timeout = _parse_wait(step.get("timeout"), 4.0)
        matches = find_matching_windows(name)
        if len(matches) > 1:
            cands = [{"hwnd": m["hwnd"], "title": m["title"]} for m in matches[:6]]
            raise _BatchYield(f"ensure_window({name!r}) 匹配到 {len(matches)} 个窗口存在歧义: {cands}")
        if len(matches) == 1:
            target_hwnd = matches[0]["hwnd"]
            target_title = matches[0]["title"]
            warning = input_warning(target_hwnd)
            if warning:
                raise _BatchYield(warning)
            owner.checkpoint_current()
            if cfg.get("focus"):
                cfg["focus"].switch_to(target_hwnd, target_title, op)
            elif name.lower().startswith("hwnd:"):
                focus.activate(target_hwnd)
            else:
                if matches[0].get("iconic"):
                    ctypes.windll.user32.ShowWindow(ctypes.c_void_p(int(target_hwnd)), 9)
                desktop.app(mode="switch", name=target_title)
            deadline = time.monotonic() + min(1.0, timeout)
            while time.monotonic() < deadline:
                escape_guard.check()
                if int(ctypes.windll.user32.GetForegroundWindow() or 0) == target_hwnd:
                    break
                time.sleep(0.025)
            if int(ctypes.windll.user32.GetForegroundWindow() or 0) != target_hwnd:
                raise _BatchYield("[FOCUS_CHANGED] 未能激活指定窗口。")
            owner.record_step_current()
            _bind_foreground(cfg, target_hwnd, f"hwnd:{target_hwnd}" if cfg.get("focus") else name)
            return f"ensure_window(switch:{target_title!r})"
        if not allow_launch or name.lower().startswith("hwnd:"):
            raise RuntimeError(f"ensure_window 未找到窗口 {name!r} (launch=False)。")
        owner.checkpoint_current()
        desktop.app(mode="launch", name=name)
        deadline = time.monotonic() + max(0.5, timeout)
        while time.monotonic() < deadline:
            escape_guard.check()
            found = find_matching_windows(name)
            if len(found) > 1:
                raise _BatchYield("[WINDOW_AMBIGUOUS] 启动后发现多个候选。")
            if found:
                warning = input_warning(found[0]["hwnd"])
                if warning:
                    raise _BatchYield(warning)
                if int(ctypes.windll.user32.GetForegroundWindow() or 0) != found[0]["hwnd"]:
                    _sleep_interruptible(0.08)
                    continue
                owner.record_step_current()
                _bind_foreground(cfg, found[0]["hwnd"], name)
                return f"ensure_window(launch:{found[0]['title']!r})"
            time.sleep(0.08)
        raise RuntimeError(f"ensure_window 启动 {name!r} 后在 {timeout:.1f}s 内未检测到窗口。")

    if op == "await_focus":
        # Read-only barrier for ribbon transitions and pane changes. Never
        # send keys to force the requested element to appear.
        session = cfg.get("focus")
        if not session or not session.target:
            raise focus.StopFocus("[TARGET_CHANGED] await_focus 需要已绑定窗口。")
        target = session.target[0]
        deadline = time.monotonic() + _parse_wait(step.get("timeout"), 1.5)
        fields = {"class_name": "ClassName", "automation_id": "AutomationId",
                  "control_type": "ControlTypeName", "name": "Name"}
        while True:
            session.checkpoint()
            if (focus.gui.GetForegroundWindow() != target[0] or focus.window_stamp(target[0]) != target[:4]
                    or session.last_input != owner.shared_input_at):
                raise focus.StopFocus("[FOCUS_CHANGED] 焦点等待中窗口或用户输入变化。")
            try:
                ctrl = uia.GetFocusedControl()
                if step.get("class_name") == "XLSpreadsheetCell":
                    ctrl = excel_guard.grid_focus(target[0], ctrl, step.get("automation_id", "A1"))
                matched = (ctrl and ctrl.ProcessId == target[1] and ctrl.IsEnabled and not ctrl.IsOffscreen
                           and all(getattr(ctrl, attr) == step[k] for k, attr in fields.items() if step.get(k)))
            except (OSError, AttributeError, ctypes.COMError):
                matched = False
            if (matched and focus.gui.GetForegroundWindow() == target[0]
                    and session.last_input == owner.shared_input_at):
                cfg.pop("lost_context", None)
                return "await_focus(ok)"
            if time.monotonic() >= deadline:
                raise focus.StopFocus("[CONTEXT_LOST] 焦点未就绪，未派发后续输入。")
            _sleep_interruptible(.035)

    if op == "expect":
        query = str(step.get("text", "")).strip()
        absent = str(step.get("absent", "")).strip()
        if not query and not absent:
            raise ValueError("expect 操作至少需要 'text' 或 'absent' 字段。")
        mode = str(step.get("mode", "auto"))
        exact = _as_bool(step.get("exact", False), "exact")
        timeout = _parse_wait(step.get("timeout"), 3.0)
        _, eff_hwnd, eff_region = _resolve_step_scope(step, cfg)
        deadline = time.monotonic() + timeout
        while True:
            escape_guard.check()
            ok = True
            reason = ""
            if query:
                hit = find_text(query, hwnd=eff_hwnd, region=eff_region, mode=mode, exact=exact, timeout=0.0)
                if not hit:
                    ok = False
                    reason = f"未出现 {query!r}"
            if ok and absent:
                ahit = find_text(absent, hwnd=eff_hwnd, region=eff_region, mode=mode, exact=exact, timeout=0.0)
                if ahit:
                    ok = False
                    reason = f"仍存在 {absent!r}"
            if ok:
                return f"expect(ok:{query or '!'+absent})"
            if time.monotonic() >= deadline:
                raise RuntimeError(f"expect 断言超时 ({timeout:.1f}s): {reason}")
            end_sleep = min(deadline, time.monotonic() + 0.08)
            while time.monotonic() < end_sleep:
                escape_guard.check()
                time.sleep(0.025)

    if op == "read":
        key = str(step.get("as") or step.get("name") or "data").strip()
        section = step.get("section")
        until = step.get("until")
        scroll_if_missing = _as_bool(step.get("scroll_if_missing", False), "scroll_if_missing")
        max_scrolls = max(0, min(10, int(step.get("max_scrolls", 4))))
        max_lines = max(5, min(120, int(step.get("max_lines", 40))))
        read_window, eff_hwnd, eff_region = _resolve_step_scope(step, cfg)
        if eff_hwnd is None:
            eff_hwnd, _, _ = resolve_window_hwnd(None)

        lines: list[str] = []
        source = "uia"
        for attempt in range(max_scrolls + 1):
            escape_guard.check()
            lines = extract_window_section_text(
                eff_hwnd,
                section=str(section) if section else None,
                until=str(until) if until else None,
                region=eff_region if step.get("region") is not None else None,
            )
            if not lines:
                # UIA 树为空/无匹配章节时自动退回 OCR 行读取
                ocr_rows = find_ocr_lines(hwnd=eff_hwnd, region=eff_region) if read_window else []
                sec_low = str(section or "").strip().lower()
                until_low = str(until or "").strip().lower()
                collecting = not sec_low
                tmp_lines: list[str] = []
                for row in ocr_rows:
                    txt = row["text"]
                    low = txt.lower()
                    if not collecting:
                        if sec_low in low:
                            collecting = True
                        else:
                            continue
                    elif until_low and until_low in low and tmp_lines:
                        break
                    tmp_lines.append(txt)
                if tmp_lines:
                    lines = tmp_lines
                    source = "ocr"
            if lines or not scroll_if_missing or attempt >= max_scrolls:
                break
            _fast_scroll(desktop, owner, direction="down", wheel_times=4, interval=0.04)
            _sleep_interruptible(0.06)

        collected = cfg.setdefault("collected", {})
        collected[key] = {"source": source, "lines": lines[:max_lines], "truncated": len(lines) > max_lines}
        return f"read({key!r},{source},{len(lines)} lines)"

    if op == "yield":
        reason = str(step.get("reason") or "主动暂停等待主模型决策").strip()
        raise _BatchYield(reason)

    if op == "click":
        res = _fast_click(desktop, owner, step, wait_after)
        return res

    if op == "click_idx":
        raw_idx = step.get("index")
        if raw_idx is None or isinstance(raw_idx, bool):
            raise ValueError("click_idx 操作缺少整数 'index' 字段。")
        idx = int(raw_idx)
        rev_raw = step.get("rev")
        rev_val = int(rev_raw) if rev_raw is not None and not isinstance(rev_raw, bool) else None
        optional = _as_bool(step.get("optional", False), "optional")
        # Cached coordinates are independently revalidated by runtime ID. There is
        # no text/OCR search here, so enumerating every popup region is redundant.
        eff_window = str(step.get("window") or "").strip() or cfg.get("default_window")
        el = get_cached_element(idx, window=eff_window, rev=rev_val)
        if not el:
            if optional:
                return f"click_idx(#{idx}): skipped(not cached/stale)"
            raise RuntimeError(f"未找到有效缓存控件 [#{idx}]（rev={rev_val} 可能已过期），请先刷新 WindowState。")
        dx = int(step.get("dx", 0))
        dy = int(step.get("dy", 0))
        point = (el["x"] + dx, el["y"] + dy)
        if vp.enabled():
            point = vp.locate_cached(el, dx, dy)
        click_step = {
            "loc": list(point),
            "button": step.get("button", "left"),
            "clicks": step.get("clicks", 1),
        }
        _fast_click(desktop, owner, click_step, wait_after, target=el)
        if activity.compact():
            if point != (el["x"] + dx, el["y"] + dy):
                return f"#{idx} 已重定位 {point}"
            return f"click_idx(#{idx})"
        return f"click_idx(#{idx} {el.get('name', '')!r}@{point[0]},{point[1]})"

    if op == "click_text":
        query = str(step.get("text", "")).strip()
        if not query:
            raise ValueError("click_text 操作缺少 'text' 字段。")
        mode = str(step.get("mode", "auto"))
        exact = _as_bool(step.get("exact", False), "exact")
        index = None if vp.enabled() and "index" not in step else int(step.get("index", 0))
        timeout = _parse_wait(step.get("timeout"), 2.0)
        optional = _as_bool(step.get("optional", False), "optional")
        _, eff_hwnd, eff_region = _resolve_step_scope(step, cfg)
        hit = find_text(
            query,
            hwnd=eff_hwnd,
            region=eff_region,
            mode=mode,
            exact=exact,
            index=index,
            timeout=timeout,
        )
        if not hit:
            if optional:
                return f"click_text({query!r}): skipped(not found)"
            raise RuntimeError(f"未找到文字 {query!r} (mode={mode}, timeout={timeout:.1f}s)")
        dx = int(step.get("dx", 0))
        dy = int(step.get("dy", 0))
        click_step = {
            "loc": [hit["x"] + dx, hit["y"] + dy],
            "button": step.get("button", "left"),
            "clicks": step.get("clicks", 1),
        }
        _fast_click(desktop, owner, click_step, wait_after, target=click_target(hit))
        return f"click_text({query!r}@{hit['x']+dx},{hit['y']+dy},{hit['source']})"

    if op == "invoke_text":
        query = str(step.get("text", "")).strip()
        if not query:
            raise ValueError("invoke_text 操作缺少 'text' 字段。")
        exact = _as_bool(step.get("exact", False), "exact")
        index = None if vp.enabled() and "index" not in step else int(step.get("index", 0))
        fallback_click = _as_bool(step.get("fallback_click", True), "fallback_click")
        optional = _as_bool(step.get("optional", False), "optional")
        mode = str(step.get("mode", "auto"))
        timeout = _parse_wait(step.get("timeout"), 1.5 if fallback_click else 0.0)
        _, eff_hwnd, eff_region = _resolve_step_scope(step, cfg)
        hit = uia_action_by_text(
            query, action="invoke", hwnd=eff_hwnd, region=eff_region, exact=exact, index=index
        )
        if hit:
            owner.record_step_current()
            if wait_after > 0:
                _sleep_interruptible(wait_after)
            return f"invoke_text({query!r},{hit['source']})"
        if fallback_click:
            fhit = find_text(
                query,
                hwnd=eff_hwnd,
                region=eff_region,
                mode=mode,
                exact=exact,
                index=index,
                timeout=timeout,
            )
            if fhit:
                dx = int(step.get("dx", 0))
                dy = int(step.get("dy", 0))
                _fast_click(
                    desktop,
                    owner,
                    {
                        "loc": [fhit["x"] + dx, fhit["y"] + dy],
                        "button": step.get("button", "left"),
                        "clicks": step.get("clicks", 1),
                    },
                    wait_after,
                    target=click_target(fhit),
                )
                return f"invoke_text({query!r}->click@{fhit['x']+dx},{fhit['y']+dy},{fhit['source']})"
        if optional:
            return f"invoke_text({query!r}): skipped(not found)"
        raise RuntimeError(f"invoke_text 未命中控件 {query!r}。")

    if op == "expand_text":
        query = str(step.get("text", "")).strip()
        if not query:
            raise ValueError("expand_text 操作缺少 'text' 字段。")
        collapse_flag = _as_bool(step.get("collapse", False), "collapse")
        state = str(step.get("state", "collapse" if collapse_flag else "expand")).strip().lower()
        if state not in ("expand", "collapse"):
            raise ValueError(f"expand_text 的 state 仅支持 'expand'/'collapse'，收到 {state!r}")
        exact = _as_bool(step.get("exact", False), "exact")
        index = int(step.get("index", 0))
        fallback_click = _as_bool(step.get("fallback_click", True), "fallback_click")
        optional = _as_bool(step.get("optional", False), "optional")
        mode = str(step.get("mode", "auto"))
        timeout = _parse_wait(step.get("timeout"), 1.5 if fallback_click else 0.0)
        _, eff_hwnd, eff_region = _resolve_step_scope(step, cfg)
        hit = uia_action_by_text(
            query, action=state, hwnd=eff_hwnd, region=eff_region, exact=exact, index=index
        )
        if hit:
            owner.record_step_current()
            if wait_after > 0:
                _sleep_interruptible(wait_after)
            return f"expand_text({query!r},uia_{state})"
        if fallback_click:
            fhit = find_text(
                query,
                hwnd=eff_hwnd,
                region=eff_region,
                mode=mode,
                exact=exact,
                index=index,
                timeout=timeout,
            )
            if fhit:
                _fast_click(
                    desktop, owner, {"loc": [fhit["x"], fhit["y"]], "button": "left", "clicks": 1}, wait_after
                )
                return f"expand_text({query!r}->click@{fhit['x']},{fhit['y']},{fhit['source']})"
        if optional:
            return f"expand_text({query!r}): skipped(not found)"
        raise RuntimeError(f"expand_text 未命中控件 {query!r}。")

    if op == "set_value":
        if "value" not in step:
            raise ValueError("set_value 操作缺少 'value' 字段。")
        val = "" if step["value"] is None else str(step["value"])
        fallback_paste = _as_bool(step.get("fallback_paste", True), "fallback_paste") and not vp.enabled()
        press_enter = _as_bool(step.get("press_enter", False), "press_enter")
        clear_on_paste = _as_bool(step.get("clear", True), "clear")
        exact = _as_bool(step.get("exact", False), "exact")
        optional = _as_bool(step.get("optional", False), "optional")
        mode = str(step.get("mode", "auto"))
        timeout = _parse_wait(step.get("timeout"), 1.5 if fallback_paste else 0.0)
        eff_window, eff_hwnd, eff_region = _resolve_step_scope(step, cfg)

        def _safe_press_enter() -> None:
            if not press_enter:
                return
            escape_guard.check()
            err = _check_expect_window(cfg.get("expect_window"), 0)
            if err:
                raise RuntimeError(f"set_value 后拒绝盲发 Enter：{err}")
            desktop.shortcut("enter")

        # 定位方式 1：按 WindowState 缓存的 [#index]
        raw_idx = step.get("index")
        rev_raw = step.get("rev")
        rev_val = int(rev_raw) if rev_raw is not None and not isinstance(rev_raw, bool) else None
        target_text = str(step.get("target") or step.get("name") or step.get("text") or "").strip()
        loc_raw = step.get("loc")

        if raw_idx is not None and not isinstance(raw_idx, bool) and not target_text:
            idx = int(raw_idx)
            el = get_cached_element(idx, window=eff_window, rev=rev_val)
            if not el:
                if optional:
                    return f"set_value(#{idx}): skipped(not cached/stale)"
                raise RuntimeError(f"未找到有效缓存控件 [#{idx}]（rev={rev_val} 可能已过期），请先刷新 WindowState。")
            pt_x, pt_y = int(el["x"]), int(el["y"])
            if vp.enabled():
                pt_x, pt_y = vp.locate_cached(el)
                vp.mark(pt_x, pt_y)
            hit = uia_action_by_point(pt_x, pt_y, action="set_value", value=val)
            if hit:
                _safe_press_enter()
                owner.record_step_current()
                if wait_after > 0:
                    _sleep_interruptible(wait_after)
                return f"set_value(#{idx},uia,len={len(val)}{',enter' if press_enter else ''})"
            if fallback_paste:
                _paste_text(
                    desktop,
                    owner,
                    {"loc": [pt_x, pt_y], "text": val, "clear": clear_on_paste, "press_enter": press_enter},
                    wait_after,
                )
                return f"set_value(#{idx}->paste,len={len(val)}{',enter' if press_enter else ''})"
            if optional:
                return f"set_value(#{idx}): skipped(no ValuePattern)"
            raise RuntimeError(f"控件 [#{idx}] 不支持 ValuePattern。")

        # 定位方式 2：按文字名称
        if target_text:
            text_idx = int(step.get("match_index", step.get("index", 0)))
            hit = uia_action_by_text(
                target_text,
                action="set_value",
                value=val,
                hwnd=eff_hwnd,
                region=eff_region,
                exact=exact,
                index=text_idx,
            )
            if hit:
                _safe_press_enter()
                owner.record_step_current()
                if wait_after > 0:
                    _sleep_interruptible(wait_after)
                return f"set_value({target_text!r},uia,len={len(val)}{',enter' if press_enter else ''})"
            if fallback_paste:
                fhit = find_text(
                    target_text,
                    hwnd=eff_hwnd,
                    region=eff_region,
                    mode=mode,
                    exact=exact,
                    index=text_idx,
                    timeout=timeout,
                )
                if fhit:
                    _paste_text(
                        desktop,
                        owner,
                        {
                            "loc": [fhit["x"], fhit["y"]],
                            "text": val,
                            "clear": clear_on_paste,
                            "press_enter": press_enter,
                        },
                        wait_after,
                    )
                    return f"set_value({target_text!r}->paste@{fhit['x']},{fhit['y']},len={len(val)}{',enter' if press_enter else ''})"
            if optional:
                return f"set_value({target_text!r}): skipped(not found)"
            raise RuntimeError(f"set_value 未找到可写控件 {target_text!r}。")

        # 定位方式 3：按坐标 loc
        if loc_raw is not None:
            px, py = _parse_point(loc_raw, "loc")
            if vp.enabled():
                vp.mark(px, py)
            hit = uia_action_by_point(px, py, action="set_value", value=val)
            if hit:
                _safe_press_enter()
                owner.record_step_current()
                if wait_after > 0:
                    _sleep_interruptible(wait_after)
                return f"set_value(({px},{py}),uia,len={len(val)}{',enter' if press_enter else ''})"
            if fallback_paste:
                _paste_text(
                    desktop,
                    owner,
                    {"loc": [px, py], "text": val, "clear": clear_on_paste, "press_enter": press_enter},
                    wait_after,
                )
                return f"set_value(({px},{py})->paste,len={len(val)}{',enter' if press_enter else ''})"
            if optional:
                return f"set_value(({px},{py})): skipped(no ValuePattern)"
            raise RuntimeError(f"坐标 ({px},{py}) 控件不支持 ValuePattern。")

        raise ValueError("set_value 必须提供 'index'、'target'/'name'/'text' 或 'loc' 之一。")

    if op == "if_text":
        if depth >= _MAX_CONTROL_DEPTH:
            raise ValueError(f"流程控制嵌套深度超过上限 {_MAX_CONTROL_DEPTH}。")
        query = str(step.get("text", "")).strip()
        if not query:
            raise ValueError("if_text 操作缺少 'text' 字段。")
        mode = str(step.get("mode", "auto"))
        exact = _as_bool(step.get("exact", False), "exact")
        timeout = _parse_wait(step.get("timeout"), 0.0)
        then_raw = step.get("then", [])
        else_raw = step.get("else", [])
        then_steps = _parse_steps(then_raw, allow_empty=True, max_steps=_MAX_NESTED_STEPS) if then_raw else []
        else_steps = _parse_steps(else_raw, allow_empty=True, max_steps=_MAX_NESTED_STEPS) if else_raw else []
        _, eff_hwnd, eff_region = _resolve_step_scope(step, cfg)
        hit = find_text(query, hwnd=eff_hwnd, region=eff_region, mode=mode, exact=exact, timeout=timeout)
        branch_name = "then" if hit else "else"
        chosen = then_steps if hit else else_steps
        sub_logs = _run_nested_steps(desktop, owner, chosen, cfg, depth, f"if_text({branch_name})")
        if not sub_logs:
            return f"if_text({query!r}->{branch_name}: empty)"
        return f"if_text({query!r}->{branch_name}[{'; '.join(sub_logs)}])"

    if op == "while_not_text":
        if depth >= _MAX_CONTROL_DEPTH:
            raise ValueError(f"流程控制嵌套深度超过上限 {_MAX_CONTROL_DEPTH}。")
        query = str(step.get("text", "")).strip()
        if not query:
            raise ValueError("while_not_text 操作缺少 'text' 字段。")
        body_raw = step.get("steps")
        body_steps = _parse_steps(body_raw, allow_empty=False, max_steps=_MAX_NESTED_STEPS)
        max_iters = int(step.get("max_iters", 8))
        if max_iters < 1 or max_iters > _MAX_WHILE_ITERS:
            raise ValueError(f"while_not_text 的 max_iters 必须在 1~{_MAX_WHILE_ITERS} 之间。")
        mode = str(step.get("mode", "auto"))
        exact = _as_bool(step.get("exact", False), "exact")
        check_first = _as_bool(step.get("check_first", True), "check_first")
        optional = _as_bool(step.get("optional", False), "optional")
        wait_between = _parse_wait(step.get("wait_between"), 0.08)
        safe_margin_bottom = max(0, int(step.get("safe_margin_bottom", 0)))
        margin_scroll_wheels = max(1, min(10, int(step.get("margin_scroll_wheels", 3))))
        _, eff_hwnd, eff_region = _resolve_step_scope(step, cfg)

        def _maybe_margin_scroll(hit_item: dict[str, Any]) -> str:
            if safe_margin_bottom <= 0:
                return ""
            bottom_edge = eff_region[3] if eff_region else uia.GetVirtualScreenRect()[3]
            if int(hit_item["y"]) > bottom_edge - safe_margin_bottom:
                _fast_scroll(
                    desktop,
                    owner,
                    scroll_type="vertical",
                    direction="down",
                    wheel_times=margin_scroll_wheels,
                    interval=0.04,
                )
                _sleep_interruptible(0.05)
                return f",margin_scroll({margin_scroll_wheels})"
            return ""

        for i in range(1, max_iters + 1):
            escape_guard.check()
            if check_first or i > 1:
                hit = find_text(query, hwnd=eff_hwnd, region=eff_region, mode=mode, exact=exact, timeout=0.0)
                if hit:
                    extra = _maybe_margin_scroll(hit)
                    return f"while_not_text({query!r}: found@{hit['x']},{hit['y']} after {i-1} iters{extra})"
            _run_nested_steps(desktop, owner, body_steps, cfg, depth, f"while_not_text#{i}")
            if wait_between > 0:
                _sleep_interruptible(wait_between)

        # 循环结束后再复检一次，避免最后一步恰好把目标翻出来却误报超时
        hit = find_text(query, hwnd=eff_hwnd, region=eff_region, mode=mode, exact=exact, timeout=0.0)
        if hit:
            extra = _maybe_margin_scroll(hit)
            return f"while_not_text({query!r}: found@{hit['x']},{hit['y']} after {max_iters} iters{extra})"
        if optional:
            return f"while_not_text({query!r}): not found after {max_iters} iters (optional)"
        raise RuntimeError(f"while_not_text({query!r}) 达最大轮数 {max_iters} 仍未出现。")

    if op == "wait_text":
        query = str(step.get("text", "")).strip()
        if not query:
            raise ValueError("wait_text 操作缺少 'text' 字段。")
        mode = str(step.get("mode", "auto"))
        exact = _as_bool(step.get("exact", False), "exact")
        timeout = _parse_wait(step.get("timeout"), 3.0)
        optional = _as_bool(step.get("optional", False), "optional")
        _, eff_hwnd, eff_region = _resolve_step_scope(step, cfg)
        hit = find_text(query, hwnd=eff_hwnd, region=eff_region, mode=mode, exact=exact, timeout=timeout)
        if not hit:
            if optional:
                return f"wait_text({query!r}): skipped(timeout)"
            raise RuntimeError(f"等待文字 {query!r} 超时 ({timeout:.1f}s)")
        return f"wait_text({query!r}@{hit['x']},{hit['y']},{hit['source']})"

    if op in ("paste", "rename_item"):
        anchor = cfg.pop("cell_anchor", None)
        if anchor and anchor != (dest, step.get("expected_sheet"), step.get("expected_cell")):
            raise focus.StopFocus("[CONTEXT_LOST] paste 步骤须与 select_cell 的窗口、表名及地址一致。")
        if cfg.get("focus") and owner.shared_input_at != cfg["focus"].last_input:
            raise focus.StopFocus("[FOCUS_CHANGED] 粘贴前检测到用户输入，未写入。")
        if cfg.get("lost_context") and step.get("loc") is None and not (
                step.get("expected_sheet") and step.get("expected_cell")):
            raise focus.StopFocus("[CONTEXT_LOST] 未粘贴。先核对焦点，Excel 的 paste 步内须同时指定 expected_sheet、expected_cell。")
        if op == "rename_item":
            from windows_mcp.desktop import explorer_rename
            if not cfg.get("focus") or not bound or cfg.get("lost_context") or cfg.get("menu"):
                raise focus.StopFocus("[CONTEXT_LOST] 重命名需要连续绑定的资源管理器窗口。")
            return explorer_rename.rename_item(desktop, owner, step, expected=dest, wait_after=wait_after)
        result = _paste_text(desktop, owner, step, wait_after, expected=dest)
        if (step.get("expected_sheet") and step.get("expected_cell") and not step.get("press_enter")
                and result.startswith("paste(verified=grid:")):
            cfg["verified_cell"] = (dest, step["expected_sheet"], step["expected_cell"])
        return result

    if op == "drag":
        return _fast_drag(desktop, owner, step, wait_after)

    if op == "move":
        loc = _parse_point(step.get("loc"), "loc")
        owner.checkpoint_current()
        desktop._validate_screen_point(*loc)
        if vp.enabled():
            vp.mark(*loc)
        else:
            uia.SetCursorPos(*loc)
            uia.AbsoluteMouseEvent(0, *loc)
        owner.record_step_current()
        if wait_after > 0:
            _sleep_interruptible(wait_after)
        return f"move({loc})"

    if op == "type":
        loc = _parse_point(step.get("loc"), "loc")
        text = str(step.get("text", ""))
        clear = _as_bool(step.get("clear", False), "clear")
        press_enter = _as_bool(step.get("press_enter", False), "press_enter")
        caret_position = str(step.get("caret_position", "idle"))
        desktop.type(
            loc=loc,
            text=text,
            caret_position=caret_position,
            clear=clear,
            press_enter=press_enter,
        )
        if wait_after > 0:
            _sleep_interruptible(wait_after)
        return f"type({loc},len={len(text)})"

    if op == "shortcut":
        shortcut = str(step.get("shortcut", "")).strip()
        if not shortcut:
            raise ValueError("shortcut 操作缺少 'shortcut' 字段。")
        # 避免 AI 自己发的 Esc 被急停器误判为用户按下 Esc
        is_esc = "esc" in [part.strip().lower() for part in shortcut.split("+")]
        if is_esc:
            escape_guard.mark_ai_esc(0.35)
        if cfg.get("focus") and (fg != focus.gui.GetForegroundWindow()
                                 or owner.shared_input_at != cfg["focus"].last_input):
            raise focus.StopFocus("[FOCUS_CHANGED] 派发前焦点或用户输入发生变化。")
        key = shortcut.lower()
        session = cfg.get("focus")
        if session and not cfg.get("menu") and key in ("alt", "ctrl+g", "f5"):
            if focus.gui.GetClassName(fg) == "XLMAIN":
                if key == "alt":
                    if cfg.get("starts_excel_sequence") and excel_guard.on_ribbon_tab(session, fg):
                        # A selected ribbon tab swallows the first Alt. Leave
                        # only the verified tab, never a menu, edit or dialog.
                        excel_guard.check_target(session, fg)
                        escape_guard.mark_ai_esc(.35)
                        desktop.shortcut("esc")
                        escape_guard.flush_after_ai_esc()
                        _sleep_interruptible(.08)
                        excel_guard.check_target(session, fg)
                        child = excel_guard.focused_child(fg)
                        if not child or focus.gui.GetClassName(child) != "EXCEL7":
                            raise focus.StopFocus("[CONTEXT_LOST] 功能区仍占焦点，未继续。")
                        activity.count("ribbon_resets")
                    cfg["excel_ribbon"] = fg
                else:
                    excel_guard.require_grid_for_goto(session, fg)
        if key != "alt" and cfg.get("excel_ribbon"):
            if key in ("esc", "enter") or "+" in key:
                cfg.pop("excel_ribbon", None)
            elif not cfg.get("menu") and len(key) == 1:
                excel_guard.require_ribbon(session, cfg["excel_ribbon"])
        if session and (fg != focus.gui.GetForegroundWindow()
                        or owner.shared_input_at != session.last_input):
            raise focus.StopFocus("[FOCUS_CHANGED] 检查后焦点或用户输入变化。")
        desktop.shortcut(shortcut)
        if cfg.get("menu"):
            activity.count("menu_steps")
        if cfg.get("focus") and (shortcut.lower().split("+")[0] == "alt" or cfg.get("key_chain")):
            cfg["key_chain"] = cfg["focus"].target[0][0]
        if shortcut.lower() in ("alt", "esc", "ctrl+home"):
            cfg.pop("lost_context", None)
        if "wait_after" not in step and shortcut.lower() in ("up", "down", "left", "right", "home", "end"):
            wait_after = .008 if not cfg.get("menu") else wait_after
        if is_esc:
            escape_guard.flush_after_ai_esc()
            if cfg.get("menu") and "wait_after" not in step:
                # Let Win32 restore the ribbon owner before the next key.
                wait_after = .09
        if wait_after > 0:
            _sleep_interruptible(wait_after)
        return f"shortcut({shortcut})"

    if op == "scroll":
        loc_raw = step.get("loc")
        loc = _parse_point(loc_raw, "loc") if loc_raw is not None else None
        scroll_type = str(step.get("type", "vertical"))
        direction = str(step.get("direction", "down"))
        wheel_times = int(step.get("wheel_times", 3))
        res = _fast_scroll(
            desktop,
            owner,
            loc=loc,
            scroll_type=scroll_type,
            direction=direction,
            wheel_times=wheel_times,
        )
        if wait_after > 0:
            _sleep_interruptible(wait_after)
        return res

    if op == "wait":
        duration = _parse_wait(step.get("duration"), 0.2)
        owner.checkpoint_current()
        session = cfg.get("focus")
        if session and isinstance(session, focus.Session):
            # A press halfway through a long wait must start the shared
            # budget now, even if this is the last step of the batch.
            end = time.monotonic() + duration
            while (remaining := end - time.monotonic()) > 0:
                _sleep_interruptible(min(.04, remaining))
                if owner.shared_input_at != session.last_input:
                    if session.target and not cfg.get("menu"):
                        session.before(session.target[0][0], "wait")
                    else:
                        session.wait_shared("wait")
                    cfg["lost_context"] = True
                    cfg.pop("key_chain", None)
                    session.last_input = owner.shared_input_at
        else:
            _sleep_interruptible(duration)
        owner.record_step_current()
        return f"wait({duration:.2f}s)"

    if op == "switch":
        name = str(step.get("name") or step.get("window") or "").strip()
        if not name:
            raise ValueError("switch 操作缺少 'name' 字段。")
        owner.checkpoint_current()
        switch_hwnd, switch_title, _ = resolve_window_hwnd(name)
        warning = input_warning(switch_hwnd)
        if warning:
            raise _BatchYield(warning)
        if cfg.get("focus"):
            cfg["focus"].switch_to(switch_hwnd, switch_title, op)
        elif name.lower().startswith("hwnd:"):
            focus.activate(switch_hwnd)
        else:
            desktop.app(mode="switch", name=name)
        # 轮询确认目标窗口进入前台（最多 0.5s），切完立刻进入下一步
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            escape_guard.check()
            if int(ctypes.windll.user32.GetForegroundWindow() or 0) == switch_hwnd:
                break
            time.sleep(0.02)
        if int(ctypes.windll.user32.GetForegroundWindow() or 0) != switch_hwnd:
            raise _BatchYield("[FOCUS_CHANGED] 未能激活指定窗口。")
        owner.record_step_current()
        if "wait_after" not in step and cfg.get("focus") and name.lower().startswith("hwnd:"):
            # Handle-bound activation was verified by switch_to and Win32.
            # Allow one frame, then bind the same foreground identity again.
            wait_after = .016
        if wait_after > 0:
            _sleep_interruptible(wait_after)
        _bind_foreground(cfg, switch_hwnd, f"hwnd:{switch_hwnd}" if cfg.get("focus") else name)
        return f"switch({name})"

    raise ValueError(
        f"不支持的操作类型 op={op!r}，可选: ensure_window/expect/read/yield/click/click_idx/click_text/"
        "wait_text/invoke_text/expand_text/set_value/if_text/while_not_text/drag/move/type/paste/shortcut/scroll/wait/switch。"
    )


def _encode_jpeg_with_target(
    rgb_img: PILImage.Image, quality: int
) -> bytes:
    buf = io.BytesIO()
    rgb_img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def _encode_image_bytes(
    png_bytes: bytes,
    *,
    image_format: str = "jpeg",
    jpeg_quality: int = 75,
    max_width: int | None = None,
    inline_max_bytes: int = _DEFAULT_INLINE_MAX_BYTES,
) -> tuple[bytes, str, float, tuple[int, int]]:
    """压缩截图；当 inline_max_bytes > 0 且为 jpeg 时，自适应控制在宿主内联阈值以内。"""
    fmt = (image_format or "jpeg").strip().lower()
    if fmt == "jpg":
        fmt = "jpeg"
    if fmt not in ("jpeg", "png"):
        raise ValueError(f"image_format 仅支持 'jpeg' 或 'png'，收到 {image_format!r}")

    with PILImage.open(io.BytesIO(png_bytes)) as src:
        orig_w, orig_h = src.size
        # 如果原图 PNG 本身已低于宿主内联阈值，直接返回 1:1 无损 PNG（更清晰且不反膨胀）
        if inline_max_bytes > 0 and len(png_bytes) <= inline_max_bytes and (
            max_width is None or max_width <= 0 or orig_w <= max_width
        ):
            return png_bytes, "png", 1.0, (orig_w, orig_h)
        img = src
        if max_width is not None and max_width > 0 and orig_w > max_width:
            scale = max_width / orig_w
            img = src.resize((max_width, max(1, round(orig_h * scale))), PILImage.Resampling.LANCZOS)

        if fmt == "png":
            if inline_max_bytes > 0 and len(png_bytes) <= inline_max_bytes and img.size == src.size:
                return png_bytes, "png", 1.0, img.size
            if img.size == src.size:
                return png_bytes, "png", 1.0, img.size
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            out_scale = orig_w / img.size[0]
            return buf.getvalue(), "png", round(out_scale, 6), img.size

        rgb = img.convert("RGB") if img.mode != "RGB" else img
        q = max(25, min(95, int(jpeg_quality)))
        data = _encode_jpeg_with_target(rgb, q)

        # 自适应压到 inline_max_bytes 硬上限以内，限制编码尝试次数，绝不静默返回超额大图
        if inline_max_bytes > 0 and len(data) > inline_max_bytes:
            found = False
            # 第一阶段：先尝试不缩小仅适度降画质
            for try_q in (60, 46, 34):
                if try_q >= q:
                    continue
                cand = _encode_jpeg_with_target(rgb, try_q)
                if len(cand) <= inline_max_bytes:
                    data = cand
                    found = True
                    break
            if not found:
                # 第二阶段：逐档缩小并配合中等画质（有限尝试次数控制延迟）
                cur_w = rgb.size[0]
                best_rgb = rgb
                best_data = data
                for ratio, try_q in (
                    (0.75, 48),
                    (0.58, 42),
                    (0.45, 38),
                    (0.35, 34),
                    (0.26, 30),
                    (0.20, 26),
                    (0.15, 22),
                    (0.11, 20),
                ):
                    new_w = max(120, round(cur_w * ratio))
                    new_h = max(1, round(rgb.size[1] * (new_w / rgb.size[0])))
                    resized = rgb.resize((new_w, new_h), PILImage.Resampling.LANCZOS)
                    cand = _encode_jpeg_with_target(resized, try_q)
                    best_rgb = resized
                    best_data = cand
                    if len(cand) <= inline_max_bytes:
                        found = True
                        break
                rgb = best_rgb
                data = best_data

        final_w, final_h = rgb.size
        # 防止锐边纯色 UI 图转 JPEG 后反而比原 PNG 更大
        if len(data) > len(png_bytes):
            return png_bytes, "png", 1.0, (orig_w, orig_h)
        coord_factor = round(orig_w / final_w, 6) if final_w != orig_w else 1.0
        return data, "jpeg", coord_factor, (final_w, final_h)


def _brief_details(steps, summaries):
    # Only omit acknowledgments that repeat caller-supplied inputs.
    simple = {"click", "move", "drag", "type", "paste", "scroll", "wait", "shortcut", "click_idx"}
    lines = []
    receipts = []
    for step, line in zip(steps, summaries, strict=True):
        if step["op"] == "paste" and (m := re.fullmatch(
                r"(\d+)\. paste\(verified=(grid:\d+(?:,formula_(?:presence|exact):\d+)*(?:,bar)?(?:,linked)?),len=\d+\)", line)):
            receipts.append((len(lines), m[1], "verified=" + m[2]))
        elif step["op"] == "switch" and (m := re.fullmatch(r"(\d+)\. (switch\(hwnd:\d+\))", line)):
            receipts.append((len(lines), m[1], m[2]))
        elif (step["op"] in simple and not any(flag in line.lower() for flag in
                ("skipped", "warning", "verified=", "已重定位", ". failed(", ". yield:", "[", "unverified"))):
            continue
        lines.append(line)
    if len(receipts) > 3:
        groups = {}
        for pos, number, quality in receipts:
            groups.setdefault(quality, []).append((pos, number))
        for quality, group in groups.items():
            if len(group) < 2:
                continue
            first, last = group[0][1], group[-1][1]
            stride = int(group[1][1]) - int(first)
            if len(group) >= 5 and stride > 0 and all(
                    int(n) == int(first) + i * stride for i, (_, n) in enumerate(group)):
                indices = f"{first}-{last}" + (f"/{stride}" if stride > 1 else "")
            else:
                indices = ",".join(n for _, n in group)
            lines[group[0][0]] = f"#{indices} {quality} ×{len(group)}"
            for pos, _ in group[1:]:
                lines[pos] = ""
    return [line for line in lines if line]


def register(mcp, *, get_desktop, get_analytics):
    @mcp.tool(
        name="Batch",
        description='Run ordered desktop steps in one call. Bind the title, check state changes, and stop immediately on [ESC_ABORT]. Elevated pointer requests require explicit human approval. window, steps=[{"op":"click","loc":[x,y]}], return_state=True, wait_settled=True, WindowState, click_idx, click_text, wait_text, type(loc,text), paste, shortcut, move, drag, scroll, switch, ensure_window, expect, read, yield, invoke_text, expand_text, set_value, if_text, while_not_text, save_recipe, recipe, recipe_vars, recipe_action. Esc. reviewed_pointer, pointer_begin(hwnd), pointer_send(hwnd,points), pointer_end.',
        annotations=ToolAnnotations(
            title="Batch",
            readOnlyHint=False,
            destructiveHint=True,
            idempotentHint=False,
            openWorldHint=False,
        ),
    )
    @with_analytics(get_analytics(), "Batch-Tool", run_sync_in_thread=False)
    def batch_tool(
        steps: list[Any] | str | None = None,
        expect_window: str | list[str] | None = None,
        window: str | None = None,
        stop_on_error: bool | str = True,
        return_state: bool | str = False,
        state_query: str | None = None,
        state_max_nodes: int = 240,
        wait_settled: bool | str = False,
        settle_timeout: float = 1.5,
        screenshot_after: bool | str = False,
        expected_sheet: str | None = None,
        region: list[int] | str | None = None,
        display: list[int] | str | None = None,
        save_path: str | None = None,
        image_format: str = "jpeg",
        jpeg_quality: int = 75,
        max_width: int | None = None,
        inline_max_bytes: int = _DEFAULT_INLINE_MAX_BYTES,
        recipe: str | None = None,
        recipe_vars: dict[str, Any] | str | None = None,
        save_recipe: str | None = None,
        recipe_description: str | None = None,
        recipe_action: str | None = None,
        return_to_client: bool | str = True,
        details: bool = False,
        ctx: Context = None,
    ):
        # 轻量配方管理模式（list / get / delete）
        if recipe_action:
            ract = recipe_action.strip().lower()
            if ract == "list":
                items = recipe_store.list_recipes()
                if not items:
                    return f"当前没有已保存的配方（目录: {recipe_store.get_recipe_dir()}）。"
                lines = [f"配方列表 ({len(items)} 项, 目录: {recipe_store.get_recipe_dir()}):"]
                for it in items:
                    lines.append(
                        f"- {it['name']} v{it['version']} ({it['steps']} 步, window={it['window']!r}, "
                        f"ok={it['success_count']}, fail={it['fail_count']}) {it['description']}"
                    )
                return "\n".join(lines)
            if ract == "get":
                if not recipe:
                    raise ValueError("recipe_action='get' 需要传入 recipe 名称。")
                return json.dumps(recipe_store.load_recipe(recipe), ensure_ascii=False, indent=2)
            if ract == "delete":
                if not recipe:
                    raise ValueError("recipe_action='delete' 需要传入 recipe 名称。")
                removed = recipe_store.delete_recipe(recipe)
                return f"已删除配方 {recipe!r}。" if removed else f"未找到配方 {recipe!r}。"
            raise ValueError(f"不支持的 recipe_action={recipe_action!r}，可选: list/get/delete。")

        # 加载配方或解析直接传入的 steps
        loaded_recipe_name: str | None = None
        raw_steps_template: list[dict[str, Any]] | None = None
        if recipe and steps is None:
            rec = recipe_store.load_recipe(recipe)
            loaded_recipe_name = rec["name"]
            if window is None and rec.get("window"):
                window = str(rec["window"])
            vars_dict: dict[str, Any] | None = None
            if recipe_vars is not None:
                vars_dict = json.loads(recipe_vars) if isinstance(recipe_vars, str) else dict(recipe_vars)
            raw_steps_template = rec["steps"]
            parsed_steps = _parse_steps(recipe_store.apply_recipe_vars(rec["steps"], vars_dict))
        elif steps is not None:
            raw_parsed = _parse_steps(steps, template=recipe_vars is not None)
            raw_steps_template = raw_parsed
            if recipe_vars is not None:
                vars_dict = json.loads(recipe_vars) if isinstance(recipe_vars, str) else dict(recipe_vars)
                parsed_steps = _parse_steps(recipe_store.apply_recipe_vars(raw_parsed, vars_dict))
            else:
                parsed_steps = raw_parsed
        else:
            raise ValueError("请提供 steps 或 recipe（或使用 recipe_action='list'/'get'/'delete'）。")

        stop_flag = _as_bool(stop_on_error, "stop_on_error")
        want_state = _as_bool(return_state, "return_state") or bool(state_query)
        use_settle = _as_bool(wait_settled, "wait_settled")
        want_shot = _as_bool(screenshot_after, "screenshot_after")
        parsed_region = _as_region(region) if region is not None else None
        parsed_display = _as_int_list(display, "display") if display is not None else None
        win_bind = window.strip() if isinstance(window, str) and window.strip() else None
        _check_binding(win_bind)
        _check_binding(expect_window)
        if expected_sheet is not None and (not expected_sheet.strip() or not (want_shot or save_path)):
            raise ValueError(f"顶层 expected_sheet 仅限截图。限定粘贴请移入步骤，如 {_PASTE_HELP}。本批未执行。")
        if want_shot or save_path:
            if not win_bind or parsed_region is not None or parsed_display is not None:
                raise ValueError("[WINDOW_ONLY] 截图须指定 window，禁止 region/display。尚未执行步骤。")
        eff_expect_window = expect_window if expect_window is not None else win_bind
        ctx_cfg: dict[str, Any] = {
            "expect_window": eff_expect_window,
            "explicit_expect": expect_window is not None,
            "default_window": win_bind,
            "default_region": parsed_region,
            "ops_used": 0,
            "ops_limit": _MAX_TOTAL_OPS,
            "collected": {},
        }

        desktop = get_desktop()
        owner = get_controller()

        started = time.perf_counter()
        done_summaries: list[str] = []
        aborted_reason: str | None = None
        failure_in_details = False
        yielded_reason: str | None = None
        failed_count = 0
        esc_aborted = False

        # 清理历史 Esc 低位状态与粘性取消标志；如当前正按住 Esc 则直接退出控制
        if escape_guard.reset():
            return "[ESC_ABORT] 检测到你正按住 Esc，已中止本次屏幕控制 (0/0 步)。"

        privileged_ops = {"reviewed_pointer", "pointer_begin", "pointer_send", "pointer_end"}
        if any(s["op"] in privileged_ops for s in parsed_steps):
            if vp.enabled():
                raise vp.Unavailable("已禁用管理员物理指针操作")
            if (len(parsed_steps) != 1 or recipe or save_recipe or recipe_vars
                    or expect_window is not None or want_shot or want_state or save_path):
                raise ValueError("管理员窗口操作仅支持独立、非配方请求。")
            step = parsed_steps[0]
            op = step["op"]
            if op == "pointer_end" and set(step) == {"op"}:
                return session_request(op, None)
            keys = {"op", "hwnd"} if op == "pointer_begin" else {"op", "hwnd", "points"}
            if op == "pointer_end" or not win_bind or set(step) != keys or type(step.get("hwnd")) is not int:
                raise ValueError("请检查 window、hwnd 和操作参数。")
            hwnd, title, _ = resolve_window_hwnd(win_bind)
            if title != win_bind or hwnd != step["hwnd"]:
                return "[TARGET_CHANGED] 标题或 HWND 不符，未操作。"
            owner.checkpoint_current()
            if escape_guard.pressed():
                return "[ESC_ABORT] 用户急停。"
            try:
                if op == "reviewed_pointer":
                    return request_pointer(hwnd, step["points"])
                return session_request(op, hwnd, step.get("points"))
            except Exception as exc:
                return f"[REVIEW_FAILED] {exc}。检查现场，禁止自动重试。"

        session = None
        if vp.enabled():
            session = focus.Session(owner, escape_guard, _as_bool(return_to_client, "return_to_client"))
            ctx_cfg["focus"] = session
        if parsed_steps and parsed_steps[-1]["op"] == "await_excel":
            if not session or not win_bind or expect_window is not None:
                raise ValueError("await_excel 需要虚拟模式及唯一 window，不能覆盖 expect_window。")
            import win32process
            ctx_cfg["excel_input"] = owner.shared_input_at
            ctx_cfg["excel_pids"] = frozenset(win32process.EnumProcesses())
        successful = 0
        last_action = max((i for i, s in enumerate(parsed_steps, 1) if s["op"] != "wait"), default=0)
        for idx, step in enumerate(parsed_steps, start=1):
            activity.step(step["op"], successful, len(parsed_steps))
            try:
                escape_guard.check()
            except EscapeAbortedError as exc:
                aborted_reason = str(exc)
                esc_aborted = True
                break
            owner.checkpoint_current()
            try:
                if idx > last_action:
                    _follow_closed_dialog(ctx_cfg)
                _before_step(ctx_cfg, step, idx)
                ctx_cfg["starts_excel_sequence"] = (
                    step["op"] == "shortcut" and str(step.get("shortcut", "")).lower() == "alt"
                    and idx < len(parsed_steps) and parsed_steps[idx]["op"] == "shortcut"
                    and len(str(parsed_steps[idx].get("shortcut", ""))) == 1
                )
                summary = _run_step(desktop, owner, step, ctx_cfg=ctx_cfg, depth=0)
                done_summaries.append(f"{idx}. {summary}")
                successful += 1
                if idx == len(parsed_steps) and (want_state or want_shot or save_path):
                    _follow_closed_dialog(ctx_cfg)
            except focus.StopFocus as exc:
                aborted_reason = str(exc)
                break
            except EscapeAbortedError as exc:
                done_summaries.append(f"{idx}. ABORTED(esc)")
                aborted_reason = str(exc)
                esc_aborted = True
                break
            except _BatchYield as exc:
                yielded_reason = str(exc)
                done_summaries.append(f"{idx}. YIELD: {yielded_reason}")
                break
            except ControlBlocked:
                raise
            except Exception as exc:
                failed_count += 1
                msg = f"第 {idx} 步 ({step['op']}) 失败: {exc}"
                done_summaries.append(f"{idx}. FAILED({step['op']}): {exc}")
                if stop_flag or isinstance(exc, vp.Unavailable):
                    aborted_reason = msg
                    failure_in_details = True
                    break

        if not (aborted_reason or yielded_reason or esc_aborted):
            activity.step("finalize", successful, len(parsed_steps))
        t_act = time.perf_counter() - started
        if escape_guard.is_aborted():
            esc_aborted = True

        # 只有零中止、零失败、零暂停且无 Esc 急停才算真正成功（严禁部分失败误覆盖好配方！）
        succeeded = (aborted_reason is None) and (failed_count == 0) and (yielded_reason is None) and (not esc_aborted)

        # 若触发物理 Esc 急停，跳过一切后续状态抓取、截图和配方写入，立即返回
        if esc_aborted:
            t_total = time.perf_counter() - started
            esc_header = (
                f"[ESC_ABORT] Batch 急停 ({len(done_summaries)}/{len(parsed_steps)} 步, "
                f"total={t_total:.2f}s): {aborted_reason or '检测到按下 Esc，已立即停止屏幕控制。'}"
            )
            detail = "\n".join(done_summaries)
            return f"{esc_header}\n{detail}" if detail else esc_header

        if session and (session.expired or activity.cancelled()):
            report = f"Batch 中止 ({successful}/{len(parsed_steps)} 步) {aborted_reason}"
            report += ("\n" + "\n".join(done_summaries)) if done_summaries else ""
            if ctx_cfg["collected"]:
                report += "\n[Collected] " + json.dumps(ctx_cfg["collected"], ensure_ascii=False)
            return session.finish(report) if session.expired else report

        def finish(report):
            return session.finish(report) if session and succeeded else report

        initial_bind = win_bind
        win_bind = ctx_cfg.get("default_window") or win_bind
        eff_expect_window = ctx_cfg.get("expect_window")

        # 配方记账与保存
        recipe_saved_note = ""
        if loaded_recipe_name and not yielded_reason:
            recipe_store.record_recipe_outcome(loaded_recipe_name, succeeded=succeeded)
        if save_recipe and succeeded and raw_steps_template is not None:
            saved_rec = recipe_store.save_recipe(
                save_recipe,
                raw_steps_template,
                window=initial_bind,
                description=recipe_description,
                overwrite=True,
            )
            recipe_saved_note = (
                f"\n[RecipeSaved] {saved_rec['name']} v{saved_rec['version']} "
                f"({len(saved_rec['steps'])} 步, 可随时覆盖更新)"
            )

        # 收集到的跨页中间读数（read 原语）
        collected_block = ""
        collected = ctx_cfg.get("collected") or {}
        if collected:
            collected_block = "\n[Collected] " + json.dumps(collected, ensure_ascii=False)

        # 配方失败或 yield 暂停时自动附带目标窗口最新 Diff，便于主模型当场接管
        need_state_text = want_state or bool(yielded_reason) or (bool(loaded_recipe_name) and not succeeded)
        state_block = ""
        t_state = 0.0
        state_t0 = time.perf_counter()
        if need_state_text:
            try:
                state_window = win_bind
                if state_window is None:
                    ew = _parse_expect_windows(eff_expect_window)
                    state_window = "|".join(ew) if ew else None
                state_txt, _hwnd, _reg = capture_window_state_text(
                    state_window,
                    query=state_query,
                    max_nodes=state_max_nodes,
                    diff=not bool(state_query),
                    wait_settled=use_settle,
                    settle_timeout=settle_timeout,
                    update_cache=True,
                )
                state_block = f"\n---\n{state_txt}"
            except EscapeAbortedError as exc:
                return f"[ESC_ABORT] Batch 急停（状态抓取阶段）: {exc}"
            except Exception as exc:
                state_block = f"\n[State 抓取失败: {exc}]"
            t_state = time.perf_counter() - state_t0

        brief = activity.compact() and not details

        def _make_header(t_shot: float = 0.0) -> str:
            if brief:
                prefix = f"[Recipe={loaded_recipe_name}] " if loaded_recipe_name else ""
                status = ("中止" if aborted_reason else "暂停" if yielded_reason
                          else "部分失败" if failed_count else "完成")
                reason = ""
                if aborted_reason and not failure_in_details:
                    reason = f" {aborted_reason}"
                return f"{prefix}Batch {status} {successful}/{len(parsed_steps)}{reason}"
            t_total = time.perf_counter() - started
            timing = f"total={t_total:.2f}s (act={t_act:.2f}s"
            if t_state > 0:
                timing += f", state={t_state:.2f}s"
            if t_shot > 0:
                timing += f", shot={t_shot:.2f}s"
            timing += f", ops={ctx_cfg.get('ops_used', 0)})"
            if aborted_reason:
                base = f"Batch 中止 ({len(done_summaries)}/{len(parsed_steps)} 步, {timing}): {aborted_reason}"
            elif yielded_reason:
                base = f"Batch 暂停 ({len(done_summaries)}/{len(parsed_steps)} 步, {timing}): {yielded_reason}"
            elif failed_count > 0:
                base = f"Batch 部分失败 ({failed_count} 步失败, {len(done_summaries)}/{len(parsed_steps)} 步, {timing})"
            else:
                base = f"Batch 完成 ({len(done_summaries)}/{len(parsed_steps)} 步, {timing})"
            return (f"[Recipe={loaded_recipe_name}] " + base) if loaded_recipe_name else base

        detail = "\n".join(_brief_details(parsed_steps[:len(done_summaries)], done_summaries)
                           if brief else done_summaries)
        tail = recipe_saved_note + collected_block + state_block
        if "returned_owner" in ctx_cfg:
            tail = f"\n[PARENT] hwnd:{ctx_cfg['returned_owner']}" + tail

        if not want_shot and not save_path:
            header = _make_header(0.0)
            return finish((f"{header}\n{detail}" if detail else header) + tail)

        shot_t0 = time.perf_counter()
        try:
            escape_guard.check()
            if session and session.target:
                expected_key = session.target[0]
                if (resolve_window_hwnd(win_bind)[0] != expected_key[0]
                        or focus.window_key(expected_key[0])[0][:4] != expected_key[:4]):
                    raise focus.StopFocus("[TARGET_CHANGED] 后置截图窗口不匹配。")
            if expected_sheet:
                sheet_hwnd = resolve_window_hwnd(win_bind)[0]
                shot_input = owner.shared_input_at
                verified_cell = ctx_cfg.get("verified_cell", ())
                shot_cell = (verified_cell[2] if verified_cell[:2] == (sheet_hwnd, expected_sheet) else "A1")
                _sheet_context(sheet_hwnd, expected_sheet, settle=.65, cell_id=shot_cell)
            capture_result = capture_desktop_state(
                desktop,
                use_vision=True,
                use_dom=False,
                use_annotation=False,
                use_ui_tree=False,
                width_reference_line=None,
                height_reference_line=None,
                display=parsed_display,
                region=None,
                window=win_bind,
                tool_name="Batch tool",
                preserve_native=bool(save_path),
                visual_timeout=settle_timeout if use_settle else (.45 if expected_sheet else 0),
            )
            saved_path = None
            if expected_sheet:
                if owner.shared_input_at != shot_input:
                    raise focus.StopFocus("[FOCUS_CHANGED] 截图期间用户输入发生变化，未输出。")
                _sheet_context(sheet_hwnd, expected_sheet, cell_id=shot_cell)
            raw_png = capture_result["screenshot_bytes"]
            if save_path:
                saved_path = save_screenshot(capture_result.get("native_png") or raw_png, save_path)

            hard_limit = max(0, int(inline_max_bytes))
            encoded_bytes, out_fmt, coord_factor, out_size = _encode_image_bytes(
                raw_png,
                image_format=image_format,
                jpeg_quality=jpeg_quality,
                max_width=max_width,
                inline_max_bytes=hard_limit,
            )
            t_shot = time.perf_counter() - shot_t0
            header = _make_header(t_shot)
            report = (f"{header}\n{detail}" if detail else header) + tail

            # 硬上限最终校验：超过预算且开启内联限额时，显式返回省略标志而非静默塞回超额图
            if hard_limit > 0 and len(encoded_bytes) > hard_limit:
                return finish(f"{report}\nImgOmitted(编码后 {len(encoded_bytes)}B 超过硬上限 {hard_limit}B，请调低 max_width)")

            desktop_state = capture_result["desktop_state"]
            origin_x, origin_y = _image_origin(desktop_state)
            orig_size = desktop_state.screenshot_original_size
            orig_w = orig_size.width if orig_size else out_size[0]
            orig_h = orig_size.height if orig_size else out_size[1]
            base_scale = (desktop_state.screenshot_scale or 1.0)
            total_factor = round((1.0 / base_scale) * coord_factor, 6)

            meta = (
                f"\nOrigin=({origin_x},{origin_y}) "
                f"Region={orig_w}x{orig_h} "
                f"Img={out_fmt.upper()} {out_size[0]}x{out_size[1]} ({len(encoded_bytes)}B) "
                f"Scale={total_factor}"
                + (f" Saved={saved_path}" if saved_path else "")
                + f"\nFg={_foreground_title()!r}"
            )
            return [finish(report + meta), Image(data=encoded_bytes, format=out_fmt)]
        except EscapeAbortedError as exc:
            return f"[ESC_ABORT] Batch 急停（截图阶段）: {exc}"
        except Exception as exc:
            if isinstance(exc, focus.StopFocus):
                activity.count("context_stops")
            else:
                logger.warning("Batch 后置截图失败", exc_info=True)
            t_shot = time.perf_counter() - shot_t0
            header = _make_header(t_shot)
            report = (f"{header}\n{detail}" if detail else header) + tail
            report = report.replace("Batch 完成", "Batch 部分失败", 1)
            return finish(f"{report}\n后置截图失败: {exc}")
