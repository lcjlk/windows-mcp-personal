"""Failure boundaries for R9. No live windows, keystrokes or clipboard."""

from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest

from windows_mcp.desktop import excel_guard as eg, focus_recovery as focus, paste_verify as pv
from windows_mcp.tools import batch


@pytest.mark.parametrize("fault", [
    None, "other hwnd", "other native", "other pid", "other sheet", "other cell",
    "unselected", "sheet inactive", "new focus", "hidden", "not grid",
])
def test_linked_chart_only_with_live_selected_cell(monkeypatch, fault):
    native = Obj(NativeWindowHandle=31)
    book = Obj(ClassName="ExcelGrid", GetParentControl=lambda: native)
    sheet = Obj(AutomationId="表", ProcessId=18, GetParentControl=lambda: book,
                GetPattern=lambda _: Obj(IsSelected=fault != "sheet inactive"))
    cell = Obj(AutomationId="A1" if fault == "other cell" else "B1", ProcessId=18,
               ClassName="XLSpreadsheetCell", IsEnabled=True, IsOffscreen=fault == "hidden",
               GetPattern=lambda _: Obj(IsSelected=fault != "unselected"),
               GetParentControl=lambda: grid)
    get_item = Mock(return_value=cell)
    grid = Obj(ClassName="XLSpreadsheetGrid", GetParentControl=lambda: sheet,
               GetPattern=lambda _: Obj(GetItem=get_item))
    sheet.GetFirstChildControl = lambda: grid
    chart = Obj(ControlTypeName="ImageControl", ProcessId=18, IsOffscreen=False, IsEnabled=True,
                GetParentControl=lambda: sheet)
    monkeypatch.setattr(eg, "focused_child", lambda _: 30 if fault == "other native" else 31)
    monkeypatch.setattr(eg.gui, "GetForegroundWindow", lambda: 9 if fault == "other hwnd" else 1)
    monkeypatch.setattr(eg.gui, "GetClassName", lambda _: "EDIT" if fault == "not grid" else "EXCEL7")
    monkeypatch.setattr(eg.focus, "window_pid", lambda _: 33 if fault == "other pid" else 18)
    monkeypatch.setattr(eg.uia, "GetFocusedControl", lambda: chart)
    monkeypatch.setattr(eg.uia, "ControlsAreSame", lambda *_: fault != "new focus")
    selected = eg.grid_focus(1, chart, "B1", "错" if fault == "other sheet" else "表")
    assert selected is (chart if fault else cell)
    if not fault:
        get_item.assert_called_once_with(1, 2)


@pytest.mark.parametrize("value", ["", "XFE1", "A0", "A1048577", "B1:C1", None])
def test_no_linked_guess(value):
    chart = Obj(ControlTypeName="ImageControl")
    assert eg.grid_focus(1, chart, value, "表") is chart


@pytest.mark.parametrize("boundary", [(4, 3), (2, 5), (2, 2), (1, 3)])
def test_oversized_selection(monkeypatch, boundary):
    monkeypatch.setattr(pv.escape_guard, "check", lambda: None)
    grid = Obj(GetItem=lambda r, c: Obj(GetPattern=lambda _: Obj(IsSelected=(r, c) == boundary)))
    with pytest.raises(focus.StopFocus, match="选区大于"):
        pv.check_selection(grid, 2, 3, 2, 2)


@pytest.mark.parametrize("case", ["overlay", "empty", "external", "user", "write"])
def test_transient_window_recovery_read_only(monkeypatch, case):
    monkeypatch.setattr(pv.escape_guard, "check", lambda: None)
    monkeypatch.setattr(pv.gui, "GetForegroundWindow", Mock(side_effect=[0 if case == "empty" else 12, 7]))
    monkeypatch.setattr(pv.focus, "window_pid", lambda _: 33 if case == "external" else 11)
    monkeypatch.setattr(pv.focus, "window_stamp", lambda _: (7, 11, 3, 4))
    rec = pv.Receipt(7, (7, 11, 3, 4), Mock(shared_input_at=int(case == "user")), 0,
                     grid_address=(11, "表", "B1"))
    if case in ("overlay", "empty"):
        rec.guard(read_deadline=pv.time.monotonic() + 1)
    else:
        with pytest.raises(focus.StopFocus):
            rec.guard(read_deadline=None if case == "write" else pv.time.monotonic()+1)


@pytest.mark.parametrize("op", ["switch", "ensure_window", "await_window"])
@pytest.mark.parametrize("target", ["hwnd:0", "HWND:-2", "hwnd:abc", "hwnd:1|Excel", "hwnd:4294967296"])
def test_invalid_handle_rejected_before_keys(op, target):
    with pytest.raises(ValueError, match="hwnd"):
        batch._parse_steps([["right"], dict(op=op, name=target)])


def test_brief_receipts_keep_failures_and_grades():
    steps = [{"op": "paste"}] * 7
    lines = [f"{n}. paste(verified=grid:2,len=9)" for n in range(1, 5)]
    lines.extend(["5. paste(verified=grid:1,linked,len=4)",
                  "6. paste(verified=grid:1,formula_presence:1,len=7)",
                  "7. FAILED([PASTE_UNCONFIRMED] [DISPATCHED_ONCE])"])
    result = batch._brief_details(steps, lines)
    assert result == ["#1,2,3,4 verified=grid:2 ×4", *lines[4:]]
    assert batch._brief_details(steps[:3], lines[:3]) == lines[:3]


def test_switch_summary_does_not_merge_distinct_handles():
    steps = [{"op": "switch"}] * 4
    lines = [f"{i}. switch(hwnd:{i % 2 + 1})" for i in range(1, 5)]
    assert batch._brief_details(steps, lines) == ["#1,3 switch(hwnd:2) ×2", "#2,4 switch(hwnd:1) ×2"]
