import ctypes
from unittest.mock import Mock

import pytest

from windows_mcp.desktop import control, control_hooks, focus_recovery
from windows_mcp.tools import batch


@pytest.mark.parametrize("state", ["ready", "ai", "user"])
def test_shared_motion_does_not_claim_or_extend_control(monkeypatch, state):
    monkeypatch.setenv("WINDOWS_MCP_COOPERATIVE", "1")
    monkeypatch.setattr(control._user32, "CallNextHookEx", lambda *args: 0)
    monkeypatch.setattr(control_hooks, "_read_raw_mouse", lambda _: (1, 3000, 2000))
    owner = control.ControlCoordinator()
    owner._state = state
    owner._suppress = state == "ai"
    owner._queue = Mock()
    owner.input_ledger.block_new = Mock()
    data = control._MouseHookData()
    for x in (0, 1, 1000, 1000, 0):
        data.pt.x = x
        assert owner._physical_mouse(0, 0x200, ctypes.addressof(data)) == 0
        owner._raw_input(1)
    assert owner._last_physical_event == 0 and not owner._fast_takeover
    assert owner._suppress == (state == "ai")
    owner._queue.assert_not_called()
    owner.input_ledger.block_new.assert_not_called()


@pytest.mark.parametrize("kind", ["mouse", "wheel", "key", "escape", "injected"])
def test_user_input_passes_through_and_preempts(monkeypatch, kind):
    monkeypatch.setenv("WINDOWS_MCP_COOPERATIVE", "1")
    monkeypatch.setattr(control._user32, "CallNextHookEx", lambda *args: 0)
    owner = control.ControlCoordinator()
    owner._state = "ai"
    owner._suppress = True
    owner._queue = Mock()
    owner.input_ledger.block_new = Mock()
    if kind in ("mouse", "wheel"):
        data = control._MouseHookData()
        owner._last_point = (0, 0)
        data.pt.x = int(kind == "mouse")
        rc = owner._physical_mouse(0, 0x201 if kind == "mouse" else 0x20A, ctypes.addressof(data))
    else:
        data = control._KeyHookData()
        data.vkCode = 27 if kind == "escape" else 65
        data.flags = 16 if kind == "injected" else 0
        rc = owner._physical_key(0, 0x100, ctypes.addressof(data))
    assert rc == 0
    if kind != "escape":
        assert owner._suppress and not owner._fast_takeover
        owner.input_ledger.block_new.assert_not_called()
        assert bool(owner.shared_input_at) == (kind != "injected")
        assert owner._last_physical_event == 0
    else:
        assert owner._fast_takeover and not owner._suppress
        owner.input_ledger.block_new.assert_called_once()
        owner._queue.assert_any_call(("hotkey",))


def test_shared_chord_no_longer_exits(monkeypatch):
    monkeypatch.setenv("WINDOWS_MCP_COOPERATIVE", "1")
    monkeypatch.setattr(control._user32, "CallNextHookEx", lambda *args: 0)
    owner = control.ControlCoordinator()
    owner._state = "ai"
    owner._suppress = True
    owner._queue = Mock()
    for vk in (0x11, 0x12, 0x10, 0x08):
        data = control._KeyHookData()
        data.vkCode = vk
        assert owner._physical_key(0, 0x100, ctypes.addressof(data)) == 0
    assert owner._suppress and not owner._fast_takeover
    assert owner.shared_input_at and not owner._quarantine
    owner._queue.assert_not_called()


def test_cooperative_notice(monkeypatch):
    from windows_mcp.desktop import control_overlay_art as art
    monkeypatch.setenv("WINDOWS_MCP_COOPERATIVE", "1")
    monkeypatch.setattr(art.text_language, "gui_tag", lambda: "zh-CN")
    words = art._notice_text()
    assert words["hint"] == "按 Esc 退出操控" and not words["mouse_hint"]
    width, height, pixels = art._notice_bitmap(1920)
    assert height == 42 and len(pixels) == width*height*4


@pytest.mark.parametrize("explicit", [False, True])
def test_rebind(monkeypatch, explicit):
    monkeypatch.setattr(batch.ctypes.windll.user32, "GetForegroundWindow", lambda: 11)
    monkeypatch.setattr(batch, "input_warning", lambda hwnd: None)
    cfg = dict(focus=Mock(), default_window="A", expect_window="A", explicit_expect=explicit)
    batch._bind_foreground(cfg, 11, "B")
    assert cfg["default_window"] == "B"
    assert cfg["expect_window"] == ("A" if explicit else "B")
    cfg["focus"].pin.assert_called_once_with(11)


@pytest.mark.parametrize("duplicate", [False, True])
def test_reject_ambiguous_or_wrong_process(monkeypatch, duplicate):
    session = Mock(target=((11, 1, 2, 3), "A"))
    monkeypatch.setattr(batch.ctypes.windll.user32, "GetForegroundWindow", lambda: 12)
    monkeypatch.setattr(batch, "find_matching_windows",
                        lambda name: [dict(title=name, hwnd=12)] * (2 if duplicate else 1))
    monkeypatch.setattr(focus_recovery, "window_key", lambda hwnd: ((hwnd, 8, 9, 3), "B"))
    with pytest.raises(focus_recovery.StopFocus, match="WINDOW_AMBIGUOUS" if duplicate else "TARGET_CHANGED"):
        batch._await_window(dict(focus=session), dict(name="B"))
    session.pin.assert_not_called()

def test_rotation_and_capture_during_held_click(monkeypatch):
    import threading
    import time
    monkeypatch.setenv("WINDOWS_MCP_COOPERATIVE", "1")
    owner = control.ControlCoordinator()
    owner._state = "ready"
    token = owner.begin_call("Batch")
    owner._rotating = True
    threading.Timer(.02, setattr, args=(owner, "_rotating", False)).start()
    owner.checkpoint(token)
    capture = owner.pause_for_capture()
    owner.shared_input_at = time.monotonic()
    owner._mouse_down.add(1)
    owner.resume_after_capture(capture, restored=True)
    owner.checkpoint(token)
    owner.release()
    with pytest.raises(control.ControlBlocked, match="ownership"):
        owner.checkpoint(token)


def test_coop_esc_serial(monkeypatch):
    from windows_mcp.desktop.text_finder import EscapeGuard
    monkeypatch.setenv("WINDOWS_MCP_COOPERATIVE", "1")
    monkeypatch.setattr(control._user32, "CallNextHookEx", lambda *args: 0)
    owner = control.ControlCoordinator()
    monkeypatch.setattr(control, "_controller", owner)
    owner._state = "ready"
    owner._key_hook = 1
    owner.begin_call("Batch")
    guard = EscapeGuard()
    assert not guard.reset()
    data = control._KeyHookData()
    data.vkCode = 27
    data.flags = 16
    owner._physical_key(0, 0x100, ctypes.addressof(data))
    assert not guard.pressed() and not owner._fast_takeover
    guard.mark_ai_esc()
    data.flags = 0
    owner._physical_key(0, 0x100, ctypes.addressof(data))
    owner._physical_key(0, 0x101, ctypes.addressof(data))
    assert guard.pressed() and owner._fast_takeover


def test_duplicate_rename_keeps_identity(monkeypatch):
    session = Mock(target=((11, 1, 2, 3), "A"))
    monkeypatch.setattr(batch.ctypes.windll.user32, "GetForegroundWindow", lambda: 11)
    monkeypatch.setattr(batch, "input_warning", lambda hwnd: None)
    monkeypatch.setattr(batch, "find_matching_windows",
                        lambda name: [dict(title=name, hwnd=h) for h in (11, 13)])
    monkeypatch.setattr(focus_recovery, "window_key", lambda hwnd: ((hwnd, 1, 2, 3), "B"))
    cfg = dict(focus=session)
    batch._await_window(cfg, dict(name="B"))
    assert cfg["default_window"] == cfg["expect_window"] == "hwnd:11"


def test_groups_preflight():
    assert batch._parse_steps([[{"op":"wait"}]]) == [{"op":"wait"}]
    with pytest.raises(ValueError, match=r"steps\[1\].then: steps\[0\]\[0\]"):
        batch._parse_steps([{"op":"wait"}, {"op":"if_text","then":[["bad"]]}])
