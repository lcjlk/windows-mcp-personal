"""Identity-bound WindowState and WaitFor. No live window or physical input."""
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

from windows_mcp.tools import input as actions, window_state as state


@pytest.mark.parametrize("title,expected,ready", [
    ("Opening - Microsoft Excel", "Excel", False),
    ("正在打开… - Excel", "Excel", False),
    ("Microsoft Excel 正在启动…", "Excel", False),
    ("正在加载 - WORD", "Word", False),
    ("Starting PowerPoint...", "PowerPoint", False),
    ("Excel", "Excel", True),
    ("Book1 - Excel", "Excel", True),
    ("Opening.xlsx - Excel", "Excel", True),
    ("Opening Balance - Word", "Word", True),
    ("正在打开 - 记事本", "记事本", True),
])
def test_office_load_marker(title, expected, ready):
    desktop = SimpleNamespace(active_window=SimpleNamespace(name=title))
    assert actions._matches_wait_condition(desktop, "active_window", None, expected)[0] is ready


@pytest.fixture
def lookup(monkeypatch):
    hit = dict(hwnd=42, title="Office", pid=17, rect=(0, 0, 60, 50))
    find = Mock()
    waits = []
    monkeypatch.setattr(state, "find_matching_windows", find)
    monkeypatch.setattr(state, "_get_window_pid", lambda hwnd: 17)
    monkeypatch.setattr(state.escape_guard, "check", lambda: None)
    monkeypatch.setattr(state.activity, "cancelled", lambda: False)
    monkeypatch.setattr(state, "time", SimpleNamespace(sleep=waits.append))
    return find, hit, waits


def test_title_arrives_and_poll_limit(lookup):
    find, hit, waits = lookup
    find.side_effect = [[], [], [hit]]
    assert state.resolve_window_hwnd("Office")[0] == 42
    assert sum(waits) <= .12
    waits.clear()
    find.side_effect = None
    find.return_value = []
    with pytest.raises(RuntimeError, match="未找到"):
        state.resolve_window_hwnd("Office")
    assert len(waits) == 3 and sum(waits) <= .12


def test_hwnd_ambiguity_and_pid_mismatch_never_retried(lookup):
    find, hit, waits = lookup
    find.side_effect = [[], [hit, dict(hit, hwnd=43)], [dict(hit, pid=18)]]
    for name, error in [("hwnd:42", "未找到"), ("Office", "AMBIGUOUS"), ("Office", "TARGET_CHANGED")]:
        with pytest.raises(RuntimeError, match=error):
            state.resolve_window_hwnd(name)
    assert not waits


def test_poll_escape_not_swallowed(lookup, monkeypatch):
    find, hit, waits = lookup
    find.side_effect = [[], [hit]]
    monkeypatch.setattr(state.escape_guard, "check", Mock(side_effect=state.EscapeAbortedError()))
    with pytest.raises(state.EscapeAbortedError):
        state.get_cached_element(0, window="Office")
    assert not waits and find.call_count == 1


@pytest.fixture
def window(monkeypatch):
    win = SimpleNamespace(stamp=(42, 17, 200, 8192), title="Office", regions=[])
    monkeypatch.setattr(state, "_CACHE", OrderedDict())
    monkeypatch.setattr(state, "_LAST_HWND", None)
    monkeypatch.setattr(state, "_REV_SEQ", 0)
    monkeypatch.setattr(state, "input_warning", lambda hwnd: "")
    monkeypatch.setattr(state, "_get_window_title", lambda hwnd: win.title)
    monkeypatch.setattr(state.focus_recovery, "window_stamp", lambda hwnd: win.stamp)
    monkeypatch.setattr(state, "resolve_window_hwnd", lambda name: (42, win.title, (0, 0, 2, 2)))
    monkeypatch.setattr(state, "get_window_capture_region", win.regions.append)
    monkeypatch.setattr(state, "_extract_settled_tree", lambda hwnd, **kw: (
        {0: dict(key="ok", desc="[#0] OK", name="OK", x=1, y=2)}, {"ok": "OK"}, "", False))
    monkeypatch.setenv("WINDOWS_MCP_COMPACT", "1")
    return win


@pytest.mark.parametrize("replace", ["pid", "birth", "name", "integrity"])
def test_same_title_cache_cannot_cross_identities(window, replace):
    capture = state.capture_window_state_text
    assert "Full" in capture("Office")[0]
    assert window.regions == ["hwnd:42"]
    assert state.get_cached_element(0, rev=1)
    if replace == "name":
        window.title = "Book2"
    else:
        parts = list(window.stamp)
        parts[{"pid": 1, "birth": 2, "integrity": 3}[replace]] += 1
        window.stamp = tuple(parts)
    assert state.get_cached_element(0, rev=1) is None
    assert state.get_last_rev(42) == 0
    fresh = capture("hwnd:42")[0]
    assert "Full" in fresh and "[#1]" in fresh
    assert state.get_cached_element(0) is None and state.get_cached_element(1, rev=2)
    assert capture("hwnd:42")[0] == "hwnd=42 rev=3 Diff=无变化"
    assert state.get_cached_element(1, rev=2) is None


def test_switch_during_read_refuses_delivery(window, monkeypatch):
    monkeypatch.setattr(state.focus_recovery, "window_stamp", Mock(
        side_effect=[window.stamp, (42, 17, 201, 8192)]))
    with pytest.raises(RuntimeError, match="TARGET_CHANGED"):
        state.capture_window_state_text("Office")
    assert not state._CACHE


def test_unchanged_image_only_if_explicit_same_session_same_pixels(monkeypatch):
    frame = Image.new("RGB", (80, 50), "white")
    target = state.window_capture.Target((42, 17, 200, 8192, 10, 5, 90, 55), "Office")
    capture = Mock(return_value=frame)
    now = [0]
    monkeypatch.setattr(state, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(state, "_IMAGE_BASELINES", OrderedDict())
    monkeypatch.setattr(state.window_capture, "capture", capture)

    def shot(win=target, session="first", diff=True):
        return state._inline_window(win, "text", session=session, allow_diff=diff)

    assert "Origin=(10,5)" in shot()[0]
    assert "Img=无变化" in shot()
    assert isinstance(shot(diff=False), list)
    assert isinstance(shot(session="second"), list)
    assert isinstance(shot(session=None), list)
    frame.putpixel((79, 49), (254, 255, 255))
    assert isinstance(shot(), list)
    now[0] = 31
    assert isinstance(shot(), list)
    assert isinstance(shot(state.window_capture.Target(target.key, "Book2")), list)
    moved = state.window_capture.Target((42, 17, 200, 8192, 20, 5, 100, 55), "Book2")
    assert isinstance(shot(moved), list)
    replacement = state.window_capture.Target((42, 17, 201, 8192, 20, 5, 100, 55), "Book2")
    assert isinstance(shot(replacement), list)
    assert "Img=无变化" in shot(replacement)
    assert capture.call_count == 11


def test_omission_not_counted_as_delivered(monkeypatch):
    from windows_mcp.tools import batch

    target = state.window_capture.Target((42, 17, 200, 8192, 10, 5, 90, 55), "Office")
    monkeypatch.setattr(state, "_IMAGE_BASELINES", OrderedDict())
    monkeypatch.setattr(state.window_capture, "capture", lambda t: Image.new("RGB", (80, 50)))
    monkeypatch.setattr(batch, "_encode_image_bytes", lambda *args, **kwargs:
                        (b"a" * 8001, "jpeg", 1, (80, 50)))
    for _ in range(2):
        assert "ImgOmitted" in state._inline_window(target, "text", session="first", allow_diff=True)
    assert not state._IMAGE_BASELINES


def test_delivery_defaults_and_failed_capture_rollback(window, monkeypatch):
    from windows_mcp import vision

    frame = Image.new("RGB", (80, 50), "white")
    target = state.window_capture.Target((*window.stamp, 10, 5, 90, 55), window.title)
    renderer = Mock(return_value=frame)
    monkeypatch.setattr(state, "_IMAGE_BASELINES", OrderedDict())
    monkeypatch.setattr(state.window_capture, "bind", lambda w: target)
    monkeypatch.setattr(state.window_capture, "capture", renderer)
    monkeypatch.setattr(vision, "status", lambda: {"enabled": False})
    registry = {}
    server = SimpleNamespace(tool=lambda **kwargs: lambda fn: registry.update(
        {kwargs["name"]: fn.__wrapped__}))
    state.register(server, get_desktop=None, get_analytics=lambda: None)
    context = SimpleNamespace(session_id="one")

    def shot(**kwargs):
        return registry["WindowState"](window="hwnd:42", include_screenshot=True, ctx=context, **kwargs)

    assert "Full" in shot()[0] and "Diff=无变化" in shot()[0]
    assert "Img=无变化" in shot(diff="true")
    assert "Full" in shot(diff=False)[0]
    assert state.get_last_rev(42) == 4
    renderer.side_effect = RuntimeError("invalid image")
    with pytest.raises(RuntimeError, match="invalid image"):
        shot()
    assert state.get_last_rev(42) == 4
    assert not window.regions
    window.stamp = (42, 17, 201, 8192)
    for include_text in (False, True):
        with pytest.raises(RuntimeError, match="TARGET_CHANGED"):
            shot(include_text=include_text)
    assert renderer.call_count == 5
