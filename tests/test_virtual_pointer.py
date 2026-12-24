from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from windows_mcp.desktop import virtual_pointer as vp
from windows_mcp.desktop.service import Desktop
from windows_mcp.tools import batch
from windows_mcp.uia import core


_real_window = vp._window


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setenv("WINDOWS_MCP_POINTER", "virtual")
    monkeypatch.setattr(vp, "_position", None)
    monkeypatch.setattr(vp, "_window", lambda p: 42)
    monkeypatch.setattr(vp.activity, "pointer", lambda *args, **kwargs: None)


def test_default_export_mode_guard(monkeypatch):
    monkeypatch.setattr(core.ctypes.windll.user32, "SetCursorPos", Mock(side_effect=AssertionError))
    monkeypatch.setattr(core.ctypes.windll.user32, "mouse_event", Mock(side_effect=AssertionError))
    monkeypatch.setattr(core.ctypes.windll.user32, "SendInput", Mock(side_effect=AssertionError))
    for action in (
        lambda: core.SetCursorPos(10, 20),
        lambda: core.mouse_event(0, 0, 0, 0, 0),
        lambda: core.SendInput(SimpleNamespace(type=0)),
    ):
        with pytest.raises(RuntimeError, match="VIRTUAL_POINTER"):
            action()
    monkeypatch.setenv("WINDOWS_MCP_POINTER", "typo")
    assert vp.enabled()
    monkeypatch.setenv("WINDOWS_MCP_POINTER", "system")
    assert not vp.enabled()


@pytest.mark.parametrize("button,count", [("left", 0), ("left", 3), ("right", 1), ("middle", 1)])
def test_unsupported_click(button, count):
    with pytest.raises(vp.Unavailable):
        vp.click((10, 20), button, count)


def test_no_drag_or_unbound_scroll():
    with pytest.raises(vp.Unavailable):
        batch._fast_drag(None, None, {}, 0)
    with pytest.raises(vp.Unavailable):
        Desktop.drag(None, (0, 0))
    with pytest.raises(vp.Unavailable):
        vp.scroll(None, "vertical", "down", 1, lambda: None)


def test_native_click_once_no_second_attempt(monkeypatch):
    action = Mock(return_value=False)
    ctrl = SimpleNamespace(
        IsEnabled=True,
        ControlTypeName="ButtonControl",
        GetInvokePattern=lambda: SimpleNamespace(Invoke=action),
    )
    monkeypatch.setattr(vp.uia, "ControlFromPoint", lambda x, y: ctrl)
    with pytest.raises(vp.Unavailable):
        vp.click((1, 2), "left", 1)
    action.assert_called_once_with(waitTime=0)


def test_scroll_keeps_private_coordinates_and_rechecks_window(monkeypatch):
    scroll = Mock(return_value=True)
    pattern = SimpleNamespace(VerticallyScrollable=True, Scroll=scroll)
    control = SimpleNamespace(IsEnabled=True, GetScrollPattern=lambda: pattern)
    monkeypatch.setattr(vp.uia, "ControlFromPoint", lambda x, y: control)
    vp.mark(5, 8)
    vp.scroll(None, "vertical", "down", 2, lambda: None)
    assert scroll.call_count == 2
    monkeypatch.setattr(vp, "_window", lambda p: 91)
    with pytest.raises(vp.Unavailable):
        vp.scroll(None, "vertical", "down", 2, lambda: None)
    assert scroll.call_count == 2


def test_physical_drag_has_priority(monkeypatch):
    monkeypatch.setattr(
        vp.ctypes.windll.user32, "GetAsyncKeyState", lambda k: 0x8000 if k == 1 else 0
    )
    with pytest.raises(vp.Unavailable):
        vp.check_buttons()


def test_user_text_never_overwritten_implicitly(monkeypatch):
    pattern = SimpleNamespace(Value="previous", IsReadOnly=False, SetValue=Mock())
    control = SimpleNamespace(IsEnabled=True, IsPassword=False, GetValuePattern=lambda: pattern)
    monkeypatch.setattr(vp.uia, "ControlFromPoint", lambda x, y: control)
    with pytest.raises(vp.Unavailable):
        vp.write((1, 2), "new", False, "idle", False)
    pattern.SetValue.assert_not_called()


def test_foreground_and_occlusion_guard(monkeypatch):
    monkeypatch.setattr(vp, "check_buttons", lambda: None)
    monkeypatch.setattr(vp.win32gui, "WindowFromPoint", lambda pt: 33)
    monkeypatch.setattr(vp.win32gui, "GetForegroundWindow", lambda: 31)
    monkeypatch.setattr(vp.win32gui, "GetAncestor", lambda h, flag: 32)
    with pytest.raises(vp.Unavailable):
        _real_window((20, 30))


def test_admin_mouse_helpers_refuse_virtual_mode():
    from windows_mcp.desktop.window_access import request_pointer, session_request

    with pytest.raises(vp.Unavailable):
        request_pointer(1, [])
    with pytest.raises(vp.Unavailable):
        session_request("pointer_begin", 1)


def test_batch_coord_paste_uses_direct_field_only(monkeypatch):
    desktop = Mock()
    monkeypatch.setattr(batch, "_sleep_interruptible", lambda seconds: None)
    monkeypatch.setattr(vp.uia, "SetClipboardText", Mock(side_effect=AssertionError))
    assert "UIA" in batch._paste_text(
        desktop, Mock(), {"loc": [20, 30], "text": "demo", "clear": True}, 0
    )
    desktop.type.assert_called_once_with(loc=(20, 30), text="demo", clear=True, press_enter=False)
    desktop.shortcut.assert_not_called()


def test_item_open_once_and_reject_button(monkeypatch):
    invoke = Mock(return_value=True)
    ctrl = SimpleNamespace(IsEnabled=True, IsOffscreen=False, Name="item",
        ControlTypeName="ListItemControl", GetRuntimeId=lambda: [5, 1],
        GetInvokePattern=lambda: SimpleNamespace(Invoke=invoke))
    monkeypatch.setattr(vp.uia, "ControlFromPoint", lambda *args: ctrl)
    assert vp.click((10, 20), "left", 2) == "DoubleClick(Invoke)"
    ctrl.ControlTypeName = "ButtonControl"
    with pytest.raises(vp.Unavailable):
        vp.click((10, 20), "left", 2)
    invoke.assert_called_once_with(waitTime=0)
