"""No live inputs. Verify that recovery never authorizes a different window."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from windows_mcp.desktop import focus_recovery as focus, virtual_pointer as vp, window_capture as cap
from windows_mcp.tools import batch


def test_detail_view_rechecks_same_row_and_never_probes_by_click(monkeypatch):
    row = dict(hwnd=11, x=500, y=52, enabled=True, type="ListItem", key="rid:5",
               name="demo", bounds=(100, 40, 900, 64))
    monkeypatch.setattr(vp.win32gui, "GetForegroundWindow", lambda: 11)
    monkeypatch.setattr(vp, "_window", lambda pt: 11)
    item = SimpleNamespace(ControlTypeName="ListItemControl", Name="demo",
                           IsEnabled=True, GetRuntimeId=lambda: [5])
    other = SimpleNamespace(ControlTypeName="ListItemControl", Name="demo",
                            IsEnabled=True, GetRuntimeId=lambda: [7])
    monkeypatch.setattr(vp.uia, "ControlFromPoint", lambda x, y: item if x == 124 else other)
    assert vp.locate_cached(row) == (124, 52)
    monkeypatch.setattr(vp, "_window", lambda pt: 12)
    with pytest.raises(vp.Unavailable):
        vp.locate_cached(row)


@pytest.mark.parametrize("reason", ["still_open", "no_prior_binding", "explicit_expect", "no_owner"])
def test_implicit_return_needs_confirmed_owner(monkeypatch, reason):
    owner = (12, 55, 7, 2)
    s = SimpleNamespace(target=((11, 55, 7, 2), "Dialog"), parent=None if reason == "no_owner" else owner)
    cfg = dict(focus=s, explicit_expect=reason == "explicit_expect",
               window_history=set() if reason == "no_prior_binding" else {owner})
    monkeypatch.setattr(focus.gui, "IsWindowVisible", lambda h: reason == "still_open")
    monkeypatch.setattr(batch, "_await_window", Mock(side_effect=AssertionError))
    batch._follow_closed_dialog(cfg)
    assert "returned_owner" not in cfg


def test_owner_recycled_even_with_same_title(monkeypatch):
    s = SimpleNamespace(target=((11, 55, 7, 2), "Dialog"), parent=(12, 55, 7, 2),
                        checkpoint=Mock(), pin=Mock())
    monkeypatch.setattr(batch, "find_matching_windows", lambda n: [dict(hwnd=12, title="same")])
    monkeypatch.setattr(batch.ctypes.windll.user32, "GetForegroundWindow", lambda: 12)
    monkeypatch.setattr(focus.gui, "IsWindowVisible", lambda h: h == 12)
    monkeypatch.setattr(focus.gui, "IsWindowEnabled", lambda h: True)
    monkeypatch.setattr(focus.gui, "IsIconic", lambda h: False)
    monkeypatch.setattr(focus, "window_key", lambda h: ((12, 55, 8, 2), "same"))
    with pytest.raises(focus.StopFocus, match="TARGET_CHANGED"):
        batch._await_window(dict(focus=s), dict(op="await_parent"))
    s.pin.assert_not_called()


def test_stable_render_waits_for_visual_update_without_tree(monkeypatch):
    frames = [Image.new("RGB", (510, 290), c) for c in ("white", "white", "green", "green", "green")]
    render = Mock(side_effect=frames)
    monkeypatch.setattr(cap, "_render", render)
    monkeypatch.setattr(batch.escape_guard, "check", lambda: None)
    target = cap.Target((11, 1, 2, 3, 0, 0, 510, 290), "parent", 1.5)
    assert cap.capture(target) is frames[-1]
    assert render.call_count == 5


def test_hwnd_step_only_resolves_once(monkeypatch):
    s = Mock()
    lookup = Mock(return_value=[dict(hwnd=7)])
    monkeypatch.setattr(batch, "find_matching_windows", lookup)
    monkeypatch.setattr(batch.ctypes.windll.user32, "GetForegroundWindow", lambda: 7)
    batch._before_step(dict(focus=s, expect_window="hwnd:7"), dict(op="shortcut"), 1)
    lookup.assert_called_once_with("hwnd:7")
    s.before.assert_called_once_with(7, "shortcut")


def test_switch_does_not_retry_input_or_accept_changed_title(monkeypatch):
    clock = SimpleNamespace(now=0.)
    monkeypatch.setattr(focus, "time", SimpleNamespace(monotonic=lambda: clock.now,
        sleep=lambda t: setattr(clock, "now", clock.now + t)))
    monkeypatch.setattr(focus, "window_stamp", lambda h: (h, 3, 4, 5))
    monkeypatch.setattr(focus, "input_warning", lambda h: "")
    monkeypatch.setattr(focus.gui, "GetWindowText", lambda h: "new" if clock.now >= 3 else "old")
    monkeypatch.setattr(focus.gui, "IsWindowVisible", lambda h: True)
    monkeypatch.setattr(focus.gui, "IsWindowEnabled", lambda h: True)
    monkeypatch.setattr(focus.gui, "GetForegroundWindow", lambda: 14)
    monkeypatch.setattr(focus.gui, "IsIconic", lambda h: True)
    monkeypatch.setattr(focus, "idle", lambda: True)
    monkeypatch.setattr(focus, "activate", Mock(return_value=False))
    monkeypatch.setenv("WINDOWS_MCP_CLIENT", "off")
    s = focus.Session(Mock(), Mock())
    with pytest.raises(focus.StopFocus, match="TARGET_CHANGED"):
        s.switch_to(11, "old", "switch")
    assert s.budget == pytest.approx(12)
    assert focus.activate.call_count == 1
