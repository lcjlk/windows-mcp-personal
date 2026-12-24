"""No desktop input or windows. Drive pointer frames with an explicit clock."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from windows_mcp.desktop import control_overlay, virtual_pointer as vp
from windows_mcp.infrastructure import activity, progress_window as progress


@pytest.fixture
def marker(monkeypatch):
    monkeypatch.setattr(progress, "_push_bitmap", Mock())
    gui = Mock()
    monkeypatch.setattr(progress, "gui", gui)
    return progress._Pointer()


@pytest.mark.parametrize("dpi,size", [(72, 32), (96, 32), (120, 40), (144, 48), (288, 48)])
def test_monitor_dpi_scales_blue_icon(monkeypatch, dpi, size):
    point = (-800, 209)
    monitor = Mock(return_value=901)
    monkeypatch.setattr(progress.win32api, "MonitorFromPoint", monitor)

    def lookup(handle, kind, x, y):
        assert handle.value == 901 and kind == 0
        x._obj.value = y._obj.value = dpi
        return 0

    monkeypatch.setattr(progress.ct.windll, "shcore", SimpleNamespace(GetDpiForMonitor=lookup))
    assert progress._pointer_size(point, 1.25) == size
    monitor.assert_called_once_with(point, 2)
    arrow = progress._pointer_icon(size)
    assert arrow.size == (size, size)
    assert any(b > 225 and r < 40 and a >= 200 for r, g, b, a in arrow.getdata())


def test_missing_monitor_falls_back_to_system_dpi(monkeypatch):
    monkeypatch.setattr(progress.win32api, "MonitorFromPoint", Mock(side_effect=OSError))
    assert progress._pointer_size((0, 0), 1.25) == 40


def test_retarget_in_flight_no_cursor_moves_or_jump(marker):
    marker.update((-1200, 100), False, 32, 1)
    assert marker.position(1) == (-1200, 100)
    marker.update((1200, 100), False, 48, 2)
    assert marker.arrival == pytest.approx(2.15)
    assert marker.position(2.075) == (0, 100)
    marker.update((20, 160), False, 48, 2.075)
    assert marker.position(2.075) == (0, 100)
    assert .08 < marker.arrival - 2.075 < .1
    marker.paint(12, marker.arrival)
    inset, side, _ = progress._pointer_frame(48, ())
    progress.gui.SetWindowPos.assert_called_once_with(12, -1, 20-inset, 160-inset, side, side, 0x50)
    progress.gui.SetCursorPos.assert_not_called()


@pytest.mark.parametrize("count", [1, 2])
def test_confirm_during_move_rings_only_at_target_and_idles(marker, count):
    marker.update((50, 60), False, 32, 0)
    marker.update((250, 60), False, 32, 1)
    marker.update((250, 60), count, 32, 1.01)
    assert marker.arrival == pytest.approx(1.1)
    marker.paint(12, 1.05)
    assert marker.last[-1] == () and marker.last[0] == 150
    assert 0 < marker.timeout(1.06, .2) <= .017
    marker.paint(12, 1.11)
    assert len(marker.last[-1]) == 1 and marker.last[0] == 250
    marker.paint(12, 1.27)
    assert len(marker.last[-1]) == count
    marker.paint(12, 1.401)
    assert len(marker.last[-1]) == count-1
    marker.paint(12, 1.56)
    assert marker.last[-1] == ()
    uploads = progress._push_bitmap.call_count
    marker.paint(12, 2.505)
    assert progress._push_bitmap.call_count == uploads
    assert marker.timeout(2.505, .2) == pytest.approx(.005)
    progress.gui.ShowWindow.assert_not_called()
    marker.paint(12, 2.51)
    progress.gui.ShowWindow.assert_called_once_with(12, 0)
    assert marker.last is None


def test_explicit_stop_hides_and_discards_late_acknowledgement(marker):
    marker.update((5, 5), False, 32, 1)
    marker.paint(12, 1)
    marker.stop(12)
    marker.update((5, 5), True, 32, 1.01)
    marker.paint(12, 1.01)
    progress.gui.ShowWindow.assert_called_once_with(12, 0)
    assert marker.last is None
    marker.update((8, 8), False, 32, 1.05)
    marker.paint(12, 1.05)
    assert marker.last[:2] == (8, 8)


def test_release_ignores_stale_generations_and_does_not_start_a_helper(monkeypatch):
    q = Mock()
    monkeypatch.setattr(activity, "_events", q)
    monkeypatch.setattr(activity, "_thread", None)
    activity.hide_pointer()
    q.put.assert_not_called()
    monkeypatch.setattr(activity, "_thread", Mock(is_alive=lambda: True))
    indicator = control_overlay._Indicator()
    indicator.thread = Mock(is_alive=lambda: True)
    monkeypatch.setattr(indicator.condition, "wait_for", lambda *a, **kw: True)
    indicator.active = True
    indicator.generation = 6
    assert not indicator.change(active=False, generation=5)
    q.put.assert_not_called()
    assert indicator.change(active=False, generation=7)
    q.put.assert_called_once_with(("pointer_hide",))


def test_virtual_action_event_counts_and_failed_dispatch(monkeypatch):
    sent = []
    monkeypatch.setenv("WINDOWS_MCP_PROGRESS", "1")
    monkeypatch.setattr(activity, "_emit", sent.append)
    monkeypatch.setattr(activity, "count", Mock())
    dispatch = Mock(return_value="Invoke")
    monkeypatch.setattr(vp, "_click", dispatch)
    for n in range(30):
        vp.click((n, 7), "left", 1)
    for n in range(10):
        vp.click((n, 9), "left", 2)
    assert sent == [("pointer", n, 7, True) for n in range(30)] + [
        ("pointer", n, 9, 2) for n in range(10)
    ]
    assert dispatch.call_count == 40
    dispatch.side_effect = vp.Unavailable("unsupported")
    with pytest.raises(vp.Unavailable):
        vp.click((99, 99), "left", 2)
    assert len(sent) == 40
