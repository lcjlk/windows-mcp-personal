"""WindowState 工具：目标窗口绑定、精简无障碍树、增量 Diff 与窗口级自适应内联截图。

设计灵感来自公开的桌面 Agent 窗口级状态 API：
- 不必手算全屏 region：传入窗口标题子串即可自动锁定 HWND（及同进程可见弹窗/菜单）。
- 默认开启增量 diff（diff=True）：对比上一次抓取结果，只返回新增/消失/变化的控件，
  多页面切换时大幅压缩 token，并一眼看清界面变化。
- 缓存每个窗口最新控件的 [#idx] 索引映射，供 Batch 直接调用 click_idx / set_value。
- include_screenshot=True 时自动只截目标窗口矩形，并自适应压到 <=8000B 直内联免 read_file。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import io
import logging
import time
from collections import OrderedDict
from threading import Lock
from typing import Any, NamedTuple

from fastmcp import Context
from fastmcp.utilities.types import Image
from mcp.types import ToolAnnotations
from windows_mcp.desktop import excel_guard, focus_recovery, window_capture

from windows_mcp import uia, vision
from windows_mcp.desktop.virtual_pointer import runtime_key
from windows_mcp.desktop.text_finder import EscapeAbortedError, escape_guard
from windows_mcp.desktop.window_access import input_warning
from windows_mcp.desktop.utils import as_bool as _as_bool
from windows_mcp.infrastructure import activity, with_analytics
from windows_mcp.tools import query_budget

logger = logging.getLogger(__name__)

# 按 HWND 记录上一次交付的窗口树快照、[#idx] 控件映射与版本号（防止内部探测覆盖或索引漂移）
class _WindowSnapshot(NamedTuple):
    rev: int
    signatures: dict[str, str]
    elements: dict[int, dict[str, Any]]
    next_index: int
    title: str
    region: list[int] | None
    query: str
    stamp: tuple | None
    session: object | None
    vision_enabled: bool | None


_CACHE_LIMIT = 32
_CACHE_LOCK = Lock()
_CACHE: OrderedDict[int, _WindowSnapshot] = OrderedDict()
_IMAGE_BASELINES: OrderedDict[tuple, tuple] = OrderedDict()
_LAST_HWND: int | None = None
_REV_SEQ = 0

_DEFAULT_INLINE_MAX_BYTES = 8000


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def _get_window_title(hwnd: int) -> str:
    length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    rect = _RECT()
    if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def _clamp_rect_to_virtual_screen(rect: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    vl, vt, vw, vh = uia.GetVirtualScreenRect()
    vr, vb = vl + vw, vt + vh
    return (
        max(vl, rect[0]),
        max(vt, rect[1]),
        min(vr, rect[2]),
        min(vb, rect[3]),
    )


def _get_window_pid(hwnd: int) -> int:
    pid = ctypes.wintypes.DWORD(0)
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _is_window_cloaked(hwnd: int) -> bool:
    """检查窗口是否被 DWM 隐藏/挂起（过滤 UWP/WinUI 的后台 CoreWindow 幽灵壳与非当前虚拟桌面窗口）。"""
    try:
        cloaked = ctypes.c_int(0)
        res = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            ctypes.c_void_p(int(hwnd)), 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
        return res == 0 and cloaked.value != 0
    except Exception:
        return False


def _best_matches(found, targets):
    """Do not let a chat/document mentioning the app outrank its actual title."""
    def rank(item):
        title = item["title"].lower()
        if title in targets:
            return 0
        if any(title.startswith(t + "_") for t in targets):
            return 1
        if any(title.startswith(t) for t in targets):
            return 2
        return 3
    if not found:
        return []
    best = min(map(rank, found))
    return [m for m in found if rank(m) == best]


def find_matching_windows(window: str) -> list[dict[str, Any]]:
    """查找所有标题包含目标子串（支持 'a|b' 多别名）的真实可见顶层窗口（自动过滤 DWM cloaked 幽灵窗口）。"""
    user32 = ctypes.windll.user32
    targets = [p.strip().lower() for p in (window or "").split("|") if p.strip()]
    if not targets:
        return []
    fg = int(user32.GetForegroundWindow() or 0)
    if any(t.startswith("hwnd:") for t in targets):
        value = targets[0][5:]
        if (len(targets) != 1 or not 1 <= len(value) <= 10 or not value.isascii()
                or not value.isdecimal() or not 0 < int(value) <= 0xffffffff):
            raise ValueError("使用单个十进制窗口句柄，例如 hwnd:12345")
        h = int(value)
        if (not user32.IsWindowVisible(h) or _is_window_cloaked(h)
                or user32.GetAncestor(h, 2) != h):
            return []
        return [dict(hwnd=h, title=_get_window_title(h), rect=_get_window_rect(h),
                     pid=_get_window_pid(h), is_fg=h == fg, iconic=bool(user32.IsIconic(h)))]
    found: list[dict[str, Any]] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def cb(hwnd, _lp):
        h = int(hwnd)
        if user32.IsWindowVisible(h) and not _is_window_cloaked(h):
            title = _get_window_title(h)
            if title:
                tl = title.lower()
                if any(t in tl for t in targets):
                    found.append(
                        {
                            "hwnd": h,
                            "title": title,
                            "rect": _get_window_rect(h),
                            "pid": _get_window_pid(h),
                            "is_fg": h == fg,
                            "iconic": bool(user32.IsIconic(h)),
                        }
                    )
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    found.sort(key=lambda item: (0 if item["is_fg"] else 1, 0 if not item["iconic"] else 1))
    return _best_matches(found, targets)


def resolve_window_hwnd(window: str | None = None) -> tuple[int, str, tuple[int, int, int, int] | None]:
    """查找目标窗口句柄、标题与矩形；省略 window 时返回当前前台窗口。"""
    user32 = ctypes.windll.user32
    if not window or not window.strip():
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            raise RuntimeError("当前没有检测到前台窗口。")
        return hwnd, _get_window_title(hwnd), _get_window_rect(hwnd)

    found = find_matching_windows(window)
    # Only a title that has not yet resolved may be polled. Never rediscover
    # a vanished HWND by title or wait for an ambiguous name to become unique.
    if not found and not window.strip().casefold().startswith("hwnd:"):
        for delay in (.02, .04, .06):
            escape_guard.check()
            if activity.cancelled():
                raise RuntimeError("[CANCELLED] 已取消等待窗口。")
            time.sleep(delay)
            escape_guard.check()
            found = find_matching_windows(window)
            if found:
                break
    if not found:
        raise RuntimeError(f"未找到标题包含 {window!r} 的可见窗口。")
    if len(found) != 1:
        choices = [(f"hwnd:{w.get('hwnd')}", w.get("pid"), w.get("is_fg")) for w in found[:8]]
        raise RuntimeError(f"[WINDOW_AMBIGUOUS] {window!r} 请指定 window='hwnd:编号' (句柄,PID,前台) {choices}")
    top = found[0]
    if "pid" in top and (not top["pid"] or _get_window_pid(top["hwnd"]) != top["pid"]):
        raise RuntimeError("[TARGET_CHANGED] 窗口已关闭或目标进程变化。")
    return top["hwnd"], top["title"], top["rect"]


def _state_stamp(hwnd, title):
    """Bind a read even for disabled owners. This stamp never authorizes input."""
    stamp = focus_recovery.window_stamp(hwnd)
    if _get_window_title(hwnd) != title:
        raise RuntimeError("[TARGET_CHANGED] 目标窗口标题变化，请刷新 WindowState。")
    return stamp


def _live_snapshot(hwnd, rev=None, *, metadata_only=False):
    with _CACHE_LOCK:
        snapshot = _CACHE.get(hwnd)
    if not snapshot or not snapshot.stamp or (rev is not None and snapshot.rev != int(rev)):
        return None
    session = vision._session_key()
    if not session or (session != snapshot.session and not (
            metadata_only and session is vision._LOCAL_SESSION)):
        return None
    try:
        current = _state_stamp(hwnd, snapshot.title) == snapshot.stamp
    except (RuntimeError, OSError):
        current = False
    with _CACHE_LOCK:
        if snapshot is not _CACHE.get(hwnd):
            return None
        if current:
            return snapshot
        # Retain only the high-water mark so a stale number without a revision
        # cannot alias an element of the replacement window.
        _CACHE[hwnd] = snapshot._replace(stamp=None, signatures={}, elements={}, rev=0)
    return None


def get_window_capture_region(window: str | None = None) -> list[int] | None:
    """获取目标窗口及其同进程可见弹窗/菜单的合并截图矩形。"""
    try:
        hwnd, _, base_rect = resolve_window_hwnd(window)
    except EscapeAbortedError:
        raise
    except Exception:
        return None
    if base_rect is None:
        return None
    left, top, right, bottom = base_rect
    pid = _get_window_pid(hwnd)
    user32 = ctypes.windll.user32
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def cb(h_ptr, _lp):
        h = int(h_ptr)
        if h != hwnd and user32.IsWindowVisible(h) and not user32.IsIconic(h):
            if _get_window_pid(h) == pid:
                pr = _get_window_rect(h)
                if pr:
                    pw, ph = pr[2] - pr[0], pr[3] - pr[1]
                    # 忽略极小辅助窗口、超大副窗口或远离主窗口的无关窗口（如多屏另一窗口）
                    near_main = (
                        pr[0] <= base_rect[2] + 120
                        and pr[2] >= base_rect[0] - 120
                        and pr[1] <= base_rect[3] + 120
                        and pr[3] >= base_rect[1] - 120
                    )
                    if near_main and 20 <= pw <= 1400 and 20 <= ph <= 950:
                        nonlocal left, top, right, bottom
                        left, top = min(left, pr[0]), min(top, pr[1])
                        right, bottom = max(right, pr[2]), max(bottom, pr[3])
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    cl, ct, cr, cb_y = _clamp_rect_to_virtual_screen((left, top, right, bottom))
    if cr <= cl or cb_y <= ct:
        return None
    return [cl, ct, cr, cb_y]


def get_cached_element(
    index: int,
    window: str | None = None,
    *,
    rev: int | None = None,
) -> dict[str, Any] | None:
    """获取最近一次已交付 WindowState 缓存的 [#index] 控件信息；若传了过期 rev 则拒绝返回。"""
    hwnd = None
    if window:
        try:
            hwnd, _, _ = resolve_window_hwnd(window)
        except EscapeAbortedError:
            raise
        except Exception:
            return None
    snapshot = _live_snapshot(hwnd if window else _LAST_HWND, rev)
    return snapshot.elements.get(int(index)) if snapshot else None


def get_last_rev(hwnd: int) -> int:
    snapshot = _live_snapshot(hwnd, metadata_only=True)
    return snapshot.rev if snapshot else 0


def _detect_patterns(ctrl: Any) -> tuple[list[str], dict[str, Any]]:
    tags: list[str] = []
    states: dict[str, Any] = {}
    for attr, label in (
        ("GetInvokePattern", "inv"),
        ("GetSelectionItemPattern", "sel"),
        ("GetValuePattern", "val"),
        ("GetExpandCollapsePattern", "exp"),
        ("GetTogglePattern", "tog"),
    ):
        fn = getattr(ctrl, attr, None)
        if not callable(fn):
            continue
        try:
            pat = fn()
            if pat is not None:
                tags.append(label)
                if label == "sel":
                    try:
                        states["selected"] = bool(getattr(pat, "IsSelected", False))
                    except Exception:
                        pass
                elif label == "tog":
                    try:
                        states["toggle"] = int(getattr(pat, "ToggleState", 0))
                    except Exception:
                        pass
                elif label == "exp":
                    try:
                        states["expand"] = int(getattr(pat, "ExpandCollapseState", 0))
                    except Exception:
                        pass
        except Exception:
            continue
    return tags, states


def _stable_element_key(ctrl: Any, short_type: str, name: str, occur_counts: dict[str, int]) -> str:
    """构造与屏幕坐标解耦的控件身份 key（优先 RuntimeId，否则 类型+名称+同名出现序号）。"""
    rid = runtime_key(ctrl)
    if rid:
        return rid
    base = f"{short_type}|{name}"
    seq = occur_counts.get(base, 0)
    occur_counts[base] = seq + 1
    return f"{base}#{seq}"


_KEEP_TYPES = {
    "ButtonControl",
    "EditControl",
    "DocumentControl",
    "ComboBoxControl",
    "CheckBoxControl",
    "RadioButtonControl",
    "ListItemControl",
    "DataItemControl",
    "MenuItemControl",
    "TabItemControl",
    "TreeItemControl",
    "HyperlinkControl",
    "SplitButtonControl",
    "SliderControl",
    "TextControl",
}


def _extract_window_tree(
    hwnd: int, max_nodes: int = 260, max_depth: int = 9
) -> tuple[dict[int, dict[str, Any]], dict[str, str], bool]:
    """只遍历目标窗口 UIA 子树，提取精简可交互控件及文本摘要；返回 (elements, sig_map, partial)。"""
    elements: dict[int, dict[str, Any]] = {}
    sig_map: dict[str, str] = {}
    occur_counts: dict[str, int] = {}
    try:
        root = uia.ControlFromHandle(hwnd)
    except Exception:
        return elements, sig_map, False

    visited = 0
    truncated = False
    idx = 0
    stack: list[tuple[Any, int]] = [(root, 0)]
    while stack:
        if visited >= max_nodes:
            truncated = True
            break
        if visited % 16 == 0:
            escape_guard.check()
        ctrl, depth = stack.pop()
        visited += 1
        try:
            ctype = ctrl.ControlTypeName or ""
            name = (ctrl.Name or "").strip()
            rect = ctrl.BoundingRectangle
            w = int(rect.right - rect.left)
            h = int(rect.bottom - rect.top)
            visible = w > 0 and h > 0
            if visible and (ctype in _KEEP_TYPES) and (name or ctype in ("EditControl", "ComboBoxControl")):
                cx = int(rect.left + rect.right) // 2
                cy = int(rect.top + rect.bottom) // 2
                short_type = ctype.replace("Control", "")
                val_str = ""
                if ctype in ("EditControl", "ComboBoxControl"):
                    try:
                        vp = ctrl.GetValuePattern()
                        if vp is not None:
                            val_str = (vp.Value or "").strip()[:60]
                    except Exception:
                        pass
                is_enabled = True
                try:
                    raw_en = getattr(ctrl, "IsEnabled", True)
                    if raw_en is not None:
                        is_enabled = bool(raw_en)
                except Exception:
                    pass
                # 身份 key 与屏幕坐标解耦，防止整体滚动/平移产生假 +50/-50 Diff
                key = _stable_element_key(ctrl, short_type, name, occur_counts)
                patterns, states = _detect_patterns(ctrl)
                is_selected = bool(states.get("selected", False))
                tog_state = states.get("toggle")
                exp_state = states.get("expand")
                flags: list[str] = []
                if val_str:
                    flags.append(f"val={val_str!r}")
                if is_selected:
                    flags.append("selected")
                if tog_state == 1:
                    flags.append("checked")
                if not is_enabled:
                    flags.append("disabled")
                flag_str = (" " + " ".join(flags)) if flags else ""
                pat_str = f" [{','.join(patterns)}]" if patterns else ""
                desc = f"[#{idx}] {short_type} {name!r} ({cx},{cy}){flag_str}{pat_str}"
                elements[idx] = {
                    "hwnd": hwnd,
                    "bounds": (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)),
                    "index": idx,
                    "type": short_type,
                    "name": name,
                    "x": cx,
                    "y": cy,
                    "value": val_str,
                    "selected": is_selected,
                    "enabled": is_enabled,
                    "toggle": tog_state,
                    "expand": exp_state,
                    "patterns": patterns,
                    "key": key,
                    "desc": desc,
                }
                sig_map[key] = f"{short_type}|{name}|{val_str}|{1 if is_selected else 0}|{tog_state}|{exp_state}|{1 if is_enabled else 0}"
                idx += 1
            if depth < max_depth:
                children = ctrl.GetChildren()
                if len(children) > 60:
                    truncated = True
                for child in reversed(children[:60]):
                    stack.append((child, depth + 1))
        except Exception:
            continue
    return elements, sig_map, truncated


def extract_window_section_text(
    hwnd: int,
    *,
    section: str | None = None,
    until: str | None = None,
    max_nodes: int = 350,
    region: list[int] | None = None,
) -> list[str]:
    """按 UIA 遍历顺序提取目标窗口（或某个章节标题起）的去重可见文本，供 Batch read 原语使用。"""
    elements, _sig, _partial = _extract_window_tree(hwnd, max_nodes=max_nodes, max_depth=11)
    ordered = sorted(elements.values(), key=lambda e: (e["y"] // 8, e["x"]))
    if region is not None:
        rl, rt, rr, rb = region
        ordered = [e for e in ordered if rl <= e["x"] <= rr and rt <= e["y"] <= rb]

    sec_low = (section or "").strip().lower()
    until_low = (until or "").strip().lower()
    collecting = not sec_low
    lines: list[str] = []
    seen: set[str] = set()
    for e in ordered:
        name = (e.get("name") or "").strip()
        val = (e.get("value") or "").strip()
        txt = f"{name}: {val}" if (name and val and val != name) else (name or val)
        if not txt:
            continue
        low = txt.lower()
        if not collecting:
            if sec_low in low:
                collecting = True
            else:
                continue
        elif until_low and until_low in low and lines:
            break
        if txt not in seen:
            seen.add(txt)
            lines.append(txt)
    return lines


def _extract_settled_tree(
    hwnd: int,
    *,
    max_nodes: int = 240,
    wait_settled: bool = False,
    settle_timeout: float = 1.5,
) -> tuple[dict[int, dict[str, Any]], dict[str, str], str, bool]:
    """提取窗口 UIA 树；开启 wait_settled 时按 ~80ms 轮询至连续两帧一致（含空树快速判定）。"""
    elements, sig_map, partial = _extract_window_tree(hwnd, max_nodes=max_nodes)
    if not wait_settled:
        return elements, sig_map, "", partial
    timeout = max(0.0, min(5.0, float(settle_timeout)))
    deadline = time.monotonic() + timeout
    def positions():
        return [(e["key"], e["x"], e["y"]) for e in elements.values()]

    prev_sig = sig_map
    prev_positions = positions()
    status = "Timeout"
    while time.monotonic() < deadline:
        escape_guard.check()
        end_sleep = min(deadline, time.monotonic() + 0.08)
        while time.monotonic() < end_sleep:
            escape_guard.check()
            time.sleep(0.025)
        elements, sig_map, partial = _extract_window_tree(hwnd, max_nodes=max_nodes)
        current_positions = positions()
        if sig_map == prev_sig and current_positions == prev_positions:
            status = "Empty" if not sig_map else "True"
            break
        prev_sig = sig_map
        prev_positions = current_positions
    return elements, sig_map, status, partial


def _number_elements(elements, previous):
    """Keep a window's control numbers across insertions, reordering and removals."""
    if previous is None:
        return elements, max(elements, default=-1) + 1
    indices = {el["key"]: i for i, el in previous.elements.items()}
    numbered = {}
    next_index = previous.next_index
    for i, el in elements.items():
        index = indices.get(el["key"])
        if index is None or index in numbered:
            index = next_index
            next_index += 1
        if index != i:
            desc = el["desc"].replace(f"[#{i}]", f"[#{index}]", 1)
            el = dict(el, index=index, desc=desc)
        numbered[index] = el
    return numbered, next_index


def _rows(elements, prefix=""):
    """Factor repeated control metadata without changing order, ids or values."""
    from itertools import groupby

    if not activity.compact():
        return [prefix + e["desc"] for e in elements]
    rows = []
    for (kind, patterns), group in groupby(
        elements, key=lambda e: (e.get("type"), tuple(e.get("patterns", ())))
    ):
        items = list(group)
        suffix = f" [{','.join(patterns)}]" if patterns else ""
        if not kind or len(items) < 4 or len(kind + suffix) < 7:
            rows.extend(prefix + e["desc"] for e in items)
            continue
        rows.append(f"{prefix}{kind}{suffix} ×{len(items)}")
        for e in items:
            desc = e["desc"].removeprefix(f"[#{e['index']}] {kind} ").removesuffix(suffix)
            rows.append(f"  #{e['index']} {desc}")
    return rows


def _publish_snapshot(hwnd, snapshot):
    global _LAST_HWND
    with _CACHE_LOCK:
        latest = _CACHE.get(hwnd)
        if latest and latest.rev > snapshot.rev:
            raise RuntimeError("[TARGET_CHANGED] 同窗口已有更新的 WindowState。")
        _LAST_HWND = hwnd
        _CACHE[hwnd] = snapshot
        _CACHE.move_to_end(hwnd)
        if len(_CACHE) > _CACHE_LIMIT:
            _CACHE.popitem(last=False)


def capture_window_state_text(
    window: str | None = None,
    *,
    diff: bool = True,
    max_nodes: int = 240,
    wait_settled: bool = False,
    settle_timeout: float = 1.5,
    update_cache: bool = True,
    query: str | None = None,
    capture_target: window_capture.Target | None = None,
    pending: list[_WindowSnapshot] | None = None,
    ctx: Context | None = None,
    vision_enabled: bool | None = None,
    budget_reads: bool = False,
) -> tuple[str, int, list[int] | None]:
    """抓取目标窗口精简 UIA 树；update_cache=True 时才更新交付给模型的基线与 rev。"""
    global _REV_SEQ
    t0 = time.perf_counter()
    hwnd, title, _ = resolve_window_hwnd(window)
    stamp = _state_stamp(hwnd, title)
    if capture_target and (capture_target.key[:4] != stamp or capture_target.title != title):
        raise RuntimeError("[TARGET_CHANGED] 窗口与截图绑定不一致。")
    region = list(capture_target.rect) if capture_target else get_window_capture_region(f"hwnd:{hwnd}")
    clamped_max = max(20, min(500, int(max_nodes)))
    scope = (query or "").strip().casefold()
    session = vision._session_key(ctx)
    budget = None
    if budget_reads:
        budget = query_budget.begin(session, stamp, title, region, filtered=bool(scope))

    elements, sig_map, settle_status, partial = _extract_settled_tree(
        hwnd, max_nodes=clamped_max, wait_settled=wait_settled, settle_timeout=settle_timeout
    )
    if _state_stamp(hwnd, title) != stamp:
        raise RuntimeError("[TARGET_CHANGED] 读取期间窗口身份已变化，请刷新 WindowState。")
    hint = query_budget.observe(budget, elements, sig_map)
    if scope:
        elements = {i: e for i, e in elements.items() if scope in e["name"].casefold()}
        sig_map = {e["key"]: sig_map[e["key"]] for e in elements.values()}
    with _CACHE_LOCK:
        previous = _CACHE.get(hwnd)
        if previous and (not session or previous.session != session
                         or previous.stamp != stamp or previous.title != title):
            # Preserve only the high-water index. A different session must
            # receive a full tree and cannot act on a previous client's IDs.
            previous = previous._replace(stamp=None, elements={}, signatures={}, rev=0)
        elements, next_index = _number_elements(elements, previous)
        prev = previous.signatures if previous and previous.stamp and previous.query == scope else None
        rev = previous.rev if previous else 0
        if update_cache:
            _REV_SEQ += 1
            rev = _REV_SEQ

    lines: list[str] = []
    brief = activity.compact()
    repeat = (brief and diff and prev is not None and previous.title == title
              and previous.region == region)
    partial_tag = " partial=True" if partial else ""
    if scope:
        partial_tag += " filtered"
    unchanged = repeat and sig_map == prev and elements == previous.elements
    if unchanged:
        lines.append(f"hwnd={hwnd} rev={rev}{partial_tag} Diff=无变化")
    elif diff and prev is not None:
        added = [e for e in elements.values() if e["key"] not in prev]
        changed = [
            e for e in elements.values() if e["key"] in prev and prev[e["key"]] != sig_map[e["key"]]
        ]
        removed_keys = [k for k in prev if k not in sig_map]
        moved = [
            el for i, el in elements.items()
            if i in previous.elements and el["key"] in prev
            and prev[el["key"]] == sig_map[el["key"]]
            and (el.get("x"), el.get("y")) !=
            (previous.elements[i].get("x"), previous.elements[i].get("y"))
        ]
        if not added and not changed and not removed_keys and not moved and repeat:
            lines.append(f"hwnd={hwnd} rev={rev}{partial_tag} Diff=无变化")
        elif not added and not changed and not removed_keys and not moved:
            lines.append(f"Window={title!r} hwnd={hwnd} rev={rev}{partial_tag} Diff=无变化 (共 {len(elements)} 项)")
        else:
            delta = f"hwnd={hwnd} rev={rev}{partial_tag} Diff: +{len(added)} ~{len(changed)+len(moved)} -{len(removed_keys)}"
            lines.append(delta if repeat else f"Window={title!r} {delta} (共 {len(elements)} 项)")
            lines.extend(_rows(added[:80], "+ "))
            lines.extend(_rows(changed[:40], "~ "))
            if moved:
                lines.append("位置 " + " ".join(
                    f"#{e['index']}({e['x']},{e['y']})" for e in moved[:40]
                ))
                if len(moved) > 40:
                    lines.append("位置未列全，按编号操作或 diff=false 刷新。")
            if removed_keys:
                removed = set(removed_keys[:25])
                for i, e in previous.elements.items():
                    if e["key"] in removed:
                        lines.append(f"- #{i}" if brief else "- " + e["desc"])
            if len(added) > 80 or len(changed) > 40 or len(removed_keys) > 25:
                lines.append("增量未列全，按名称 query 或 diff=false 刷新。")
    else:
        lines.append(f"Window={title!r} hwnd={hwnd} rev={rev}{partial_tag} Full ({len(elements)} 项)")
        lines.extend(_rows(list(elements.values())[:120]))

    dt_ms = (time.perf_counter() - t0) * 1000
    settle_tag = f" Settled={settle_status}" if settle_status else ""
    warning = input_warning(hwnd)
    if warning:
        lines.append(warning)
    if brief:
        lines[0] += settle_tag
        if not repeat and region:
            lines[0] += " Region=" + ",".join(map(str, region))
    else:
        lines.append(f"Elapsed={dt_ms:.0f}ms{settle_tag} Region={region}")
    if vision_enabled and not (unchanged and previous.vision_enabled):
        lines.append("[Vision=ON]")
    if hint:
        lines.append(hint)
    if update_cache:
        snapshot = _WindowSnapshot(rev, sig_map, elements, next_index, title, region, scope,
                                   stamp, session, vision_enabled)
        if pending is not None:
            pending.append(snapshot)
        else:
            _publish_snapshot(hwnd, snapshot)
    return "\n".join(lines), hwnd, region


def _publish_image(key, signature):
    with _CACHE_LOCK:
        _IMAGE_BASELINES[key] = (signature, time.monotonic())
        _IMAGE_BASELINES.move_to_end(key)
        if len(_IMAGE_BASELINES) > _CACHE_LIMIT:
            _IMAGE_BASELINES.popitem(last=False)


def _inline_window(target, text_out, *, session, allow_diff, pending_image=None):
    """Unchanged-frame detection never substitutes for a new guarded window capture."""
    from windows_mcp.tools.batch import _encode_image_bytes

    region = target.rect
    img = window_capture.capture(target)
    if session:
        key = (session, target.key[0])
        signature = (target.key, target.title, img.mode, img.size, vision._pixel_hash(img))
        with _CACHE_LOCK:
            previous = _IMAGE_BASELINES.get(key)
        if (allow_diff and previous and signature == previous[0]
                and time.monotonic() - previous[1] < 30):
            return text_out + ("\nImg=无变化" if activity.compact() else "\nImg=无变化，diff=false 重取")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    encoded, out_fmt, scale_factor, out_size = _encode_image_bytes(
        buf.getvalue(), image_format="jpeg", jpeg_quality=75, inline_max_bytes=_DEFAULT_INLINE_MAX_BYTES
    )
    if len(encoded) > _DEFAULT_INLINE_MAX_BYTES:
        return f"{text_out}\nImgOmitted(编码后 {len(encoded)}B 超过硬上限 {_DEFAULT_INLINE_MAX_BYTES}B，请改用 Screenshot 指定完整窗口)"
    meta = (
        f"\nOrigin=({region[0]},{region[1]}) "
        f"WindowSize={img.width}x{img.height} Img={out_fmt.upper()} {out_size[0]}x{out_size[1]} ({len(encoded)}B) "
        f"Scale={scale_factor}"
    )
    result = [text_out + meta, Image(data=encoded, format=out_fmt)]
    if session:
        if pending_image is not None:
            pending_image.append((key, signature))
        else:
            _publish_image(key, signature)
    return result


def register(mcp, *, get_desktop, get_analytics):
    @mcp.tool(
        name="WindowState",
        description='Read a window by title, with incremental controls, selected state, revisioned indices and optional inline screenshot. window, diff, wait_settled, include_screenshot, [#idx], rev, Batch.',
        annotations=ToolAnnotations(
            title="WindowState",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    @with_analytics(get_analytics(), "WindowState-Tool", run_sync_in_thread=False)
    def window_state_tool(
        window: str | None = None,
        diff: bool | str | None = None,
        include_text: bool | str = True,
        include_screenshot: bool | str = False,
        wait_settled: bool | str = False,
        settle_timeout: float = 1.5,
        max_nodes: int = 240,
        query: str = "",
        excel_name: str | None = None,
        ctx: Context = None,
    ):
        global _LAST_HWND
        use_diff = True if diff is None else _as_bool(diff, "diff")
        want_text = _as_bool(include_text, "include_text")
        want_shot = _as_bool(include_screenshot, "include_screenshot")
        use_settle = _as_bool(wait_settled, "wait_settled")

        if excel_name is not None:
            if window or query or want_shot:
                raise ValueError("excel_name 仅用于独立同名预检，不能与 window、query、截图组合。")
            return excel_guard.preflight(excel_name)

        target = window_capture.bind(window) if want_shot else None
        pending = []
        pending_image = []
        vision_enabled = vision.status()["enabled"]
        if target:
            window = f"hwnd:{target.key[0]}"
        if want_text:
            try:
                text_out, hwnd, region = capture_window_state_text(
                    window,
                    diff=use_diff,
                    max_nodes=max_nodes,
                    wait_settled=use_settle,
                    settle_timeout=settle_timeout,
                    query=query,
                    capture_target=target,
                    pending=pending,
                    ctx=ctx,
                    vision_enabled=vision_enabled,
                    budget_reads=not want_shot,
                )
            except query_budget.QueryLimit as stop:
                # A rate-limited call may have skipped the normal UIA tree checkpoints.
                escape_guard.check()
                if activity.cancelled():
                    return "[CANCELLED] 已取消读取窗口。"
                activity.count("query_stops")
                return str(stop)
        else:
            t0 = time.perf_counter()
            hwnd, title, _ = resolve_window_hwnd(window)
            if target and (target.key[:4] != _state_stamp(hwnd, title) or target.title != title):
                raise RuntimeError("[TARGET_CHANGED] 窗口与截图绑定不一致。")
            region = target.rect if target else None
            dt_ms = (time.perf_counter() - t0) * 1000
            text_out = f"Window={title!r} hwnd={hwnd}\nElapsed={dt_ms:.0f}ms Region={region}"

            warning = input_warning(hwnd)
            if warning:
                text_out += "\n" + warning
            if vision_enabled:
                text_out += "\n[Vision=ON]"
        result = text_out
        if want_shot:
            session = pending[0].session if pending else vision._session_key(ctx)
            result = _inline_window(
                target, text_out, session=None if session is vision._LOCAL_SESSION else session,
                allow_diff=diff is not None and use_diff, pending_image=pending_image,
            )
        # Do not advance the delivered revision when window capture fails.
        if pending:
            _publish_snapshot(hwnd, pending[0])
        else:
            with _CACHE_LOCK:
                _LAST_HWND = hwnd
        if pending_image:
            _publish_image(*pending_image[0])
        return result
