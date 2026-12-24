"""Offline tests for R10. No live windows, clipboard access, or real inputs."""

from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest

from windows_mcp.desktop import excel_guard as eg, focus_recovery as focus, paste_verify as pv, service
from windows_mcp.tools import batch


@pytest.mark.parametrize("fault", [
    "", "editor focus", "no focus", "unselected", "wrong parent", "hidden",
    "wrong pid", "wrong native", "wrong handle", "moved", "text", "password", "missing",
])
def test_formula_bar_never_changes_focus(monkeypatch, fault):
    cell = Obj(HasKeyboardFocus=fault != "no focus", ProcessId=7, ClassName="XLSpreadsheetCell",
               GetPattern=lambda _: Obj(IsSelected=fault != "unselected"))
    editor = Obj(
        ClassName="XLFormulaBarEditor", AutomationId="FormulaBar", ControlTypeName="EditControl",
        ProcessId=77 if fault == "wrong pid" else 7, IsPassword=fault == "password",
        IsEnabled=True, IsOffscreen=False, HasKeyboardFocus=fault == "editor focus",
        GetParentControl=lambda: Obj(NativeWindowHandle=10 if fault == "wrong parent" else 9),
        GetPattern=lambda _: Obj(DocumentRange=Obj(GetText=lambda limit: "4" if fault == "text" else "=2+2")),
    )
    monkeypatch.setattr(eg.gui, "GetForegroundWindow", lambda: 5 if fault == "wrong handle" else 1)
    monkeypatch.setattr(eg.focus, "window_pid", lambda _: 7)
    monkeypatch.setattr(eg, "focused_child", lambda _: 2)
    monkeypatch.setattr(eg.gui, "GetClassName", lambda _: "Edit" if fault == "wrong native" else "EXCEL7")
    monkeypatch.setattr(eg.gui, "FindWindowEx", lambda *_: 0 if fault == "missing" else 9)
    monkeypatch.setattr(eg.gui, "IsWindowVisible", lambda _: fault != "hidden")
    monkeypatch.setattr(eg.gui, "IsWindowEnabled", lambda _: True)
    monkeypatch.setattr(eg.gui, "GetParent", lambda _: 1)
    monkeypatch.setattr(eg.uia, "ControlFromHandle", lambda _: Obj(GetFirstChildControl=lambda: editor))
    monkeypatch.setattr(eg.uia, "GetFocusedControl", lambda: cell)
    monkeypatch.setattr(eg.uia, "ControlsAreSame", lambda *_: fault != "moved")
    assert eg.formula_bar(1, 7, cell) == (None if fault else "=2+2")


def formula_cell(ident, raw=None):
    return Obj(AutomationId=ident,
               GetPropertyValue=lambda prop: raw if prop == pv.uia.PropertyId.SpreadsheetItemFormulaProperty else "公式",
               GetPattern=lambda _: Obj(Value="4"))


def test_native_conflict_cannot_be_overruled_by_bar():
    bar = Mock(return_value="=1+3")
    assert not pv.matches(formula_cell("A1", "=2+2"), "=1+3", strict=True, active_formula=bar)
    bar.assert_not_called()
    assert not pv.matches(formula_cell("A1"), "=2+2", prior=(False, ""), active_formula=bar)
    assert pv.matches(formula_cell("A1"), "=1+3", prior=(True, "4"), strict=True, active_formula=bar)


def test_no_borrowed_evidence_for_neighbor(monkeypatch):
    monkeypatch.setattr(pv.escape_guard, "check", lambda: None)
    bar = Mock(return_value="=1+3")
    monkeypatch.setattr(eg, "formula_bar", bar)
    grid = Obj(GetItem=lambda r, c: formula_cell("A1" if c == 1 else "B1"))
    anchor = Obj(AutomationId="A1", GetPattern=lambda _: Obj(
        Row=1, Column=1, ContainingGrid=Obj(GetPattern=lambda _: grid)))
    verify, _ = pv.read_grid(anchor, "=1+3\t=1+3", strict=True, excel_target=(1, 7), counters={})
    assert not verify(lambda: None, anchor)
    bar.assert_called_once_with(1, 7, anchor)


@pytest.mark.parametrize("fault", ["", "foreign", "modeless", "unrelated", "prompt", "unknown"])
def test_modal_evidence(monkeypatch, fault):
    monkeypatch.setattr(eg.gui, "GetClassName", lambda h: "XLMAIN" if h == 1 else "NUIDialog")
    monkeypatch.setattr(eg.gui, "GetForegroundWindow", lambda: 2)
    monkeypatch.setattr(eg.gui, "GetAncestor", lambda *_: 4 if fault == "unrelated" else 1)
    monkeypatch.setattr(eg.gui, "IsWindowEnabled", lambda _: fault == "modeless")
    monkeypatch.setattr(eg.focus, "window_pid", lambda _: 88 if fault == "foreign" else 7)
    text = {"prompt": "您粘贴的数据与选择的数据大小不一样", "unknown": "拒绝访问"}.get(fault, "Excel 无法粘贴数据")
    label = Obj(ProcessId=7, IsOffscreen=False, ControlTypeName="TextControl", Name=text)
    dialog = Obj(ProcessId=7, IsOffscreen=False, ControlTypeName="WindowControl", GetChildren=lambda: [label])
    monkeypatch.setattr(eg.uia, "ControlFromHandle", lambda _: dialog)
    assert eg.paste_alert(1, 7, 2) == {"": "refused", "prompt": "size"}.get(fault)


def test_clipboard_wait_requires_unchanged_sequence(monkeypatch):
    monkeypatch.setattr(batch.ctypes.windll.user32, "GetOpenClipboardWindow", Mock(side_effect=[5, 0, 5]))
    monkeypatch.setattr(batch, "_clipboard_seq", Mock(side_effect=[9, 10]))
    monkeypatch.setattr(batch, "_sleep_interruptible", lambda _: None)
    receipt = Mock()
    batch._clipboard_ready(receipt, 9)
    receipt.guard.assert_called_with(check_element=True, before_write=True)
    with pytest.raises(focus.StopFocus, match="发生变化"):
        batch._clipboard_ready(receipt, 9)


@pytest.mark.parametrize("case", ["busy", "failure", "ok", "release failure"])
def test_preflight_has_one_dispatch_boundary(monkeypatch, case):
    owner = Mock()
    events = []

    def send(vk, down):
        events.append((vk, down))
        if case == "release failure" and not down:
            raise ValueError("release")

    monkeypatch.setattr(service, "get_controller", lambda: owner)
    monkeypatch.setattr(service.vp, "enabled", lambda: True)
    monkeypatch.setattr(service.vp, "check_buttons", lambda: None)
    monkeypatch.setattr(service, "sleep", lambda _: None)
    monkeypatch.setattr(service, "_send_shortcut_vk", send)
    desk = object.__new__(service.Desktop)
    barrier = Mock(return_value=case == "ok", side_effect=ValueError("input") if case == "failure" else None)
    if case in ("failure", "release failure"):
        with pytest.raises(ValueError):
            desk.shortcut("ctrl+v", grid_preflight=barrier)
    else:
        assert (desk.shortcut("ctrl+v", grid_preflight=barrier) is False) == (case == "busy")
    assert events[0] == (17, True) and events[-1] == (17, False)
    assert events[1:-1] == ([(86, True), (86, False)] if case == "ok" else [])
    assert owner.record_step_current.call_count == int(case == "ok")


def test_range_summary_never_includes_a_gap():
    steps = [{"op": "paste"}] * 10
    lines = [f"{i}. paste(verified=grid:2,len=5)" for i in range(1, 11)]
    assert batch._brief_details(steps, lines) == ["#1-10 verified=grid:2 ×10"]
    lines[6] = "7. FAILED([PASTE_UNCONFIRMED])"
    assert batch._brief_details(steps, lines) == ["#1,2,3,4,5,6,8,9,10 verified=grid:2 ×9", lines[6]]


def test_stride_summary_keeps_window_identity():
    steps = [{"op": "switch"}] * 10
    lines = [f"{i}. switch(hwnd:{i % 2 + 1})" for i in range(1, 11)]
    assert batch._brief_details(steps, lines) == ["#1-9/2 switch(hwnd:2) ×5", "#2-10/2 switch(hwnd:1) ×5"]


@pytest.mark.parametrize("case", ["stable", "changed", "other"])
def test_settle_replaces_provider_only_with_same_selected_value(monkeypatch, case):
    key = (11, "表", "B1")
    receipt = pv.Receipt(7, (7, 11, 3, 4), Mock(), 0, grid_address=key, prior_value="1")
    receipt.guard = Mock()
    cell = Obj(GetPattern=lambda _: Obj(Value="2" if case == "changed" else "1", IsSelected=True))
    monkeypatch.setattr(pv.escape_guard, "check", lambda: None)
    monkeypatch.setattr(pv.uia, "GetFocusedControl", lambda: cell)
    monkeypatch.setattr(eg, "grid_focus", lambda *args: cell)
    monkeypatch.setattr(pv, "address", lambda _: (11, "表", "C1") if case == "other" else key)
    if case == "stable":
        receipt.settle_grid()
        assert receipt.element is cell
    else:
        with pytest.raises(focus.StopFocus, match="未写入"):
            receipt.settle_grid()


@pytest.mark.parametrize("alert,code", [("size", "PROMPT"), ("refused", "REJECTED")])
def test_owned_alert_stops_before_readback_without_any_dialog_input(monkeypatch, alert, code):
    receipt = pv.Receipt(7, (7, 11, 3, 4), Mock(shared_input_at=0), 0,
                         grid_address=(11, "表", "B1"), reader=(Mock(), "grid:1"))
    monkeypatch.setattr(pv.gui, "GetForegroundWindow", lambda: 12)
    monkeypatch.setattr(eg, "paste_alert", lambda *_: alert)
    monkeypatch.setattr(pv.focus, "window_pid", lambda _: 11)
    monkeypatch.setattr(pv.focus, "window_stamp", lambda _: receipt.stamp)
    monkeypatch.setattr(pv.escape_guard, "check", lambda: None)
    with pytest.raises(focus.StopFocus, match="EXCEL_PASTE_" + code + ".*DISPATCHED_ONCE"):
        receipt.verify(lambda _: None, 1)
    receipt.reader[0].assert_not_called()


def test_recovery_requires_a_new_observation():
    read = Mock(return_value=True)
    receipt = pv.Receipt(7, (7, 11, 3, 4), Mock(shared_input_at=0), 0,
                         grid_address=(11, "表", "B1"), reader=(read, "grid:1"))
    calls = []

    def guard(**kwargs):
        calls.append(kwargs)
        if len(calls) == 2:
            receipt.foreground_epoch += 1

    receipt.guard = guard
    receipt._live_anchor = Mock(return_value=object())
    assert receipt.verify(lambda _: None, .5) == "verified=grid:1"
    assert read.call_count == 2


def test_foreground_cannot_outlive_verify_deadline(monkeypatch):
    receipt = pv.Receipt(7, (7, 11, 3, 4), Mock(shared_input_at=0), 0,
                         grid_address=(11, "表", "B1"), reader=(Mock(), "grid:1"))
    monkeypatch.setattr(pv.gui, "GetForegroundWindow", lambda: 12)
    monkeypatch.setattr(eg, "paste_alert", lambda *_: None)
    monkeypatch.setattr(pv.focus, "window_pid", lambda _: 11)
    monkeypatch.setattr(pv.focus, "window_stamp", lambda _: receipt.stamp)
    monkeypatch.setattr(pv.escape_guard, "check", lambda: None)
    with pytest.raises(focus.StopFocus, match="DISPATCHED_ONCE"):
        receipt.verify(lambda _: None, .03)
    receipt.reader[0].assert_not_called()


@pytest.mark.parametrize("fmt,allocated,stored", [(0, 0, 0), (8, 0, 0), (8, 123, 0), (8, 123, 1)])
def test_transient_marker_is_owned_by_windows_only_after_success(monkeypatch, fmt, allocated, stored):
    from windows_mcp.uia import core

    kernel = core.ctypes.windll.kernel32
    user = core.ctypes.windll.user32
    monkeypatch.setattr(user, "RegisterClipboardFormatW", Mock(return_value=fmt))
    monkeypatch.setattr(kernel, "GlobalAlloc", Mock(return_value=allocated))
    monkeypatch.setattr(user, "SetClipboardData", Mock(return_value=stored))
    monkeypatch.setattr(kernel, "GlobalFree", Mock())
    core._tag_transient_text()
    assert user.SetClipboardData.call_count == int(bool(allocated))
    assert kernel.GlobalFree.call_count == int(bool(allocated and not stored))


@pytest.mark.parametrize("allow,pid,disabled,kind,seconds", [
    (True, 11, False, "Net UI Tool Window", 2.5),
    (False, 11, False, "Net UI Tool Window", 1.5),
    (True, 13, False, "Net UI Tool Window", 1.5),
    (True, 11, True, "Net UI Tool Window", 1.5),
    (True, 11, False, "NUIDialog", 1.5),
])
def test_only_default_budget_for_own_nonmodal_tool_window_can_expand(monkeypatch, allow, pid, disabled, kind, seconds):
    receipt = pv.Receipt(7, (7, 11, 3, 4), Mock(shared_input_at=0), 0,
                         grid_address=(11, "表", "B1"), reader=(Mock(), "grid:1"), allow_tool_wait=allow)
    monkeypatch.setattr(pv.gui, "GetForegroundWindow", lambda: 12)
    monkeypatch.setattr(pv.gui, "GetClassName", lambda _: kind)
    monkeypatch.setattr(pv.gui, "IsWindowEnabled", lambda _: not disabled)
    monkeypatch.setattr(pv.focus, "window_pid", lambda _: pid)
    monkeypatch.setattr(pv, "time", Obj(monotonic=lambda: 50))
    receipt.guard = Mock(side_effect=focus.StopFocus("test"))
    with pytest.raises(focus.StopFocus):
        receipt.verify(lambda _: None, 1.5)
    receipt.guard.assert_called_once_with(read_deadline=50 + seconds)
