"""Regression cases for the cooperative build. No real desktop input or HTTP."""

import threading
from types import SimpleNamespace as Obj
from unittest.mock import Mock

from PIL import Image
import pytest

from windows_mcp import vision
from windows_mcp.desktop import (
    control,
    focus_recovery as focus,
    window_capture,
    paste_verify,
    virtual_pointer,
)
from windows_mcp.infrastructure import activity
from windows_mcp.tools import batch


def test_only_live_request_progress_renews_stall_watchdog(monkeypatch):
    monkeypatch.setenv("WINDOWS_MCP_COOPERATIVE", "1")
    owner = control.ControlCoordinator()
    owner._state = "ready"
    clock = Obj(now=100.0)
    monkeypatch.setattr(control, "time", Obj(monotonic=lambda: clock.now))
    event = threading.Event()
    flag = control.current_request_closed.set(event)
    token = owner.begin_call("Batch")
    try:
        for _ in range(4):
            clock.now += 20
            owner.checkpoint(token)
            assert owner.status()["state"] == "ai"
        event.set()
        clock.now += 20
        with pytest.raises(control.ControlBlocked, match="request_closed"):
            owner.checkpoint(token)
        clock.now += 10
        assert owner.status()["state"] == "ready"
        assert owner.lease_expirations == 1
    finally:
        owner.end_call(token)
        control.current_request_closed.reset(flag)


def test_sleep_does_not_occupy_reader_slot():
    assert not {"Wait-Tool", "WaitFor-Tool", "Screenshot-Tool"} & focus.READS
    baseline = focus._readers
    with pytest.raises(ValueError), focus.observing():
        assert focus._readers == baseline + 1
        raise ValueError()
    assert focus._readers == baseline


def test_sheet_retry_is_read_only(monkeypatch):
    monkeypatch.setattr(batch, "get_controller", lambda: Obj(shared_input_at=0))
    monkeypatch.setattr(focus.gui, "GetForegroundWindow", lambda: 7)
    check = Mock(side_effect=[focus.StopFocus("transient"), None])
    monkeypatch.setattr(batch, "_assert_sheet", check)
    monkeypatch.setattr(batch, "_sleep_interruptible", lambda s: None)
    batch._sheet_context(7, "A", settle=0.5)
    assert check.call_count == 2
    monkeypatch.setattr(focus.gui, "GetForegroundWindow", lambda: 8)
    check.side_effect = focus.StopFocus("changed")
    with pytest.raises(focus.StopFocus, match="changed"):
        batch._sheet_context(7, "A", settle=0.5)
    assert check.call_count == 3


@pytest.mark.parametrize(
    "after,ok",
    [
        (("A", "B3", "3"), True),
        (("B", "B3", "3"), False),
        (("A", "C3", "3"), False),
        (("A", "B3", "5"), False),
    ],
)
def test_excel_recreated_provider_requires_same_address_and_prior(monkeypatch, after, ok):
    sheet, cell, value = after
    current = Obj(
        IsEnabled=True,
        IsOffscreen=False,
        IsPassword=False,
        ProcessId=11,
        AutomationId=cell,
        ClassName="XLSpreadsheetCell",
        GetPattern=lambda _: Obj(Value=value),
        GetParentControl=lambda: Obj(GetParentControl=lambda: Obj(AutomationId=sheet)),
    )
    monkeypatch.setattr(paste_verify.uia, "GetFocusedControl", lambda: current)
    monkeypatch.setattr(focus.gui, "GetForegroundWindow", lambda: 7)
    monkeypatch.setattr(focus, "window_stamp", lambda h: (7, 11))
    receipt = paste_verify.Receipt(
        7,
        (7, 11),
        Mock(shared_input_at=0),
        0,
        element=object(),
        grid_address=(11, "A", "B3"),
        prior_value="3",
    )
    if ok:
        receipt.guard(check_element=True, before_write=True)
    else:
        with pytest.raises(focus.StopFocus, match="PASTE_UNCONFIRMED"):
            receipt.guard(check_element=True, before_write=True)


@pytest.mark.parametrize("formula,ok", [("=B3*C3", True), ("=B4*C4", False), ("", False)])
def test_exact_formula_mode(formula, ok):
    cell = Obj(GetPropertyValue=lambda _: formula)
    assert paste_verify.matches(cell, "=B3*C3", strict=True) == ok


@pytest.mark.parametrize(
    "invalid",
    [
        dict(expected_results=[None]),
        dict(expected_results=["A", 2]),
        dict(expected_before=2),
        dict(strict_formulas=True, loc=[1, 2]),
    ],
)
def test_grid_preflight(invalid):
    with pytest.raises(ValueError):
        batch._parse_steps([dict(op="paste", text="a\tb", **invalid)])


def test_unknown_or_obscured_control_never_receives_input(monkeypatch):
    vp = virtual_pointer
    target = dict(
        type="Button", hwnd=1, enabled=True, key="rid:1", bounds=(0, 0, 40, 30), x=20, y=15
    )
    monkeypatch.setattr(vp.win32gui, "GetForegroundWindow", lambda: 1)
    monkeypatch.setattr(vp, "check_buttons", lambda: None)

    def hit(pt, t):
        if pt == (20, 15):
            raise vp.Unavailable("center obscured")
        return Obj() if pt == (10, 15) and t == target else None

    monkeypatch.setattr(vp, "_hit", hit)
    assert vp.locate_cached(target) == (10, 15)


def test_radio_uses_selection_and_never_replays(monkeypatch):
    vp = virtual_pointer
    select = Mock(side_effect=OSError("member unavailable"))
    invoke = Mock()
    ctrl = Obj(
        ControlTypeName="RadioButtonControl",
        GetSelectionItemPattern=lambda: Obj(Select=select),
        GetInvokePattern=lambda: Obj(Invoke=invoke),
    )
    monkeypatch.setattr(vp, "_control", lambda p: ctrl)
    monkeypatch.setattr(vp, "_recheck", lambda p: None)
    with pytest.raises(vp.Unavailable):
        vp._click((1, 1), "left", 1)
    select.assert_called_once()
    invoke.assert_not_called()


def test_bad_excel_frame_rejected_then_read_again(monkeypatch):
    target = window_capture.Target((12, 1, 2, 3, 0, 0, 800, 480), "test")
    blank = Image.new("RGB", (800, 480), "white")
    painted = blank.copy()
    painted.paste("black", (0, 0, 800, 60))
    render = Mock(side_effect=[blank, painted])
    monkeypatch.setattr(window_capture.gui, "GetClassName", lambda h: "XLMAIN")
    monkeypatch.setattr(window_capture, "_render", render)
    monkeypatch.setattr(batch.escape_guard, "check", lambda: None)
    assert window_capture.capture(target) is painted and render.call_count == 2


@pytest.mark.parametrize(
    "base",
    [
        "http://example.com/v1",
        "https://user:secret@example.com/v1",
        "https://example.com/v1?token=test",
        "http://localhost.evil.example/v1",
    ],
)
def test_no_remote_plaintext_or_url_secrets(base):
    with pytest.raises(ValueError):
        vision.Settings("custom", base, "m")


@pytest.mark.parametrize(
    "code,backup", [("HTTP_429", True), ("HTTP_503", True), ("HTTP_401", False), ("TLS", False)]
)
def test_vision_same_provider_failover(monkeypatch, code, backup):
    cfg = vision.Settings("modelscope", *vision.PRESETS["modelscope"])
    post = Mock(side_effect=[vision.VisionError(code), "blue"])
    monkeypatch.setattr(vision, "_post", post)
    args = (cfg, "dummy", Image.new("RGB", (320, 240)), "color?")
    if backup:
        result = vision.analyze(*args)
        assert result["fallback"] and result["model"] == cfg.fallback
        assert post.call_args_list[1].args[0] == cfg
    else:
        with pytest.raises(vision.VisionError):
            vision.analyze(*args)
        assert post.call_count == 1


def test_vision_disabled_and_wrong_title_do_not_transmit(monkeypatch, tmp_path):
    monkeypatch.setattr(vision, "CONFIG", tmp_path / "vision.toml")
    post = Mock()
    monkeypatch.setattr(vision, "_post", post)
    assert not vision.status()["enabled"]
    assert "VISION_ERROR" in vision.observe("hwnd:1", "a", "b")
    vision.save(vision.Settings("ollama", *vision.PRESETS["ollama"]))
    monkeypatch.setattr(window_capture, "bind", lambda w: Obj(title="other"))
    assert "VISION_ERROR" in vision.observe("hwnd:1", "a", "b")
    assert "VISION_ERROR" in vision.observe("partial", "a", "b")
    vision.save(None)
    assert not vision.status()["enabled"]
    post.assert_not_called()


def test_vision_credential_not_in_file_or_status(monkeypatch, tmp_path):
    cfg = vision.Settings("modelscope", *vision.PRESETS["modelscope"])
    monkeypatch.setattr(vision, "CONFIG", tmp_path / "vision.toml")
    mock = Mock()
    monkeypatch.setattr(vision.win32cred, "CredWrite", mock)
    monkeypatch.setattr(
        vision.win32cred, "CredRead", lambda *a: {"CredentialBlob": "dummy-key".encode("utf-16-le")}
    )
    vision.save(cfg, "dummy-key")
    assert cfg.token() == "dummy-key"
    assert vision.status()["enabled"]
    assert "dummy-key" not in vision.CONFIG.read_text() + str(vision.status())
    assert cfg.credential != vision.Settings("custom", "https://example.com/v1", "m").credential
    mock.assert_called_once()


def test_timing_tags_and_per_task_deltas(monkeypatch):
    monkeypatch.setattr(activity, "_baseline", None)
    monkeypatch.setattr(activity, "_task_id", 0)
    monkeypatch.setattr(activity, "_counts", activity.Counter(calls=50))
    activity.start_task()
    activity.record_result("Batch-Tool", "Batch 中止 1/2 [POPUP_FOCUS]", True, 37)
    assert activity.task_metrics()["metrics"]["calls"] == 1
    assert activity.metrics()["calls"] == 51 and activity.metrics()["issue_POPUP_FOCUS"] == 1


def test_page_shortcuts_match_excel_aliases():
    from windows_mcp.desktop.service import _shortcut_to_vks

    assert _shortcut_to_vks("ctrl+pgdn") == [17, 34]
    assert _shortcut_to_vks("ctrl+pgup") == [17, 33]


@pytest.mark.parametrize("change", ["none", "input", "owner", "window"])
def test_closing_menu_requires_two_verified_owner_reads(monkeypatch, change):
    pinned = ((7, 1, 2, 3), "Test")
    session = Obj(owner=Obj(shared_input_at=int(change == "input")), last_input=0)
    monkeypatch.setattr(batch, "_sleep_interruptible", lambda t: None)
    monkeypatch.setattr(batch, "input_warning", lambda h: None)
    monkeypatch.setattr(
        focus.gui, "GetForegroundWindow", Mock(side_effect=[7, 8 if change == "window" else 7])
    )
    monkeypatch.setattr(focus, "window_key", lambda h: None if change == "owner" else pinned)
    assert batch._menu_closed(session, pinned) == (change == "none")
