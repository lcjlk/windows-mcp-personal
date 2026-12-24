from collections import OrderedDict

from windows_mcp.tools import window_state as state


def test_cache_retains_recent_deliveries_and_rejects_stale_indices(monkeypatch):
    monkeypatch.setattr(state, "_CACHE", OrderedDict())
    monkeypatch.setattr(state, "_LAST_HWND", None)
    monkeypatch.setattr(state, "_REV_SEQ", 0)
    monkeypatch.setattr(state, "resolve_window_hwnd", lambda w: (int(w), w, None))
    monkeypatch.setattr(state, "_state_stamp", lambda hwnd, title: (hwnd, 101, 200, 8192))
    monkeypatch.setattr(state, "get_window_capture_region", lambda w: None)
    monkeypatch.setattr(state, "input_warning", lambda hwnd: "")
    monkeypatch.setattr(
        state, "_extract_settled_tree",
        lambda hwnd, **kw: ({1: {"key": "k", "desc": str(hwnd)}}, {"k": "v"}, "", False),
    )
    capture = state.capture_window_state_text
    for i in range(1, 33):
        capture(str(i))
    old = state.get_last_rev(1)
    assert "Diff=" in capture("1")[0]
    assert state.get_cached_element(1, rev=old) is None
    assert state.get_cached_element(1)["desc"] == "1"
    capture("2", update_cache=False)
    assert state.get_cached_element(1)["desc"] == "1"
    capture("33")
    assert len(state._CACHE) == 32
    assert state.get_last_rev(2) == 0
    assert state.get_cached_element(1, "2") is None
    assert state.get_cached_element(1, "1")["desc"] == "1"
    assert "Full" in capture("2")[0]
    assert state.get_cached_element(1, "2", rev=2) is None
