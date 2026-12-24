"""Explorer provider simulations only. No desktop, filesystem or clipboard changes."""

from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest

from windows_mcp.desktop import explorer_rename as rename
from windows_mcp.tools import batch


STEP = dict(op="rename_item", rename_from="新建文件夹", text="新目录 01")


@pytest.mark.parametrize("name", [
    "", None, 7, ".", "..", "NUL.txt", "com1", "a/child", r"a\child", "x\n", "a:", "X?",
    "a.", "a ", "a\u0000a", "a|b", "😀" * 128, "新建文件夹",
])
def test_batch_rejects_bad_name_before_shortcut(name):
    with pytest.raises(ValueError):
        batch._parse_steps([["ctrl+shift+n"], dict(STEP, text=name)])


@pytest.mark.parametrize("extra", [
    dict(rename_from=""), dict(loc=[10, 12]), dict(press_enter=True), dict(require_verified=False),
])
def test_strict_contract(extra):
    with pytest.raises(ValueError):
        rename.validate(dict(STEP, **extra))


@pytest.fixture
def ui(monkeypatch):
    assert batch._parse_steps([["ctrl+shift+n"], STEP])[1] == STEP
    model = Obj(
        fg=7, edit=8, now=0, stamp=(7, 100, 10, 20), seq=17, clipboard="before",
        sent=[], owner=Mock(shared_input_at=0), enabled=True, original="新建文件夹",
    )
    model.value = Obj(Value=model.original, IsReadOnly=False)
    view = model.view = Obj(
        ClassName="UIItemsView", ProcessId=100, NativeWindowHandle=9,
        GetPattern=lambda _: Obj(GetSelection=lambda: model.selection),
    )
    item = model.item = Obj(
        ClassName="UIItem", ProcessId=100, ControlTypeName="ListItemControl",
        GetParentControl=lambda: view, Name=model.original, HasKeyboardFocus=True,
        GetPattern=lambda _: Obj(IsSelected=True),
    )
    model.selection = [item]
    control = model.control = Obj(
        ClassName="UIRenameTextElement", ControlTypeName="EditControl", ProcessId=100,
        NativeWindowHandle=8, HasKeyboardFocus=True, IsPassword=False, IsEnabled=True,
        IsOffscreen=False, GetParentControl=lambda: view, GetPattern=lambda _: model.value,
    )
    model.current = control
    monkeypatch.setattr(rename, "time", Obj(monotonic=lambda: model.now))
    monkeypatch.setattr(rename.activity, "count", Mock())
    monkeypatch.setattr(rename.escape_guard, "check", Mock())
    monkeypatch.setattr(rename.gui, "GetForegroundWindow", lambda: model.fg)
    monkeypatch.setattr(rename.gui, "IsWindowEnabled", lambda _: model.enabled)
    monkeypatch.setattr(rename.gui, "GetClassName", lambda h: "CabinetWClass" if h == 7 else "Edit")
    monkeypatch.setattr(rename.gui, "GetAncestor", lambda h, _: 7 if h == 9 else 0)
    monkeypatch.setattr(rename.focus, "window_stamp", lambda _: model.stamp)
    monkeypatch.setattr(rename.focus, "input_warning", lambda _: "")
    monkeypatch.setattr(rename.excel_guard, "focused_child", lambda _: model.edit)
    monkeypatch.setattr(rename.uia, "GetFocusedControl", lambda: model.current)
    monkeypatch.setattr(rename.uia, "ControlFromHandle", lambda h: {8: control, 9: view}.get(h))
    monkeypatch.setattr(batch, "_sleep_interruptible", lambda delay: setattr(model, "now", model.now + delay))
    monkeypatch.setattr(batch, "_clipboard_seq", lambda: model.seq)
    monkeypatch.setattr(rename.uia, "GetClipboardSnapshot", lambda: model.clipboard)
    monkeypatch.setattr(rename.uia, "GetClipboardText", lambda: model.clipboard)

    def set_clip(value, *, expected_sequence):
        assert model.seq == expected_sequence
        model.seq += 1
        model.clipboard = value
        return True

    monkeypatch.setattr(rename.uia, "SetClipboardSnapshot", set_clip)
    monkeypatch.setattr(rename.uia, "SetClipboardText", set_clip)

    def shortcut(key):
        model.sent.append(key)
        if key == "ctrl+v":
            model.value.Value = model.clipboard
        elif key == "enter":
            model.edit = 0
            model.current = item
            item.Name = model.value.Value
        if getattr(model, "on_key", None):
            model.on_key(key)

    model.run = lambda: rename.rename_item(
        Obj(shortcut=shortcut), model.owner, STEP, expected=7, wait_after=.01,
    )
    return model


def test_transient_provider_rebound_by_native_handle(monkeypatch, ui):
    ui.current = Obj(NativeWindowHandle=99)
    ui.value.IsReadOnly = True

    def appear(delay):
        ui.now += delay
        ui.value.IsReadOnly = ui.now < .41

    monkeypatch.setattr(batch, "_sleep_interruptible", appear)
    assert ui.run() == "rename_item(verified=edit+selection)"
    assert ui.now > .4 and ui.sent == ["ctrl+a", "ctrl+v", "enter"]
    assert ui.clipboard == "before" and ui.item.Name == STEP["text"]


@pytest.mark.parametrize("prop,value", [
    ("ProcessId", 999), ("ClassName", "SearchBox"), ("HasKeyboardFocus", False),
    ("IsEnabled", False), ("IsPassword", True), ("IsOffscreen", True), ("NativeWindowHandle", 77),
])
def test_wrong_editor_never_pastes(ui, prop, value):
    setattr(ui.control, prop, value)
    with pytest.raises(rename.focus.StopFocus):
        ui.run()
    assert ui.sent == [] and ui.seq == 17


def test_wrong_owner_or_previous_name(ui):
    ui.fg = 88
    with pytest.raises(rename.focus.StopFocus):
        ui.run()
    ui.fg = 7
    ui.value.Value = "别的文件夹"
    with pytest.raises(rename.focus.StopFocus, match="原名称"):
        ui.run()
    assert ui.sent == [] and ui.seq == 17


def test_never_bulk_rename(ui):
    ui.selection.append(ui.item)
    with pytest.raises(rename.focus.StopFocus, match="多个项目"):
        ui.run()
    assert ui.sent == [] and ui.seq == 17


@pytest.mark.parametrize("change", [
    lambda ui: setattr(ui, "stamp", (7, 100, 11, 20)),
    lambda ui: setattr(ui.owner, "shared_input_at", 2),
    lambda ui: setattr(ui.value, "Value", "用户名称"),
    lambda ui: setattr(ui, "edit", 100),
    lambda ui: setattr(ui, "fg", 12),
])
def test_recheck_just_before_dispatch(ui, change):
    ui.on_key = lambda _: change(ui)
    with pytest.raises(rename.focus.StopFocus):
        ui.run()
    assert ui.sent == ["ctrl+a"] and ui.clipboard == "before"


def test_clipboard_changed_during_preparation_is_preserved(ui):
    def replace(_):
        ui.seq += 1
        ui.clipboard = "other"
    ui.on_key = replace
    with pytest.raises(rename.focus.StopFocus):
        ui.run()
    assert ui.sent == ["ctrl+a"] and ui.clipboard == "other"


@pytest.mark.parametrize("change", [
    lambda ui: setattr(ui.value, "Value", "截断"),
    lambda ui: setattr(ui, "fg", 12),
    lambda ui: setattr(ui, "edit", 99),
])
def test_enter_never_sent_after_failed_edit_readback(ui, change):
    ui.on_key = lambda key: change(ui) if key == "ctrl+v" else None
    with pytest.raises(rename.focus.StopFocus, match="DISPATCHED_ONCE"):
        ui.run()
    assert ui.sent == ["ctrl+a", "ctrl+v"] and ui.clipboard == "before"


@pytest.mark.parametrize("change", [
    lambda ui: setattr(ui, "fg", 99),
    lambda ui: setattr(ui, "enabled", False),
    lambda ui: setattr(ui, "edit", 8),
    lambda ui: setattr(ui.item, "Name", "旧名称"),
    lambda ui: setattr(ui.item, "ProcessId", 77),
    lambda ui: setattr(ui.item, "GetParentControl", lambda: Obj(NativeWindowHandle=77)),
    lambda ui: setattr(ui, "selection", []),
    lambda ui: setattr(ui, "selection", [ui.item, ui.item]),
])
def test_conflict_or_missing_confirmation_never_replays_enter(ui, change):
    ui.on_key = lambda key: change(ui) if key == "enter" else None
    with pytest.raises(rename.focus.StopFocus, match="DISPATCHED_ONCE"):
        ui.run()
    assert ui.sent == ["ctrl+a", "ctrl+v", "enter"] and ui.clipboard == "before"


def test_focused_selected_item_when_list_provider_has_no_selection_pattern(ui):
    ui.view.GetPattern = lambda _: None
    assert "verified" in ui.run()
