"""No real windows or data. Exercise Excel-specific boundaries in the UI provider."""

from types import SimpleNamespace as Obj
from unittest.mock import Mock

from PIL import Image
import pytest

from windows_mcp.desktop import excel_guard as eg, focus_recovery as focus, paste_verify as pv
from windows_mcp.desktop import window_capture as wc
from windows_mcp.tools import batch


def _cell(value, sheet="销售", name="D7", row=7, col=4, formula=False):
    ctrl = Obj(
        ClassName="XLSpreadsheetCell", AutomationId=name, ProcessId=11, IsPassword=False,
        IsEnabled=True, IsOffscreen=False,
        GetParentControl=lambda: Obj(GetParentControl=lambda: Obj(AutomationId=sheet)),
        GetPropertyValue=lambda k: ("公式" if formula and k == pv.uia.PropertyId.ItemStatusProperty else ""),
    )
    grid = Obj(GetItem=lambda r, c: ctrl)
    ctrl.GetPattern = lambda k: (
        Obj(Row=row, Column=col, ContainingGrid=Obj(GetPattern=lambda _: grid))
        if k == pv.uia.PatternId.GridItemPattern else Obj(Value=value)
    )
    return ctrl


def receipt(monkeypatch, before, after, text="5", **options):
    monkeypatch.setattr(pv.gui, "GetForegroundWindow", lambda: 7)
    monkeypatch.setattr(pv.focus, "window_stamp", lambda _: (7, 11, 3, 4))
    monkeypatch.setattr(pv.escape_guard, "check", lambda: None)
    monkeypatch.setattr(pv.uia, "GetFocusedControl", Mock(side_effect=after))
    return pv.Receipt(7, (7, 11, 3, 4), Mock(shared_input_at=0), 0,
                      pv.read_grid(before, text, **options), before, pv.address(before))


def test_refresh_provider_without_replaying_write(monkeypatch):
    first = _cell("3")
    final = _cell("5")
    r = receipt(monkeypatch, first, [None, first, final, final], results=["5"])
    assert r.verify(lambda _: None, .4) == "verified=grid:1"


@pytest.mark.parametrize("replacement", [
    _cell("5", sheet="库存"), _cell("5", name="E7"), _cell("5", row=9), _cell("3"),
])
def test_reject_stale_or_moved_anchor(monkeypatch, replacement):
    r = receipt(monkeypatch, _cell("5"), [replacement])
    with pytest.raises(focus.StopFocus, match="PASTE_UNCONFIRMED"):
        r.verify(lambda _: None, 0)


def test_same_formula_preimage_not_accepted_on_new_provider(monkeypatch):
    r = receipt(monkeypatch, _cell("5", formula=True), [_cell("5", formula=True)], "=A1+2")
    with pytest.raises(focus.StopFocus, match="PASTE_UNCONFIRMED"):
        r.verify(lambda _: None, 0)


def test_detect_sheet_change_during_verification(monkeypatch):
    r = receipt(monkeypatch, _cell("3"), [_cell("5"), _cell("5", sheet="Other")])
    with pytest.raises(focus.StopFocus, match="PASTE_UNCONFIRMED"):
        r.verify(lambda _: None, .1)


@pytest.mark.parametrize("name", ["", "A:A", "x?", "x]", "x\\", "1\nx", "'bad", "a" * 32, None])
def test_illegal_sheet_rejected_before_first_key(name):
    with pytest.raises(ValueError):
        batch._parse_steps([["right"], dict(op="rename_sheet", name=name, expected_sheet="Sheet1")])


def test_sheet_name_accepted():
    assert batch._parse_steps([dict(op="rename_sheet", name="经营看板", expected_sheet="Sheet1")])


def test_reject_alt_without_live_keytips(monkeypatch):
    monkeypatch.setattr(eg, "check_target", Mock())
    monkeypatch.setattr(eg, "time", Obj(monotonic=Mock(side_effect=[0, .4])))
    monkeypatch.setattr(eg, "ribbon_ready", lambda h: False)
    with pytest.raises(focus.StopFocus, match="CONTEXT_LOST"):
        eg.require_ribbon(Mock(), 123)


def test_interrupted_ribbon_does_not_resume(monkeypatch):
    owner = Obj(shared_input_at=5)
    session = Obj(owner=owner, last_input=3, checkpoint=Mock(), target=((7, 11, 3, 4), "Excel"))
    monkeypatch.setattr(eg.gui, "GetForegroundWindow", lambda: 7)
    with pytest.raises(focus.StopFocus, match="FOCUS_CHANGED"):
        eg.require_ribbon(session, 7)


def test_chart_selected_no_goto(monkeypatch):
    monkeypatch.setattr(eg, "check_target", Mock())
    monkeypatch.setattr(eg.uia, "GetFocusedControl", lambda: Obj(ProcessId=11, ControlTypeName="ImageControl"))
    with pytest.raises(focus.StopFocus, match="CONTEXT_LOST"):
        eg.require_grid_for_goto(Obj(target=((7, 11, 3, 4), "Excel")), 7)


@pytest.mark.parametrize("where", ["chart", "grid", "renamed", "different", "editor", "lost", "wrong_sheet", "pane"])
def test_only_exit_the_confirmed_chart(monkeypatch, where):
    step = dict(op="exit_chart", name="图表 1", expected_sheet="统计")
    assert batch._parse_steps([step]) == [step]
    desktop = Mock()
    session = Obj(target=((7, 11, 3, 4), "Excel"))
    cfg = dict(focus=session, default_window="hwnd:7", lost_context=where == "lost")
    monkeypatch.setattr(eg.gui, "GetClassName", lambda _: "XLMAIN")
    monkeypatch.setattr(eg, "check_target", Mock())
    monkeypatch.setattr(batch, "escape_guard", Mock())
    monkeypatch.setattr(batch.vp, "check_buttons", Mock())
    monkeypatch.setattr(batch, "_sleep_interruptible", Mock())
    monkeypatch.setattr(batch, "time", Obj(monotonic=Mock(side_effect=[0, 1])))
    ctrl = Obj(ProcessId=11, ClassName="XLSpreadsheetCell" if where == "grid" else "",
               IsEnabled=True, IsOffscreen=False, Name="图表 2" if where == "renamed" else "图表 1",
               ControlTypeName="EditControl" if where == "editor" else "ImageControl")
    monkeypatch.setattr(eg.uia, "GetFocusedControl", lambda: ctrl)
    monkeypatch.setattr(eg.uia, "ControlsAreSame", lambda a,b: where != "different")
    pane = Mock(side_effect=[False, True, True]) if where == "pane" else Mock(return_value=False)
    monkeypatch.setattr(eg, "grid_pane", pane)
    check = Mock(side_effect=[focus.StopFocus("[VIEW_MISMATCH]"), None]
                 if where in ("wrong_sheet", "pane") else None)
    monkeypatch.setattr(batch, "_sheet_context", check)
    if where in ("grid", "chart", "pane"):
        assert batch._exit_chart(desktop, step, cfg).startswith("exit_chart(")
    else:
        with pytest.raises(focus.StopFocus):
            batch._exit_chart(desktop, step, cfg)
    if where == "pane":
        assert [c.args for c in desktop.shortcut.call_args_list] == [("esc",), ("ctrl+home",)]
        check.assert_called_with(7, "统计", settle=.85)
        assert pane.call_count == 3
    elif where in ("chart", "wrong_sheet"):
        desktop.shortcut.assert_called_once_with("esc")
        check.assert_called_once_with(7, "统计", settle=.18)
    else:
        desktop.shortcut.assert_not_called()


@pytest.mark.parametrize("where", ["sheet", "editor", "other", "stale", "moved", "hidden"])
def test_grid_pane_must_belong_to_active_workbook(monkeypatch, where):
    monkeypatch.setattr(eg.gui, "FindWindowEx", lambda *a: 13)
    monkeypatch.setattr(eg.gui, "IsWindowVisible", lambda _: where != "hidden")
    monkeypatch.setattr(eg.gui, "IsWindowEnabled", lambda _: True)
    monkeypatch.setattr(eg.gui, "GetParent", lambda _: 13)
    monkeypatch.setattr(eg.gui, "GetClassName", lambda _: "EXCEL=" if where == "editor" else "EXCEL7")
    monkeypatch.setattr(eg, "focused_child", Mock(side_effect=[14, 15 if where == "moved" else 14]))
    ctrl = Obj(ProcessId=12 if where == "other" else 11, ClassName="XLDESK",
               ControlTypeName="PaneControl", NativeWindowHandle=20 if where == "stale" else 13,
               IsEnabled=True, IsOffscreen=False)
    monkeypatch.setattr(eg.uia, "GetFocusedControl", lambda: ctrl)
    assert eg.grid_pane(7, 11) == (where == "sheet")


def test_exit_chart_requires_known_name_and_sheet():
    with pytest.raises(ValueError):
        batch._parse_steps([["alt"], dict(op="exit_chart", expected_sheet="统计")])


def test_identical_sheet_titles_and_minimized_hidden_extensions(monkeypatch):
    titles = ["Book.xlsx - Excel", "Book [只读] - Excel", "Book.xlsm - Excel", "Book2.xlsx - Excel"]
    monkeypatch.setattr(eg.gui, "EnumWindows", lambda func, arg: [func(h, arg) for h in range(4)])
    monkeypatch.setattr(eg.gui, "IsWindowVisible", lambda h: True)
    monkeypatch.setattr(eg.gui, "GetClassName", lambda h: "XLMAIN")
    monkeypatch.setattr(eg.gui, "GetWindowText", lambda h: titles[h])
    monkeypatch.setattr(eg.gui, "IsIconic", lambda h: h == 1)
    monkeypatch.setattr(eg.focus, "window_pid", lambda h: h + 55)
    assert eg.matching_workbooks("BOOK.xlsx") == [(0, 55, False), (1, 56, True)]
    assert "[EXCEL_NAME_CONFLICT]" in eg.preflight("Book.xlsx")


@pytest.mark.parametrize("name", ["c:\\file.xlsx", "..\\x.xlsx", "a|b.xlsx", "a.exe", "file.xlsx:stream"])
def test_preflight_not_a_path_or_pattern(name):
    with pytest.raises(ValueError):
        eg.workbook_name(name)


@pytest.mark.parametrize("other, pid, block", [(2, 11, True), (2, 12, False), (1, 11, False)])
def test_save_as_conflict_is_process_scoped(monkeypatch, other, pid, block):
    monkeypatch.setattr(eg.gui, "GetClassName", lambda h: "#32770")
    monkeypatch.setattr(eg.gui, "GetWindowText", lambda h: "另存为")
    monkeypatch.setattr(eg.focus, "window_pid", lambda h: 11)
    monkeypatch.setattr(eg.gui, "GetAncestor", lambda h, k: 1)
    monkeypatch.setattr(eg, "matching_workbooks", lambda name: [(other, pid, False)])
    if block:
        with pytest.raises(focus.StopFocus, match="EXCEL_NAME_CONFLICT"):
            eg.guard_save_as(99, "Book.xlsx")
    else:
        eg.guard_save_as(99, "Book.xlsx")


def test_torn_excel_frame_redraws_but_empty_canvas_allowed(monkeypatch):
    target = wc.Target((7, 11, 3, 4, 0, 0, 1200, 900), "demo")
    torn = Image.new("RGB", (1200, 900), "white")
    torn.paste("#545454", (0, 0, 1200, 80))
    blank = torn.copy()
    torn.paste("#606060", (0, 200, 40, 300))
    good = torn.copy()
    good.paste("#606060", (0, 200, 40, 820))
    monkeypatch.setattr(wc.gui, "FindWindowEx", lambda *args: 9)
    monkeypatch.setattr(wc.gui, "IsWindowVisible", lambda h: True)
    monkeypatch.setattr(wc.gui, "GetWindowRect", lambda h: (0, 200, 1200, 840))
    monkeypatch.setattr(wc.gui, "GetClassName", lambda h: "XLMAIN")
    monkeypatch.setattr(wc, "_render", Mock(side_effect=[torn, good]))
    monkeypatch.setattr(batch.escape_guard, "check", lambda: None)
    repaint = Mock()
    monkeypatch.setattr(wc, "request_excel_redraw", repaint)
    assert wc._excel_layout_valid(target, blank)
    assert wc.capture(target) is good
    repaint.assert_called_once_with(target.key[:4])


def test_never_retry_clipboard_if_changed(monkeypatch):
    monkeypatch.setattr(batch, "_clipboard_seq", Mock(side_effect=[10, 11]))
    read = Mock(return_value=None)
    monkeypatch.setattr(batch.uia, "GetClipboardSnapshot", read)
    with pytest.raises(focus.StopFocus):
        batch._clipboard_before_write(Mock())
    read.assert_called_once()


def test_busy_clipboard_reacquired_only_before_write(monkeypatch):
    monkeypatch.setattr(batch, "_clipboard_seq", lambda: 12)
    monkeypatch.setattr(batch, "_sleep_interruptible", lambda _: None)
    monkeypatch.setattr(batch.uia, "GetClipboardSnapshot", Mock(side_effect=[None, []]))
    guard = Mock()
    assert batch._clipboard_before_write(guard) == (12, [])
    assert guard.call_count == 2


@pytest.mark.parametrize("kind", ["same_pid", "minimized", "ambiguous", "user_input", "new", "other"])
def test_wait_only_accepts_unique_fresh_excel_pid(monkeypatch, kind):
    session = Obj(checkpoint=Mock(), owner=Obj(shared_input_at=int(kind == "user_input")))
    found = [(77, 123, False), (88, 456, kind == "minimized")]
    if kind == "ambiguous":
        found.append((99, 789, False))
    monkeypatch.setattr(eg, "matching_workbooks", lambda name: found)
    monkeypatch.setattr(eg.gui, "GetForegroundWindow", lambda: 77 if kind == "other" else 88)
    monkeypatch.setattr(eg.gui, "IsWindowEnabled", lambda h: True)
    monkeypatch.setattr(focus, "window_stamp", lambda h: (h, 456, 1122, 0))
    monkeypatch.setattr(focus, "input_warning", lambda h: "")
    old = {123, 456} if kind == "same_pid" else {123}
    if kind == "new":
        assert eg.await_instance(session, "Book.xlsx", old, 0, .3) == (88, 456)
        assert session.checkpoint.call_count >= 3
    else:
        with pytest.raises(focus.StopFocus):
            eg.await_instance(session, "Book.xlsx", old, 0, 0)


def test_explorer_double_click_preflight(monkeypatch):
    monkeypatch.setattr(eg.gui, "GetClassName", lambda h: "CabinetWClass" if h == 1 else "#32770")
    matching = Mock(return_value=[(9, 13, True)])
    monkeypatch.setattr(eg, "matching_workbooks", matching)
    eg.guard_explorer_open(1, "folder")
    eg.guard_explorer_open(2, "Book.xlsx")
    matching.assert_not_called()
    with pytest.raises(focus.StopFocus, match="EXCEL_NAME_CONFLICT"):
        eg.guard_explorer_open(1, "Book.xlsx")


def test_await_excel_only_allowed_as_terminal_check():
    wait = dict(op="await_excel", name="Book.xlsx")
    assert batch._parse_steps([["enter"], wait])[-1] == wait
    with pytest.raises(ValueError):
        batch._parse_steps([wait])
    with pytest.raises(ValueError):
        batch._parse_steps([["enter"], wait, ["enter"]])


def test_shared_timing_defaults_not_changed(monkeypatch):
    monkeypatch.delenv("WINDOWS_MCP_RETURN_AFTER", raising=False)
    assert (focus.INTERVAL, focus.LIMIT, focus.return_after()) == (3, 15, 8)
