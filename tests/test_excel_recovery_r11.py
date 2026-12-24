"""Simulated modal controls only. No keyboard, pointer or Excel instance is needed."""

from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest

from windows_mcp.desktop import excel_guard as eg, service, virtual_pointer as vp
from windows_mcp.tools import batch


def node(kind, name="", children=()):
    return Obj(ProcessId=77, IsOffscreen=False, ControlTypeName=kind + "Control",
               Name=name, GetChildren=lambda: children)


@pytest.fixture
def prompt(monkeypatch):
    # Same window, radio labels and initial destructive selection as the observed
    # Excel prompt. No selection bit is sufficient to authorize a confirmation.
    label = node("Text", "“文档恢复”任务窗格中包含有未曾打开的已恢复文件。下次启动 Excel 时是否要查看这些文件?")
    yes = node("RadioButton", "是，我想以后查看这些文件(Y)。")
    no = node("RadioButton", "否，删除这些文件。我已保存了需要的文件(N)。")
    no.IsSelected = True
    choices = [label, yes, no, node("Button", "确定"), node("Button", "取消")]
    root = node("Window", children=[node("Pane", children=choices)])
    monkeypatch.setattr(eg.gui, "GetForegroundWindow", lambda: 21)
    monkeypatch.setattr(eg.gui, "GetClassName", lambda h: "XLMAIN" if h == 20 else "NUIDialog")
    monkeypatch.setattr(eg.gui, "GetWindowText", lambda h: "Microsoft Excel")
    monkeypatch.setattr(eg.gui, "GetAncestor", lambda h, kind: 20)
    monkeypatch.setattr(eg.focus, "window_pid", lambda h: 77)
    monkeypatch.setattr(eg.uia, "ControlFromHandle", Mock(return_value=root))
    monkeypatch.setattr(eg.activity, "count", Mock())
    monkeypatch.setattr(batch.escape_guard, "check", lambda: None)
    monkeypatch.setattr(service, "get_controller", Mock())
    monkeypatch.setattr(vp, "check_buttons", lambda: None)
    monkeypatch.setattr(vp, "enabled", lambda: True)
    monkeypatch.setattr(service, "_send_shortcut_vk", Mock())
    return choices


@pytest.mark.parametrize("op", [
    "click", "click_idx", "click_text", "invoke_text", "shortcut", "paste", "set_value", "type", "select_cell",
])
def test_batch_stops_before_input_even_for_nested_steps(prompt, op):
    desktop = Mock()
    step = {"op": op, "shortcut": "enter", "text": "确定", "index": 2, "rev": 10}
    with pytest.raises(eg.focus.StopFocus, match="EXCEL_RECOVERY_GUARD"):
        batch._run_step(desktop, Mock(), step, depth=1)
    assert not desktop.mock_calls
    eg.activity.count.assert_called_once_with("excel_recovery_stops")


def test_batch_cannot_ignore_recovery_guard(monkeypatch, prompt):
    desktop, tools = Mock(), {}
    server = Obj(tool=lambda **kwargs: lambda fn: tools.update({kwargs["name"]: fn.__wrapped__}))
    batch.register(server, get_desktop=lambda: desktop, get_analytics=lambda: None)
    monkeypatch.setattr(batch, "get_controller", Mock())
    monkeypatch.setattr(batch, "_before_step", Mock())
    monkeypatch.setattr(batch.escape_guard, "reset", lambda: False)
    monkeypatch.setattr(batch.escape_guard, "is_aborted", lambda: False)
    monkeypatch.setattr(batch.focus, "Session", Mock(return_value=Obj(expired=False)))
    result = tools["Batch"](
        steps=[{"op": "click_idx", "index": 2, "rev": 10}, ["enter"]], stop_on_error=False,
    )
    assert "EXCEL_RECOVERY_GUARD" in result and "0/2" in result
    batch._before_step.assert_called_once()
    assert not desktop.mock_calls


@pytest.mark.parametrize("shortcut", ["Return", "enter", "space", "alt+n", "alt+f4"])
def test_standalone_keyboard_guard(prompt, shortcut):
    with pytest.raises(eg.focus.StopFocus, match="EXCEL_RECOVERY_GUARD"):
        object.__new__(service.Desktop).shortcut(shortcut)
    service._send_shortcut_vk.assert_not_called()


def test_dialog_appears_after_modifier_only_releases_modifier(monkeypatch, prompt):
    monkeypatch.setattr(eg.gui, "GetForegroundWindow", Mock(side_effect=[20, 21]))
    monkeypatch.setattr(service, "sleep", lambda _: None)
    with pytest.raises(eg.focus.StopFocus, match="EXCEL_RECOVERY_GUARD"):
        object.__new__(service.Desktop).shortcut("ctrl+enter")
    assert [entry.args for entry in service._send_shortcut_vk.call_args_list] == [(0x11, True), (0x11, False)]


@pytest.mark.parametrize("choice", [1, 2, 3, 4])
def test_virtual_pointer_does_not_select_or_confirm(monkeypatch, prompt, choice):
    target = prompt[choice]
    target.IsEnabled = True
    target.GetInvokePattern = Mock()
    target.GetSelectionItemPattern = Mock()
    monkeypatch.setattr(vp, "_window", lambda pt: 21)
    monkeypatch.setattr(vp, "_position", None)
    monkeypatch.setattr(vp.uia, "ControlFromPoint", lambda *pt: target)
    monkeypatch.setattr(vp.activity, "pointer", Mock())
    with pytest.raises(eg.focus.StopFocus, match="EXCEL_RECOVERY_GUARD"):
        vp.click((10, 20), "left", 1)
    target.GetInvokePattern.assert_not_called()
    target.GetSelectionItemPattern.assert_not_called()


@pytest.mark.parametrize("kind, text", [
    ("#32770", "The Document Recovery task pane contains recovered files."),
    ("bosa_sdm_XL9", "No, &remove the files. I have saved the files I need."),
    ("NUIDialog", "否，删除这些文件。我已保存了需要的文件(N)。"),
    ("NUIDialog", "是，我想以后查看这些文件(Y)。"),
    ("NUIDialog", "文件復原"),
])
def test_partial_dialog_is_still_protected(monkeypatch, prompt, kind, text):
    prompt[:] = [node("RadioButton", text)]
    monkeypatch.setattr(eg.gui, "GetClassName", lambda h: "XLMAIN" if h == 20 else kind)
    with pytest.raises(eg.focus.StopFocus, match="EXCEL_RECOVERY_GUARD"):
        eg.guard_recovery_dialog()


@pytest.mark.parametrize("fault", ["empty", "failed", "foreign", "hidden", "overflow", "ownerless"])
def test_uncertain_excel_prompt_blocks_without_fallback(monkeypatch, prompt, fault):
    if fault == "empty":
        prompt.clear()
    elif fault == "failed":
        eg.uia.ControlFromHandle.side_effect = OSError()
    elif fault == "foreign":
        eg.uia.ControlFromHandle.return_value.ProcessId = 88
    elif fault == "hidden":
        eg.uia.ControlFromHandle.return_value.IsOffscreen = True
    elif fault == "overflow":
        prompt[:] = [node("Text", "message")] * 41
    else:
        monkeypatch.setattr(eg.gui, "GetAncestor", lambda *_: 21)
        monkeypatch.setattr(eg.psutil, "Process", lambda _: Obj(name=lambda: "EXCEL.EXE"))
    with pytest.raises(eg.focus.StopFocus, match="EXCEL_RECOVERY_GUARD"):
        eg.guard_recovery_dialog()


@pytest.mark.parametrize("kind", ["workbook", "save as", "foreign process", "ordinary", "paste prompt"])
def test_no_guard_on_unrelated_windows(monkeypatch, prompt, kind):
    if kind == "workbook":
        monkeypatch.setattr(eg.gui, "GetClassName", lambda h: "XLMAIN")
    elif kind == "save as":
        monkeypatch.setattr(eg.gui, "GetWindowText", lambda h: "另存为")
    elif kind == "foreign process":
        monkeypatch.setattr(eg.focus, "window_pid", lambda h: 88 if h == 20 else 77)
        monkeypatch.setattr(eg.psutil, "Process", lambda _: Obj(name=lambda: "other.exe"))
    else:
        prompt[:] = [node("Text", "另一个提示" if kind == "ordinary" else "Excel 无法粘贴数据")]
    eg.guard_recovery_dialog()
    eg.activity.count.assert_not_called()
    if kind in ("workbook", "save as", "foreign process"):
        eg.uia.ControlFromHandle.assert_not_called()
