"""r6 input receipts and context checks. These tests never send desktop input."""

from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest

from windows_mcp.desktop import focus_recovery as focus, paste_verify as pv, virtual_pointer as vp
from windows_mcp.tools import batch
from windows_mcp.uia import core


@pytest.mark.parametrize(
    "current,valid",
    [
        ("before", False),
        ("before中", True),
        ("中", True),
        ("be中ore", True),
        ("xx中", False),
        ("before中x", False),
    ],
)
def test_edit_verifies_insert_or_replace(current, valid):
    pat = Obj(Value="before", IsReadOnly=False)
    read, _ = pv.read_edit(Obj(GetPattern=lambda _: pat), "中", False)
    pat.Value = current
    assert read(None) == valid


def test_grid_verifies_interior_and_formula_transition(monkeypatch):
    monkeypatch.setattr(pv.escape_guard, "check", lambda: None)
    values = {(1, 1): "a", (1, 2): "b", (2, 1): "c", (2, 2): "3"}
    flagged = set()

    def cell(r, c):
        def prop(k):
            return (
                "包含 公式。"
                if k == pv.uia.PropertyId.ItemStatusProperty and (r, c) in flagged
                else ""
            )

        return Obj(
            AutomationId=str((r, c)),
            GetPattern=lambda _: Obj(Value=values[r, c]),
            GetPropertyValue=prop,
        )

    g = Obj(GetItem=cell)
    pattern = Obj(Row=1, Column=1, ContainingGrid=Obj(GetPattern=lambda _: g))
    read, _ = pv.read_grid(
        Obj(AutomationId="(1, 1)", GetPattern=lambda _: pattern), "a\tb\r\nc\t=1+2"
    )
    assert not read(lambda: None)
    flagged.add((2, 2))
    assert read(lambda: None)
    values[1, 2] = ""
    assert not read(lambda: None)
    assert not pv.matches(cell(2, 2), "=1+2", (True, "3"))


@pytest.mark.parametrize(
    "name,args", [("SetClipboardText", ("new",)), ("SetClipboardSnapshot", ([],))]
)
def test_atomic_clipboard_change(monkeypatch, name, args):
    monkeypatch.setattr(core, "_OpenClipboard", lambda _: True)
    user = core.ctypes.windll.user32
    monkeypatch.setattr(user, "GetClipboardSequenceNumber", lambda: 32)
    monkeypatch.setattr(user, "EmptyClipboard", Mock(side_effect=AssertionError))
    monkeypatch.setattr(user, "CloseClipboard", Mock())
    assert not getattr(core, name)(*args, expected_sequence=31)
    user.CloseClipboard.assert_called_once()


@pytest.mark.parametrize("fail", ["mismatch", "write", "interrupted", "ok"])
def test_no_enter_or_replay_after_failure(monkeypatch, fail):
    owner = Mock(shared_input_at=0)
    receipt = pv.Receipt(5, (5, 6), owner, 0, (lambda checkpoint: fail == "ok", "edit"))
    monkeypatch.setattr(pv.Receipt, "prepare", Mock(return_value=receipt))
    monkeypatch.setattr(pv.gui, "GetForegroundWindow", lambda: 5)
    monkeypatch.setattr(focus, "window_stamp", lambda _: (5, 6))
    monkeypatch.setattr(batch, "_clipboard_seq", lambda: 42)
    monkeypatch.setattr(batch, "_sleep_interruptible", lambda n: None)
    monkeypatch.setattr(batch.escape_guard, "check", lambda: None)
    monkeypatch.setattr(batch.uia, "GetClipboardSnapshot", lambda: [])
    monkeypatch.setattr(batch.uia, "SetClipboardText", Mock(return_value=fail != "write"))
    monkeypatch.setattr(batch.uia, "GetClipboardText", lambda: "example")
    monkeypatch.setattr(batch.uia, "SetClipboardSnapshot", Mock(return_value=True))
    actions = []

    def send(key):
        actions.append(key)
        if fail == "interrupted":
            owner.shared_input_at = 1

    def run():
        return batch._paste_text(
            Obj(shortcut=send), owner, dict(text="example", verify_timeout=0, press_enter=True), 0
        )

    if fail == "ok":
        assert "verified=edit" in run()
        assert actions == ["ctrl+v", "enter"]
    else:
        with pytest.raises(focus.StopFocus, match="PASTE_UNCONFIRMED"):
            run()
        assert actions == ([] if fail == "write" else ["ctrl+v"])


@pytest.mark.parametrize("kind", ["ExpandCollapse", "LegacyIAccessible"])
def test_fallback_invokes_exactly_once(monkeypatch, kind):
    action = Mock(return_value=True)
    ctrl = Obj(ControlTypeName="SplitButtonControl", IsOffscreen=False, GetRuntimeId=lambda: [1])
    pat = Obj(ExpandCollapseState=0, Expand=action, DefaultAction="Open", DoDefaultAction=action)
    monkeypatch.setattr(vp, "_control", lambda pt: ctrl)
    monkeypatch.setattr(vp, "_pattern", lambda c, k: pat if k == kind else None)
    monkeypatch.setattr(vp, "_recheck", lambda point: None)
    vp._click((1, 1), "left", 1)
    action.assert_called_once_with(waitTime=0)


@pytest.mark.parametrize("failure", ["thread", "visible", "enabled", "stamp", "ok"])
def test_proxy_parent_rejects_unrelated_documents(monkeypatch, failure):
    stamp = (1, 2, 3, 4)
    monkeypatch.setattr(focus.gui, "GetWindow", lambda h, k: 2)
    monkeypatch.setattr(focus.gui, "GetClassName", lambda h: "NUIDialog" if h == 3 else "XLMAIN")
    monkeypatch.setattr(focus.gui, "IsWindowVisible", lambda h: h == 1 or failure == "visible")
    monkeypatch.setattr(focus.gui, "IsWindowEnabled", lambda h: failure == "enabled")
    monkeypatch.setattr(
        focus.win32process,
        "GetWindowThreadProcessId",
        lambda h: (h if failure == "thread" else 4, 2),
    )
    monkeypatch.setattr(focus, "window_stamp", lambda h: () if failure == "stamp" else stamp)
    assert focus.modal_predecessor(3, stamp) == (stamp if failure == "ok" else None)


@pytest.mark.parametrize("shortcut", ["c", "2", "enter", "delete"])
def test_no_menu_continuation_after_resume(monkeypatch, shortcut):
    session = focus.Session.__new__(focus.Session)
    session.target = ((7, 2, 3, 4), "Excel")
    session.resumes = 0
    session.last_input = 0
    session.owner = Obj(shared_input_at=0)
    session.checkpoint = Mock()
    session.before = lambda hwnd, op: setattr(session, "resumes", 1)
    monkeypatch.setattr(batch.ctypes.windll.user32, "GetForegroundWindow", lambda: 7)
    with pytest.raises(focus.StopFocus, match="CONTEXT_LOST"):
        batch._before_step(dict(focus=session), dict(op="shortcut", shortcut=shortcut), 2)


@pytest.mark.parametrize(
    "step",
    [
        dict(op="shortcut", shortcut="ctrl++"),
        dict(op="paste", text="a", verify_timeout=float("nan")),
        dict(op="wait", duration=-1),
        dict(op="await_focus"),
        dict(op="paste", text="a", loc=[1, 2], expected_sheet="S"),
    ],
)
def test_preflight(step):
    with pytest.raises(ValueError):
        batch._parse_steps([["ctrl+home"], step])


def test_return_blocks_unbound_keyboard_until_host_loses_focus(monkeypatch):
    client = Obj(hwnd=100)
    monkeypatch.setattr(focus, "_returned_host", client)
    monkeypatch.setattr(focus.gui, "GetForegroundWindow", lambda: 100)
    monkeypatch.setattr(focus.ai_client.Client, "read", lambda h: client)
    assert focus.returned_to_host()
    monkeypatch.setattr(focus.gui, "GetForegroundWindow", lambda: 200)
    assert not focus.returned_to_host()
    assert focus._returned_host is None
