from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from windows_mcp.desktop import ai_client as ai
from windows_mcp.desktop import focus_recovery as focus
from windows_mcp.tools import batch


@pytest.fixture
def world(monkeypatch):
    monkeypatch.delenv("WINDOWS_MCP_WAIT_MODE", raising=False)
    w = SimpleNamespace(
        now=0.0, fg=7, busy_until=0.0, moved=False, attempts=[], progress=[], cancelled=False
    )

    def sleep(n):
        w.now += n

    def activate(hwnd, deadline=None):
        w.attempts.append((w.now, hwnd))
        w.fg = hwnd
        return True

    monkeypatch.setattr(focus, "time", SimpleNamespace(monotonic=lambda: w.now, sleep=sleep))
    monkeypatch.setattr(focus.gui, "GetForegroundWindow", lambda: w.fg)
    monkeypatch.setattr(focus, "window_key", lambda h: ((h, 20, 30, 40, int(w.moved)), "demo"))
    monkeypatch.setattr(focus, "input_warning", lambda h: "")
    monkeypatch.setattr(focus, "idle", lambda: w.now >= w.busy_until)
    monkeypatch.setattr(focus, "activate", activate)
    monkeypatch.setattr(focus.activity, "waiting", w.progress.append)
    monkeypatch.setattr(focus.activity, "cancelled", lambda: w.cancelled)
    w.client = ai.Client(11, 50, 60.0, "chatgpt")
    monkeypatch.setattr(ai, "locate", lambda hint: w.client)
    monkeypatch.setattr(ai.Client, "read", lambda hwnd: w.client)
    w.minimize = Mock(return_value=True)
    monkeypatch.setattr(focus.ctypes.windll.user32, "ShowWindowAsync", w.minimize)
    monkeypatch.setattr(focus.gui, "IsIconic", lambda h: False)
    w.flash = Mock()
    monkeypatch.setattr(focus.gui, "FlashWindow", w.flash)
    w.guard = Mock()
    w.guard.pressed.return_value = False
    w.s = focus.Session(Mock(), w.guard)
    w.s.pin(7)
    w.fg = 8
    return w


def test_shared_click_waits_then_resumes_in_same_window(world):
    world.now = 10
    world.fg = 7
    world.s.owner.shared_input_at = world.now
    world.s.owner._pressed = set()
    world.s.owner._mouse_down = set()
    world.s.before(7, "click")
    assert 13 <= world.now < 13.1
    assert world.s.budget == 15
    assert world.s.resumes == 1 and not world.attempts
    world.s.before(7, "wait")
    assert world.s.resumes == 1


def test_legacy_shared_input_and_focus_loss_spend_one_budget(world):
    world.s.wait_mode = "batch"
    world.now = 10
    world.fg = 7
    world.s.owner.shared_input_at = world.now
    world.s.owner._pressed = set()
    world.s.owner._mouse_down = set()
    world.s.before(7, "wait")
    assert 11.9 < world.s.budget <= 12
    world.fg = 8
    world.busy_until = 100
    with pytest.raises(focus.StopFocus, match="FOCUS_TIMEOUT"):
        world.s.before(7, "click")
    assert world.now == pytest.approx(25)
    assert world.s.expired


def test_shared_held_button_times_out(world):
    world.now = 1
    world.fg = 7
    world.s.owner.shared_input_at = world.now
    world.s.owner._pressed = set()
    world.s.owner._mouse_down = {1}
    with pytest.raises(focus.StopFocus, match="FOCUS_TIMEOUT"):
        world.s.before(7, "type")
    assert world.now == pytest.approx(16)
    assert not world.attempts


@pytest.mark.parametrize("mode,expected", [("batch", "batch"), ("invalid", "intervention"),
                                            ("INTERVENTION", "intervention")])
def test_wait_mode_setting(world, mode, expected, monkeypatch):
    monkeypatch.setenv("WINDOWS_MCP_WAIT_MODE", mode)
    assert focus.Session(world.s.owner, world.guard).wait_mode == expected


def _press(world):
    world.s.owner.shared_input_at = world.now
    world.s.owner._pressed = set()
    world.s.owner._mouse_down = set()


def test_ten_separate_verified_clicks_get_ten_fresh_budgets(world):
    world.fg = 7
    for n in range(10):
        world.now = 10 + n * 5
        _press(world)
        world.s.before(7, "wait")
        assert world.now == pytest.approx(13 + n * 5)
        assert world.s.budget == 15
        assert world.s.resumes == n + 1
    assert not world.s.expired


def test_quiet_without_verified_destination_does_not_renew(world):
    world.now = 10
    _press(world)
    world.s.wait_shared("wait")
    assert world.s.budget == pytest.approx(12) and not world.s.resumes
    for _ in range(8):
        world.s.wait_shared("wait")
    assert world.s.budget == pytest.approx(12)
    world.busy_until = 60
    with pytest.raises(focus.StopFocus, match="FOCUS_TIMEOUT"):
        world.s.before(7, "wait")
    assert world.now == pytest.approx(25)


def test_continuous_input_does_not_reset_quiet_or_budget(world):
    world.fg = 7
    world.now = 2
    _press(world)

    def keep_clicking():
        if world.now - world.s.owner.shared_input_at >= 1:
            world.s.owner.shared_input_at = world.now

    world.guard.check.side_effect = keep_clicking
    with pytest.raises(focus.StopFocus, match="FOCUS_TIMEOUT"):
        world.s.before(7, "wait")
    assert world.now == pytest.approx(17)
    assert world.s.expired and world.s.resumes == 0


@pytest.mark.parametrize("change", ["moved", "access", "other", "held"])
def test_interrupted_unsafe_target_cannot_renew(world, monkeypatch, change):
    world.fg = 7
    world.now = 10
    _press(world)
    world.s.wait_shared("wait")
    world.moved = change == "moved"
    if change == "access":
        monkeypatch.setattr(focus, "input_warning", lambda _: "denied")
    if change == "held":
        world.s.owner._pressed.add(65)
    with pytest.raises(focus.StopFocus):
        world.s.before(8 if change == "other" else 7, "wait")
    assert world.s.budget <= 12 and not world.attempts


@pytest.mark.parametrize("jitter", [0, .012])
def test_alt_tab_wait_uses_one_quiet_interval(world, jitter):
    world.now = 10
    _press(world)
    world.busy_until = 13 + jitter
    world.s.before(7, "wait")
    assert world.busy_until <= world.now < 13.06
    assert world.attempts == [(world.now, 7)] and world.s.resumes == 1
    assert world.s.budget == 15


def test_long_final_batch_wait_recovers_focus_before_step_ends(world, monkeypatch):
    world.fg = 7
    world.now = 10
    owner = world.s.owner
    owner.shared_input_at = world.s.last_input = 0
    monkeypatch.setattr(batch, "escape_guard", world.guard)
    monkeypatch.setattr(batch, "time", focus.time)

    def sleep_with_one_switch(duration):
        world.now += duration
        if not owner.shared_input_at and world.now >= 10.2:
            _press(world)
            world.fg = 8

    monkeypatch.setattr(batch, "_sleep_interruptible", sleep_with_one_switch)
    cfg = {"focus": world.s}
    batch._run_step(None, owner, {"op": "wait", "duration": 6}, ctx_cfg=cfg)
    assert len(world.attempts) == 1 and world.fg == 7
    assert world.attempts[0][0] - owner.shared_input_at == pytest.approx(3)
    assert cfg["lost_context"] and world.now == pytest.approx(16)
    assert world.s.budget == 15


def test_recover_then_return_once(world):
    world.busy_until = 5
    world.s.before(7, "click")
    assert world.attempts == [(6, 7)]
    assert "[RETURNED]" in world.s.finish("OK")
    world.s.finish("OK")
    assert world.attempts == [(6, 7), (6, 11)]


def test_busy_timeout_minimizes_then_defers(world, monkeypatch):
    later = Mock()
    monkeypatch.setattr(focus, "defer_return", later)
    world.busy_until = 80
    with pytest.raises(focus.StopFocus, match="FOCUS_TIMEOUT"):
        world.s.before(7, "type")
    assert world.now == pytest.approx(15)
    assert world.progress == pytest.approx([15, 12, 9, 6, 3])
    result = world.s.finish("timeout")
    assert "[RETURN_PENDING]" in result
    assert "[MINIMIZE_REQUESTED]" in result
    world.minimize.assert_called_once_with(7, 7)
    later.assert_called_once_with(world.client)
    world.flash.assert_not_called()
    assert not world.attempts


def test_legacy_absolute_budget_across_interruptions(world):
    world.s.wait_mode = "batch"
    world.s.before(7, "wait")
    world.busy_until = 40
    world.fg = 9
    with pytest.raises(focus.StopFocus):
        world.s.before(7, "wait")
    assert world.now == pytest.approx(15)


def test_denied_activation_times_out_and_returns(world, monkeypatch):
    old = focus.activate
    monkeypatch.setattr(focus, "activate", lambda h, deadline=None: False if h == 7 else old(h))
    with pytest.raises(focus.StopFocus, match="FOCUS_TIMEOUT"):
        world.s.before(7, "click")
    assert world.now == pytest.approx(15)
    assert "[RETURNED]" in world.s.finish("timeout")
    assert world.fg == 11


def test_cancel_while_waiting(world, monkeypatch):
    monkeypatch.setattr(focus.activity, "cancelled", lambda: world.now > 1)
    with pytest.raises(focus.StopFocus, match="CANCELLED"):
        world.s.before(7, "type")
    assert world.now < 1.1 and not world.attempts


def test_escape_while_waiting(world):
    def check():
        if world.now > 1:
            raise batch.EscapeAbortedError("esc")

    world.guard.check.side_effect = check
    with pytest.raises(batch.EscapeAbortedError):
        world.s.before(7, "click")
    assert world.now < 1.1 and not world.attempts


def test_moved_target_and_changed_client(world):
    world.moved = True
    with pytest.raises(focus.StopFocus, match="TARGET_CHANGED"):
        world.s.before(7, "click")
    world.client = None
    assert "SKIPPED" in world.s.finish("OK")
    assert not world.attempts


def test_nested_resume_does_not_replay(world, monkeypatch):
    calls = []

    def run(desktop, owner, sub, **kwargs):
        calls.append(sub["op"])
        world.fg = 8
        return "ok"

    monkeypatch.setattr(batch, "_run_step", run)
    monkeypatch.setattr(batch, "escape_guard", world.guard)
    world.fg = 7
    batch._run_nested_steps(
        None, Mock(), [{"op": "click"}, {"op": "type"}], {"focus": world.s}, 0, "sub"
    )
    assert calls == ["click", "type"] and world.attempts == [(3, 7)]


def test_intermediate_batch_does_not_switch(world):
    s = focus.Session(Mock(), world.guard, False)
    assert s.finish("OK") == "OK" and not world.attempts


@pytest.mark.parametrize("setting,delay", [("8", 8), ("0", 0), ("invalid", 8), ("500", 120)])
def test_silent_fallback_armed_only_after_bound_success(world, monkeypatch, setting, delay):
    monkeypatch.setenv("WINDOWS_MCP_RETURN_AFTER", setting)
    later = Mock()
    monkeypatch.setattr(focus, "defer_return", later)
    world.fg = 7
    task = focus.Session(Mock(), world.guard, False)
    task.pin(7)
    for _ in range(2):
        assert task.finish("Batch 完成 1/1") == "Batch 完成 1/1"
    if delay:
        later.assert_called_once_with(world.client, target=task.target, delay=delay)
    else:
        later.assert_not_called()
    assert not world.attempts


@pytest.mark.parametrize("case", ["off", "other", "cancel", "escape", "newer", "missing"])
def test_fallback_not_armed_when_unsafe(world, monkeypatch, case):
    later = Mock()
    monkeypatch.setattr(focus, "defer_return", later)
    monkeypatch.setattr(focus.operation_queue, "superseded", lambda: case == "newer")
    if case == "off":
        monkeypatch.setenv("WINDOWS_MCP_CLIENT", "off")
    if case == "missing":
        world.client = None
    world.fg = 8 if case == "other" else 7
    world.cancelled = case == "cancel"
    world.guard.pressed.return_value = case == "escape"
    task = focus.Session(Mock(), world.guard, False)
    task.pin(7)
    task.finish("OK")
    later.assert_not_called()


@pytest.mark.parametrize("case", ["idle", "busy", "observe", "switch", "changed", "esc", "cancel"])
def test_fallback_deadline_and_cancellation(world, monkeypatch, case):
    world.fg = 7
    stop = Mock()
    stop.is_set.return_value = False
    cancel = Mock()
    cancel.is_set.side_effect = lambda: case == "cancel" and world.now >= 2
    monkeypatch.setattr(focus, "_pending", stop)
    monkeypatch.setattr(focus, "_readers", 0)
    monkeypatch.setattr(focus.gui, "IsWindow", lambda h: True)
    monkeypatch.setattr(focus.ctypes.windll.user32, "GetAsyncKeyState",
                        lambda k: int(case == "esc" and world.now >= 2))
    if case == "busy":
        world.busy_until = 12

    def wait(_):
        world.now += 1
        if case == "observe":
            if world.now == 4:
                focus.reading(True)
            if world.now == 10:
                focus.reading(False)
        if case == "switch" and world.now == 4:
            world.fg = 8
        if case == "changed":
            world.moved = True
        return world.now > 22

    stop.wait.side_effect = wait
    focus._wait_for_client(world.client, stop, None, world.s.target, 8, cancel)
    times = {"idle": 8, "observe": 10, "busy": 12}
    assert world.attempts == ([(times[case], 11)] if case in times else [])
    assert focus._pending is None


def test_busy_final_batch_waits_locally(world, monkeypatch):
    world.fg = 7
    world.busy_until = 9
    monkeypatch.setattr(world.s, "_settle", lambda: None)
    later = Mock()
    monkeypatch.setattr(focus, "defer_return", later)
    assert "RETURN_NOTICE" in world.s.finish("OK")
    later.assert_called_once_with(world.client, target=world.s.target, delay=0)


def test_client_selection_and_ambiguity():
    host = ai.Client(1, 100, 1.0, "chatgpt")
    second = ai.Client(2, 100, 1.0, "chatgpt")
    harness = ai.Client(3, 101, 1.0, "deepseek")
    gemini = ai.Client(4, 102, 1.0, "gemini")
    pool = [host, harness, gemini]
    assert ai.choose(pool, [100], "codex", 4, "auto") == host
    assert ai.choose(pool, [100], "codex", 1, "deepseek-harness") == harness
    assert ai.choose(pool, [], "gemini-cli", 0, "auto") == gemini
    assert ai.choose(pool + [second], [100], "codex", 3, "auto") is None
    assert ai.choose(pool, [], "unrelated", 0, "auto") is None
    assert ai.choose(pool, [100], "codex", 1, "off") is None
    assert ai.classify("msedge.exe", "Google Gemini - Microsoft Edge") == "gemini"
    assert ai.classify("chrome.exe", "ChatGPT - Google Chrome") == "chatgpt"
    assert ai.classify("notepad.exe", "ChatGPT") == ""
    assert ai.classify("DeepSeek Harness.exe", "chat") == "deepseek"


def test_last_input_and_held_buttons(monkeypatch):
    monkeypatch.setattr(focus.win32api, "GetTickCount", lambda: 5000)
    monkeypatch.setattr(focus.win32api, "GetLastInputInfo", lambda: 2001)
    monkeypatch.setattr(focus.ctypes.windll.user32, "GetAsyncKeyState", lambda key: 0)
    assert not focus.idle()
    monkeypatch.setattr(focus.win32api, "GetLastInputInfo", lambda: 2000)
    assert focus.idle()
    monkeypatch.setattr(
        focus.ctypes.windll.user32, "GetAsyncKeyState", lambda key: 0x8000 if key == 1 else 0
    )
    assert not focus.idle()


@pytest.mark.parametrize(
    "case", ["idle", "cancel", "escape", "replaced", "gone", "manual", "blocked"]
)
def test_pending_only_returns_original_client(world, monkeypatch, case):
    stop = Mock()
    monkeypatch.setattr(focus, "_pending", stop)
    world.busy_until = 3

    def wait(delay):
        world.now = round(world.now + delay, 2)
        assert world.now < 4
        if case == "cancel":
            focus.cancel_pending()
            return True
        return False

    stop.wait.side_effect = wait
    stop.is_set.return_value = False
    monkeypatch.setattr(
        focus.ctypes.windll.user32, "GetAsyncKeyState", lambda k: 0x8000 if case == "escape" else 0
    )
    monkeypatch.setattr(focus.gui, "IsWindow", lambda h: case != "gone")
    if case == "manual":
        world.fg = 11
    if case == "replaced":
        monkeypatch.setattr(ai.Client, "read", lambda h: None)
    if case == "blocked":
        monkeypatch.setattr(focus, "activate", lambda hwnd: False)
    focus._wait_for_client(world.client, stop)
    assert focus._pending is None
    assert world.attempts == ([(3, 11)] if case == "idle" else [])
    assert world.flash.called == (case == "blocked")


def test_minimize_protects_reused_and_foreground_windows(world):
    world.moved = True
    assert not focus.minimize_task(world.s.target, world.client)
    world.moved = False
    world.fg = 7
    assert not focus.minimize_task(world.s.target, world.client)
    world.fg = 8
    assert not focus.minimize_task(world.s.target, ai.Client(7, 50, 60.0, "chatgpt"))
    world.minimize.assert_not_called()
