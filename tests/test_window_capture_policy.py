"""Window-only capture contract. No real desktop reads in unit tests."""

from unittest.mock import Mock

import pytest
from windows_mcp.desktop import screenshot, window_capture as wc
from windows_mcp.desktop.service import Desktop


@pytest.mark.parametrize(
    "window,region,display",
    [
        (None, None, None),
        (" ", None, None),
        ("Demo", [10, 20, 40, 60], None),
        ("Demo", None, [0]),
        ("Demo", [], None),
        ("Demo", None, []),
    ],
)
def test_scope_before_lookup(window, region, display, monkeypatch):
    lookup = Mock(side_effect=AssertionError("no lookup allowed"))
    monkeypatch.setattr("windows_mcp.tools.window_state.resolve_window_hwnd", lookup)
    with pytest.raises(ValueError, match="WINDOW_"):
        wc.bind(window, region, display)
    lookup.assert_not_called()


@pytest.mark.parametrize("backend", ["pillow", "auto", "dxcam", "mss"])
def test_no_backend_bypass(monkeypatch, backend):
    monkeypatch.setenv("WINDOWS_MCP_CAPTURE_POINTER", "1")
    monkeypatch.setattr(screenshot, "_get_backend", Mock(side_effect=AssertionError))
    with pytest.raises(ValueError, match="WINDOW_REQUIRED"):
        screenshot.capture(None, backend)
    with pytest.raises(ValueError, match="WINDOW_ONLY"):
        screenshot.capture((0, 0, 200, 100), backend)
    with pytest.raises(ValueError, match="WINDOW_REQUIRED"):
        Desktop.__new__(Desktop).get_screenshot()


def test_window_changed_cannot_capture(monkeypatch):
    target = wc.Target((777, 2, 3, 4, 0, 0, 320, 180), "Demo")
    monkeypatch.setattr(wc, "inspect_window", lambda h: wc.Target(target.key, "Changed"))
    with pytest.raises(RuntimeError, match="TARGET_CHANGED"):
        wc.capture(target)


def test_valid_group():
    from windows_mcp.tools.batch import _parse_steps

    assert _parse_steps([["ctrl+home", "right"]]) == [
        dict(op="shortcut", shortcut="ctrl+home"),
        dict(op="shortcut", shortcut="right"),
    ]
