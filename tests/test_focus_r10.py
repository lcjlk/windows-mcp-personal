"""Synthetic clocks, hook data and Win32 answers. No OS input or actual windows."""

import ctypes
from collections import deque
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest

from windows_mcp.desktop import control, control_hooks, focus_recovery as focus


@pytest.fixture
def sim(monkeypatch):
    monkeypatch.setenv("WINDOWS_MCP_COOPERATIVE", "1")
    monkeypatch.setenv("WINDOWS_MCP_CLIENT", "off")
    monkeypatch.delenv("WINDOWS_MCP_WAIT_MODE", raising=False)
    owner = control.ControlCoordinator()
    owner._state = "ai"
    owner._suppress = True
    owner._active_calls = owner._mouse_hook = owner._key_hook = 1
    owner.checkpoint_current = Mock()
    s = Obj(now=10., owner=owner, fg=8, attempts=[], queue=[], tick=10000, held=False)

    def key(flags=0, vk=18):
        d = control._KeyHookData()
        d.time = s.tick = round(s.now * 1000)
        d.vkCode, d.flags = vk, flags
        owner._physical_key(0, 0x101 if flags & 0x80 else 0x100, ctypes.addressof(d))

    def mouse(event=0x200, flags=0):
        d = control._MouseHookData()
        d.time = s.tick = round(s.now * 1000)
        d.pt.x, d.pt.y, d.flags = 317, 241, flags
        owner._physical_mouse(0, event, ctypes.addressof(d))

    def sleep(n):
        end = s.now + n
        while s.queue and s.queue[0][0] <= end:
            s.now, fn = s.queue.pop(0)
            fn()
        s.now = end

    def show(hwnd):
        s.attempts.append(s.now)
        s.fg = hwnd

    clock = Obj(sleep=sleep, monotonic=lambda: s.now)
    for module in (focus, control_hooks, control):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(focus, "_events", deque(maxlen=64))
    monkeypatch.setattr(focus, "cancel_pending", lambda: None)
    monkeypatch.setattr(focus, "window_key", lambda hwnd: ((hwnd, 4, 5, 6), "demo"))
    monkeypatch.setattr(focus, "input_warning", lambda hwnd: "")
    monkeypatch.setattr(focus, "dialog_owner", lambda k: None)
    monkeypatch.setattr(focus.gui, "IsWindow", lambda h: True)
    monkeypatch.setattr(focus.gui, "GetAncestor", lambda h, _: h)
    monkeypatch.setattr(focus.gui, "IsWindowEnabled", lambda h: True)
    monkeypatch.setattr(focus.gui, "GetForegroundWindow", lambda: s.fg)
    monkeypatch.setattr(focus.gui, "IsIconic", lambda h: False)
    monkeypatch.setattr(focus.win32api, "GetTickCount", lambda: round(s.now * 1000))
    monkeypatch.setattr(focus.win32api, "GetLastInputInfo", lambda: s.tick)
    monkeypatch.setattr(focus.ctypes.windll.user32, "GetAsyncKeyState", lambda _: 0x8000 if s.held else 0)
    monkeypatch.setattr(focus.ctypes.windll.user32, "SetForegroundWindow", show)
    monkeypatch.setattr(control._user32, "CallNextHookEx", lambda *_: 0)
    monkeypatch.setattr(focus.activity, "cancelled", lambda: False)
    for fn in ("count", "waiting", "nested"):
        monkeypatch.setattr(focus.activity, fn, Mock())
    s.session = focus.Session(owner, Mock(), False)
    s.session.pin(7)
    s.key, s.mouse = key, mouse
    s.key(0x80)
    return s


@pytest.mark.parametrize("when", [11.73, 12.95])
def test_only_settled_physical_motion_does_not_restart_quiet_period(sim, when):
    sim.queue = [(when, sim.mouse)]
    sim.session.before(7, "wait")
    assert max(13, when + .35) <= sim.now < max(13, when + .35) + .05
    assert sim.attempts == [sim.now]
    assert sim.session.resumes == 1 and sim.session.budget == 15
    event = focus.diagnostics(sim.owner)["events"][-1]
    assert event["event"] == "focus_resume"
    assert event["attempt_ms"] == round(sim.now * 1000)
    assert event["activation_ms"] == 0
    assert event["input_times_ms"] == {"key": 10000, "move": round(when * 1000)}
    if when > 12.65:
        assert "motion" in event["blocked_by"]


def test_moving_during_entire_pause_consumes_budget_without_focus_request(sim):
    sim.queue = [(10 + i / 10, sim.mouse) for i in range(1, 151)]
    with pytest.raises(focus.StopFocus, match="FOCUS_TIMEOUT"):
        sim.session.before(7, "wait")
    assert not sim.attempts and sim.now == pytest.approx(25)
    assert sim.session.expired
    event = focus.diagnostics(sim.owner)["events"][-1]
    assert "motion" in event["blocked_by"] and event["cumulative_ms"] == 15000


def test_wheel_button_and_motion_have_independent_anonymous_timestamps(sim):
    sim.queue = [(10.1, lambda: sim.mouse(0x201)), (10.3, lambda: sim.mouse(0x202)),
                 (11.8, lambda: sim.mouse(0x20A)), (13.4, sim.mouse)]
    sim.session.before(7, "wait")
    assert sim.now == pytest.approx(14.8)
    assert sim.owner.shared_input_at == 11.8
    assert focus.diagnostics(sim.owner)["events"][-1]["input_times_ms"] == {
        "key": 10000, "button": 10300, "wheel": 11800, "move": 13400,
    }


def test_raw_motion_without_win32_tick_update_still_blocks_focus(sim, monkeypatch):
    monkeypatch.setattr(control_hooks, "_read_raw_mouse", lambda _: (3, 2, 1))
    sim.queue = [(10 + i / 10, lambda: sim.owner._raw_input(4)) for i in range(1, 46)]
    sim.session.before(7, "wait")
    assert sim.tick == 10000 and sim.owner.shared_input_at == 10
    assert 14.85 <= sim.now < 14.9 and sim.attempts == [sim.now]
    event = focus.diagnostics(sim.owner)["events"][-1]
    assert "motion" in event["blocked_by"] and event["input_times_ms"]["move"] == 14500


def test_stationary_recovery_keeps_original_three_seconds(sim):
    sim.session.before(7, "wait")
    assert sim.attempts == [13.] and sim.session.budget == 15


def test_raw_motion_in_foreground_never_takes_control_or_extends_pause(sim, monkeypatch):
    sim.fg = 7
    monkeypatch.setattr(control_hooks, "_read_raw_mouse", lambda _: (3, 2, 1))
    sim.queue = [(12.98, lambda: sim.owner._raw_input(4))]
    sim.session.before(7, "wait")
    assert sim.now == 13 and sim.owner.shared_input_at == 10
    assert sim.owner._state == "ai" and not sim.attempts


@pytest.mark.parametrize("reason", [
    "injected_move", "injected_key", "injected_then_physical", "unrecognized", "new_generation",
    "ledger", "held", "rotating", "no_hook", "emergency", "inactive", "exclusive", "unknown_tick",
    "raw_motion", "api_fault", "button", "key", "timestamp_mismatch", "unreadable_buttons",
])
def test_stale_or_unsafe_proof_never_allows_early_activation(sim, reason, monkeypatch):
    sim.now = 11.5
    owner = sim.owner
    sim.mouse()
    if reason == "injected_move":
        sim.mouse(flags=1)
    elif reason in ("injected_key", "injected_then_physical"):
        sim.key(0x90)
        if reason == "injected_then_physical":
            sim.mouse()
    elif reason == "unrecognized":
        sim.mouse(0x220)
    elif reason == "new_generation":
        owner._generation += 1
    elif reason == "ledger":
        owner.input_ledger.pending = lambda: ("key",)
    elif reason == "held":
        sim.held = True
    elif reason == "rotating":
        owner._rotating = True
    elif reason == "no_hook":
        owner._mouse_hook = None
    elif reason == "emergency":
        owner._emergency = True
    elif reason == "inactive":
        owner._active_calls = 0
    elif reason == "exclusive":
        monkeypatch.setenv("WINDOWS_MCP_COOPERATIVE", "0")
    elif reason == "unknown_tick":
        sim.tick += 1
    elif reason == "raw_motion":
        sim.now = 12.95
        monkeypatch.setattr(control_hooks, "_read_raw_mouse", lambda _: (3, 2, 1))
        owner._raw_input(4)
    elif reason == "api_fault":
        monkeypatch.setattr(focus.win32api, "GetLastInputInfo", Mock(side_effect=OSError()))
    elif reason == "button":
        owner._mouse_down.add(1)
    elif reason == "key":
        owner._pressed.add(18)
    elif reason == "timestamp_mismatch":
        owner.shared_input_at = 9.9
    elif reason == "unreadable_buttons":
        monkeypatch.setattr(focus.ctypes.windll.user32, "GetAsyncKeyState", Mock(side_effect=OSError()))
    sim.now = 13
    assert not focus.activate(7, motion=(owner, 10.))
    assert not sim.attempts


def test_new_input_between_proof_and_activation(sim):
    sim.now = 11.
    sim.mouse()
    sim.now = 13.
    assert focus._settled_motion(sim.owner, 10.)
    sim.mouse(0x20A)
    assert not focus.activate(7, motion=(sim.owner, 10.))
    assert not sim.attempts


def test_input_arriving_during_button_check_blocks_activation(sim, monkeypatch):
    sim.now = 14.

    def buttons():
        sim.mouse(0x20A)
        return True

    monkeypatch.setattr(focus, "_buttons_up", buttons)
    assert not focus.activate(7)
    assert not sim.attempts


def test_future_tick_is_not_idle_but_real_clock_wrap_is(sim):
    sim.tick = 10001
    assert not focus.idle()
    sim.tick = 0xFFFFFFF0
    assert focus.idle()


def test_input_during_target_check_requires_new_quiet_period(sim, monkeypatch):
    sim.queue = [(11.5, sim.mouse)]
    original = focus.window_key

    def checked(hwnd):
        monkeypatch.setattr(focus, "window_key", original)
        sim.mouse(0x20A)
        return original(hwnd)

    monkeypatch.setattr(focus, "window_key", checked)
    sim.session.before(7, "wait")
    assert 16 <= sim.now < 16.05 and sim.attempts == [sim.now]


def test_normal_activation_switch_and_return_require_original_idle_policy(sim):
    sim.now = 11.
    sim.mouse()
    sim.now = 13.
    assert focus._settled_motion(sim.owner, 10.)
    assert not focus.activate(7)
    assert not focus.activate(7, shortcut_owner=sim.owner)
    assert not sim.attempts


def test_idle_restore_without_shared_pause_does_not_gain_exception(sim):
    sim.owner.shared_input_at = 0
    sim.queue = [(11.5, sim.mouse)]
    sim.session.before(7, "wait")
    assert sim.attempts == [16.]


def test_move_in_foreground_never_resets_shared_input(sim):
    sim.fg = 7
    sim.queue = [(12.99, sim.mouse)]
    sim.session.before(7, "wait")
    assert sim.now == pytest.approx(13)
    assert not sim.attempts and sim.owner.shared_input_at == 10.


def test_return_to_pinned_target_requires_same_identity(sim, monkeypatch):
    monkeypatch.setattr(focus, "window_key", lambda hwnd: ((hwnd, 4, 5, 6), "changed"))
    sim.queue = [(11.5, sim.mouse)]
    with pytest.raises(focus.StopFocus, match="TARGET_CHANGED"):
        sim.session.before(7, "wait")
    assert not sim.attempts
