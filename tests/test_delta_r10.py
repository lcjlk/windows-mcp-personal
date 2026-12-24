"""R10-11. No physical windows, provider, credentials or network."""

from collections import OrderedDict
from contextlib import nullcontext
import hashlib
import json
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

from fastmcp.server import dependencies
from PIL import Image
import pytest

from windows_mcp import vision
from windows_mcp.desktop import control, focus_recovery, window_capture
from windows_mcp.infrastructure import activity
from windows_mcp.tools import window_state as state


@pytest.fixture
def win(monkeypatch):
    target = window_capture.Target((42, 1, 2, 3, 0, 0, 80, 50), "Office")
    frame = Image.new("RGB", (80, 50), "white")
    w = SimpleNamespace(ctx=SimpleNamespace(session_id="a"), target=target,
                        frame=frame, capture=Mock(return_value=frame), enabled=True,
                        name="OK", x=1, partial=False, warning="")
    monkeypatch.setattr(dependencies, "get_context", lambda: w.ctx)
    monkeypatch.setattr(state, "_CACHE", OrderedDict())
    monkeypatch.setattr(state, "_IMAGE_BASELINES", OrderedDict())
    monkeypatch.setattr(state, "_LAST_HWND", None)
    monkeypatch.setattr(state, "_REV_SEQ", 0)
    monkeypatch.setattr(state, "input_warning", lambda _: w.warning)
    monkeypatch.setattr(state, "_state_stamp", lambda *_: w.target.key[:4])
    monkeypatch.setattr(state, "resolve_window_hwnd", lambda _: (42, w.target.title, w.target.rect))
    monkeypatch.setattr(state, "get_window_capture_region", lambda _: list(w.target.rect))
    monkeypatch.setattr(window_capture, "bind", lambda _: w.target)
    monkeypatch.setattr(window_capture, "capture", w.capture)
    monkeypatch.setattr(vision, "status", lambda: {"enabled": w.enabled})
    monkeypatch.setenv("WINDOWS_MCP_COMPACT", "1")

    def tree(*args, **kwargs):
        el = dict(index=0, key="id", name=w.name, desc=f"[#0] {w.name}", x=w.x, y=2)
        return {0: el}, {"id": w.name}, "", w.partial

    monkeypatch.setattr(state, "_extract_settled_tree", tree)
    registry = {}
    server = SimpleNamespace(tool=lambda **kw: lambda fn: registry.update(
        {kw["name"]: fn.__wrapped__}))
    state.register(server, get_desktop=None, get_analytics=lambda: None)
    w.read = lambda **kw: registry["WindowState"](window="hwnd:42", ctx=w.ctx, **kw)
    return w


def test_no_cross_session_diff_or_actions(win):
    assert "Full" in win.read(diff=True)
    assert state.get_cached_element(0, rev=1)
    assert state.capture_window_state_text("hwnd:42")[0] == "hwnd=42 rev=2 Diff=无变化"
    win.ctx.session_id = "b"
    assert not state.get_cached_element(0, rev=2)
    assert not state.get_last_rev(42)
    assert "[#1]" in win.read(diff=True)
    assert not state.get_cached_element(0)
    assert state.get_cached_element(1, rev=3)
    win.ctx.session_id = "a"
    assert not state.get_cached_element(1)
    assert "[#2]" in win.read(diff=True)


def test_missing_mcp_context_fails_closed(win, monkeypatch):
    win.ctx = SimpleNamespace(session_id="")
    for _ in range(2):
        assert "Full" in win.read(diff=True, include_screenshot=True)[0]
    assert not state._IMAGE_BASELINES and not state.get_cached_element(1)
    monkeypatch.setattr(dependencies, "get_context", Mock(side_effect=RuntimeError))
    flag = activity.cancel_flag.set(Event())
    try:
        assert vision._session_key() is None
        for _ in range(2):
            assert "Full" in state.capture_window_state_text("Office")[0]
    finally:
        activity.cancel_flag.reset(flag)


def test_modern_stdio_uses_lifespan_not_client_or_request_id(win):
    win.ctx._is_modern_protocol = lambda: True
    win.ctx.transport = "stdio"
    win.ctx.lifespan_context = {"windows_mcp_stdio_session": "one"}
    assert "Full" in win.read(diff=True, include_screenshot=True)[0]
    win.ctx.session_id = "new-request"
    assert state.get_cached_element(0, rev=1)
    assert "Img=无变化" in win.read(diff=True, include_screenshot=True)
    win.ctx.lifespan_context = {"windows_mcp_stdio_session": "two"}
    assert not state.get_cached_element(0, rev=2)
    assert "Full" in win.read(diff=True, include_screenshot=True)[0]
    for transport in ("streamable-http", "sse", None):
        win.ctx.transport = transport
        assert vision._session_key() is None
    win.ctx.transport = "stdio"
    win.ctx.lifespan_context = None
    assert vision._session_key() is None


def test_compact_deltas_keep_warnings_moves_toggles_and_full_refresh(win, monkeypatch):
    full = win.read(diff=True, include_screenshot=True)[0]
    assert "Full" in full and "[Vision=ON]" in full
    assert win.read(diff=True, include_screenshot=True) == "hwnd=42 rev=2 Diff=无变化\nImg=无变化"
    assert "Full" in win.read(diff=False, include_screenshot=True)[0]
    assert isinstance(win.read(include_screenshot=True), list)
    assert win.capture.call_count == 4
    win.name = "New"
    delta = win.read(diff=True)
    assert "Office" not in delta and "~ [#0] New" in delta and "rev=5" in delta
    win.x = 3
    assert "#0(3,2)" in win.read(diff=True)
    win.partial, win.warning, win.enabled = True, "blocked", False
    text = win.read(diff=True)
    assert "partial=True" in text and "blocked" in text and "Vision" not in text
    win.enabled = True
    assert "[Vision=ON]" in win.read(diff=True)
    assert "Full" in win.read(diff=True, query="New")
    monkeypatch.setenv("WINDOWS_MCP_COMPACT", "0")
    verbose = win.read(diff=True, query="New", include_screenshot=True)
    assert "Office" in verbose and "diff=false" in verbose and "[Vision=ON]" in verbose


def test_revision_conflict_cannot_suppress_next_frame(win, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(state, "_publish_snapshot", Mock(side_effect=RuntimeError("superseded")))
        with pytest.raises(RuntimeError, match="superseded"):
            win.read(diff=True, include_screenshot=True)
    assert not state._IMAGE_BASELINES
    assert isinstance(win.read(diff=True, include_screenshot=True), list)


def test_stream_hash_all_rgb_pixels_without_full_copy(monkeypatch):
    img = Image.new("RGB", (997, 181), "white")
    original = img.tobytes()
    with monkeypatch.context() as m:
        m.setattr(img, "tobytes", Mock(side_effect=AssertionError("full allocation")))
        baseline = vision._pixel_hash(img)
        assert baseline == vision._pixel_hash(img)
    assert img.tobytes() == original
    for xy in [(0, 0), (498, 90), (996, 180)]:
        img.putpixel(xy, (254, 255, 255))
        assert baseline != vision._pixel_hash(img)
        img.putpixel(xy, (255, 255, 255))
    rgba = img.convert("RGBA")
    assert vision._pixel_hash(rgba) == hashlib.sha256(rgba.tobytes()).digest()


def test_vision_cached_response_rechecks_session_window_pixels_and_escape(win, monkeypatch):
    cfg = vision.Settings("modelscope", *vision.PRESETS["modelscope"])
    post = Mock(return_value="left blue")
    monkeypatch.setattr(vision, "_cached", None)
    monkeypatch.setattr(vision, "configured", lambda: cfg)
    monkeypatch.setattr(vision.Settings, "token", lambda self: "synthetic")
    monkeypatch.setattr(vision, "_post", post)
    monkeypatch.setattr(vision.requests, "Session", Mock(side_effect=AssertionError("network")))
    monkeypatch.setattr(control, "physical_escape_serial", lambda: 7)
    monkeypatch.setattr(control, "escape_since", lambda _: False)
    monkeypatch.setattr(focus_recovery, "observing", nullcontext)
    monkeypatch.setattr(window_capture, "inspect_window", lambda _: win.target)
    monkeypatch.setattr(activity, "count", Mock())
    monkeypatch.setenv("WINDOWS_MCP_VISION_CACHE_SECONDS", "8")
    args = "hwnd:42", "Office", "color?"
    try:
        first = vision.observe(*args)
        repeat = vision.observe(*args)
        assert len(repeat.encode()) < len(first.encode()) and "不可信" in repeat
        data = json.loads(repeat.splitlines()[1])
        assert data["cached"] and data["observation"] == "left blue"
        assert data["window_rect"] == list(win.target.rect)
        assert win.capture.call_count == 2 and post.call_count == 1
        win.ctx.session_id = "b"
        assert "cached" not in vision.observe(*args)
        win.frame.putpixel((79, 49), (254, 255, 255))
        assert "cached" not in vision.observe(*args)
        win.target = window_capture.Target((42, 1, 4, 3, 0, 0, 80, 50), "Office")
        assert "cached" not in vision.observe(*args)
        win.ctx.session_id = None
        for _ in range(2):
            assert "cached" not in vision.observe(*args)
        monkeypatch.setattr(control, "escape_since", lambda _: True)
        assert "ESC_ABORT" in vision.observe(*args)
        assert post.call_count == 6
    finally:
        if vision._cached:
            vision._cached[3].cancel()
