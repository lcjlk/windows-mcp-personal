from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from windows_mcp.desktop import text_finder as finder, virtual_pointer as vp
from windows_mcp.tools import batch, window_state as state


@pytest.fixture(autouse=True)
def local(monkeypatch):
    monkeypatch.setenv("WINDOWS_MCP_COMPACT", "1")
    monkeypatch.setenv("WINDOWS_MCP_POINTER", "virtual")
    monkeypatch.setattr(vp, "_position", None)
    monkeypatch.setattr(vp, "_window", lambda point: 42)
    monkeypatch.setattr(vp.activity, "pointer", lambda *args, **kwargs: None)
    monkeypatch.setattr(vp.win32gui, "GetForegroundWindow", lambda: 42)
    monkeypatch.setattr(finder.escape_guard, "check", lambda: None)
    monkeypatch.setattr(state, "_CACHE", OrderedDict())
    monkeypatch.setattr(state, "_LAST_HWND", None)
    monkeypatch.setattr(state, "_REV_SEQ", 0)
    monkeypatch.setattr(state, "resolve_window_hwnd", lambda w: (42, "Example", None))
    monkeypatch.setattr(state, "_state_stamp", lambda hwnd, title: (hwnd, 101, 200, 8192))
    monkeypatch.setattr(state, "get_window_capture_region", lambda w: [0, 0, 400, 200])
    monkeypatch.setattr(state, "input_warning", lambda hwnd: "")


def button(number, x, name="OK"):
    pattern = SimpleNamespace(Invoke=Mock(return_value=True))
    return SimpleNamespace(
        Name=name, IsEnabled=True, GetRuntimeId=lambda: [1, number],
        ControlTypeName="ButtonControl", GetChildren=lambda: [],
        GetInvokePattern=lambda: pattern,
        BoundingRectangle=SimpleNamespace(left=x-10, top=0, right=x+10, bottom=20),
    )


def mount(monkeypatch, controls):
    root = button(99, 0, "")
    root.GetChildren = lambda: controls
    monkeypatch.setattr(vp.uia, "ControlFromHandle", lambda hwnd: root)
    monkeypatch.setattr(vp.uia, "ControlFromPoint", lambda x, y: next(
        (c for c in controls if c.BoundingRectangle.left <= x < c.BoundingRectangle.right), None))


def test_numbers_survive_insert_remove_move(monkeypatch):
    controls = [button(1, 20), button(2, 50)]
    mount(monkeypatch, controls)
    capture = state.capture_window_state_text
    full = capture()[0]
    controls.insert(0, button(3, 80))
    delta = capture()[0]
    assert "#2" in delta and "#0" in full
    assert state.get_cached_element(1)["key"] == "rid:1.2"
    assert state.get_cached_element(1, rev=1) is None
    controls.pop(1)
    controls[1] = button(2, 100)
    delta = capture()[0]
    assert "- #0" in delta and "#1(100,10)" in delta
    assert state.get_cached_element(0) is None
    controls.insert(0, button(4, 20))
    assert "#3" in capture()[0]
    monkeypatch.setattr(state, "input_warning", lambda hwnd: "BLOCKED")
    assert capture()[0] == "hwnd=42 rev=5 Diff=无变化\nBLOCKED"
    monkeypatch.setenv("WINDOWS_MCP_COMPACT", "0")
    assert "Elapsed=" in capture()[0]


def test_moved_button_reacquired_no_stale_dispatch(monkeypatch):
    left, right = button(1, 20), button(2, 50)
    controls = [left, right]
    mount(monkeypatch, controls)
    state.capture_window_state_text()
    target = state.get_cached_element(0)
    left.BoundingRectangle, right.BoundingRectangle = right.BoundingRectangle, left.BoundingRectangle
    p = vp.locate_cached(target)
    assert p == (50, 10)
    vp.click(p, "left", 1, target=target)
    left.GetInvokePattern().Invoke.assert_called_once()
    right.GetInvokePattern().Invoke.assert_not_called()
    left.Name = "Other"
    with pytest.raises(vp.Unavailable):
        vp.click(p, "left", 1, target=target)
    with pytest.raises(vp.Unavailable):
        vp.locate_cached(target)
    left.GetInvokePattern().Invoke.assert_called_once()


def test_duplicate_names_and_no_fallback_on_failed_invoke(monkeypatch):
    controls = [button(1, 20), button(2, 50), button(3, 80, "OK plus")]
    mount(monkeypatch, controls)
    with pytest.raises(vp.Unavailable, match="index"):
        finder.uia_action_by_text("OK", hwnd=42, index=None)
    assert finder.uia_action_by_text("OK", hwnd=42, index=1)["x"] == 50
    controls[1].GetInvokePattern().Invoke.assert_called_once()
    controls[0].GetInvokePattern().Invoke.return_value = False
    with pytest.raises(vp.Unavailable, match="勿重试"):
        finder.uia_action_by_text("OK", hwnd=42, index=0)
    controls[0].GetInvokePattern().Invoke.assert_called_once()
    assert finder.find_text("OK", hwnd=42, index=-1)["x"] == 80


def test_brief_click_acknowledgments():
    notes = ["1. click_idx(#0)", "2. #1 已重定位 (50, 10)", "3. skipped",
             "4. FAILED(click_idx): stale", "5. YIELD: focus"]
    assert batch._brief_details([{"op": "click_idx"}] * 5, notes) == notes[1:]


def test_query_changes_do_not_hide_unfiltered_controls(monkeypatch):
    mount(monkeypatch, [button(1, 20, "Name"), button(2, 50, "Save")])
    capture = state.capture_window_state_text
    subset = capture(query="sav")[0]
    assert "Save" in subset and "Name" not in subset and "filtered" in subset
    assert "Diff=无变化" in capture(query="SAV")[0]
    assert state.get_cached_element(1)["name"] == "Save"
    full = capture()[0]
    assert "Full" in full and "Name" in full and "Save" in full
    assert state.get_cached_element(1)["name"] == "Save"
    assert "Full (0 项)" in capture(query="not here")[0]
    assert state.get_cached_element(1) is None
