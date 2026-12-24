"""Fake Excel UIA grid. No application launch, input, clipboard, or real workbook."""

from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from windows_mcp.desktop import excel_guard, excel_select as es, focus_recovery as focus
from windows_mcp.tools import batch


def step(cell="A4", sheet="销售明细"):
    return dict(op="select_cell", expected_cell=cell, expected_sheet=sheet)


@pytest.mark.parametrize(("address", "indices"), [
    ("A1", (1, 1)), ("B8", (8, 2)), ("AA12", (12, 27)), ("XFD1048576", (1048576, 16384)),
])
def test_indices(address, indices):
    assert es.check_step(step(address)) == indices


@pytest.mark.parametrize("address", [None, 12, "=1", "A0", "A00", "A04", "a4", "A4:B7", "$A$4",
                                    "A4!", "A4\n", "XFE1", "XFD1048577", "Sheet1!A4", "A１"])
def test_no_name_or_expression(address):
    with pytest.raises(ValueError):
        batch._parse_steps([step(address)])


@pytest.mark.parametrize("sheet", [None, "", "  ", "a/b", "a]b", "a!\x01", "a" * 32])
def test_requires_sheet(sheet):
    with pytest.raises(ValueError):
        batch._parse_steps([step(sheet=sheet)])


@pytest.fixture
def grid(monkeypatch):
    g = NS(sheet=NS(AutomationId="销售明细"), native=56, state="ok", dispatched=0)
    g.session = NS(target=((10, 72),), owner=NS(shared_input_at=0), last_input=0)
    g.parent = NS(GetParentControl=lambda: g.sheet)
    g.parent.GetPattern = lambda _: NS(GetItem=get_item)

    def choose(waitTime):
        assert waitTime == 0
        g.dispatched += 1
        if g.state == "no movement":
            return True
        g.here = g.new
        if g.state == "wrong focus":
            g.here = g.other
        if g.state == "user":
            g.session.owner.shared_input_at = 1
        if g.state == "com failure":
            raise OSError("disconnected")
        return True

    def cell(name):
        c = NS(ClassName="XLSpreadsheetCell", AutomationId=name, ProcessId=72, IsEnabled=True,
               IsPassword=False, IsOffscreen=False, GetParentControl=lambda: g.parent)
        c.GetPattern = lambda _: NS(ContainingGrid=g.parent, IsSelected=c is g.here or g.state == "tiled",
                                    Select=choose)
        return c

    def get_item(row, col):
        return g.new if (row, col) == (4, 1) else g.other

    g.here, g.new, g.other = cell("A1"), cell("A4"), cell("A5")
    monkeypatch.setattr(es.uia, "GetFocusedControl", lambda: g.here)
    monkeypatch.setattr(es.uia, "ControlsAreSame", lambda a, b: a is b)
    monkeypatch.setattr(es.gui, "GetClassName", lambda h: {10: "XLMAIN", 56: "EXCEL7", 61: "Edit"}[h])
    monkeypatch.setattr(excel_guard, "focused_child", lambda h: g.native)
    monkeypatch.setattr(es.paste_verify.escape_guard, "check", lambda: None)

    def checkpoint(session, hwnd):
        if hwnd != 10 or session.last_input != session.owner.shared_input_at:
            raise focus.StopFocus("FOCUS_CHANGED")

    monkeypatch.setattr(excel_guard, "check_target", checkpoint)
    return g


@pytest.mark.parametrize("state", ["ok", "com failure"])
def test_select_single_dispatch_verify_by_live_selection(grid, state):
    grid.state = state
    assert es.select(grid.session, 10, step()) == "select_cell(A4,verified)"
    assert grid.dispatched == 1 and grid.here is grid.new


@pytest.mark.parametrize("attr,value", [
    ("IsPassword", True), ("IsOffscreen", True), ("IsEnabled", False),
    ("ProcessId", 71), ("AutomationId", "B4"), ("ClassName", "ImageControl"),
])
def test_reject_unrelated_target(grid, attr, value):
    setattr(grid.new, attr, value)
    with pytest.raises(focus.StopFocus, match="VIEW_MISMATCH"):
        es.select(grid.session, 10, step())
    assert grid.dispatched == 0


@pytest.mark.parametrize("fault", ["wrong sheet", "editor", "different window", "chart"])
def test_no_dispatch_outside_verified_grid(grid, fault):
    if fault == "editor":
        grid.native = 61
    if fault == "chart":
        grid.here.ClassName = "ImageControl"
    with pytest.raises(focus.StopFocus):
        es.select(grid.session, 11 if fault == "different window" else 10,
                  step(sheet="库存管理") if fault == "wrong sheet" else step())
    assert grid.dispatched == 0


@pytest.mark.parametrize("state,code", [
    ("no movement", "CELL_SELECTION_UNCONFIRMED"), ("wrong focus", "CELL_SELECTION_UNCONFIRMED"),
    ("user", "FOCUS_CHANGED"), ("tiled", "PASTE_UNCONFIRMED"),
])
def test_never_redispatch_uncertain_selection(monkeypatch, grid, state, code):
    grid.state = state
    monkeypatch.setattr(es, "time", NS(monotonic=Mock(side_effect=[0, 1])))
    with pytest.raises(focus.StopFocus, match=code):
        es.select(grid.session, 10, step())
    assert grid.dispatched == 1


@pytest.mark.parametrize("target", ["A4", "A5", None])
def test_batch_cell_anchor_is_checked_even_across_wait(monkeypatch, grid, target):
    monkeypatch.setattr(batch, "ctypes", NS(windll=NS(user32=NS(GetForegroundWindow=lambda: 10))))
    monkeypatch.setattr(batch, "input_warning", lambda _: "")
    monkeypatch.setattr(excel_guard, "guard_recovery_dialog", lambda: None)
    monkeypatch.setattr(batch.vp, "check_buttons", lambda: None)
    monkeypatch.setattr(batch.vp, "enabled", lambda: True)
    paste = Mock(return_value="paste(verified=grid:1,len=1)")
    monkeypatch.setattr(batch, "_paste_text", paste)
    owner = NS(shared_input_at=0, record_step_current=Mock(), checkpoint_current=Mock())
    cfg = {"focus": grid.session, "default_window": "hwnd:10", "lost_context": True}
    assert batch._run_step(None, owner, step(), ctx_cfg=cfg) == "select_cell(A4,verified)"
    batch._run_step(None, owner, {"op": "wait", "duration": 0}, ctx_cfg=cfg)
    write = dict(op="paste", expected_sheet="销售明细", expected_cell=target, text="1")
    if target == "A4":
        batch._run_step(None, owner, write, ctx_cfg=cfg)
        assert cfg["verified_cell"] == (10, "销售明细", "A4")
        paste.assert_called_once()
    else:
        with pytest.raises(focus.StopFocus, match="CONTEXT_LOST"):
            batch._run_step(None, owner, write, ctx_cfg=cfg)
        paste.assert_not_called()
