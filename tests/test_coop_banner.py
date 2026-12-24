from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import ImageDraw

from windows_mcp.desktop import control_overlay, coop_banner as banner
from windows_mcp.infrastructure import activity


@pytest.mark.parametrize("size", [
    (320, 600), (640, 480), (768, 1024), (1024, 768), (1280, 720), (1366, 768),
    (1920, 1080), (2560, 1528), (3440, 1440), (3840, 2160), (5120, 2880),
])
@pytest.mark.parametrize("dpi", [96, 120, 144, 168, 192, 240, 288, 384])
def test_text_inside_panel_and_panel_inside_work_area(size, dpi, monkeypatch):
    w, h = size
    left, top = -w + 16, -120
    box = banner.layout((left, top, left+w, top+h), dpi)
    assert left < box.x and box.x+box.width < left+w
    assert top < box.y and box.y+box.height < top+h
    assert abs((box.x-left)*2 + box.width - w) <= 1
    labels = {}
    original = ImageDraw.ImageDraw.text

    def checked(draw, position, value, fill, font, anchor):
        if value:
            x, y, r, b = rect = draw.textbbox(position, value, font=font, anchor=anchor)
            assert 0 <= x < r <= box.width and 0 <= y < b <= box.height
            for previous in labels.values():
                a, c, d, e = previous
                assert x >= d or r <= a or y >= e or b <= c
            labels[value] = rect
        original(draw, position, value, fill=fill, font=font, anchor=anchor)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", checked)
    label = "等待空闲 · 剩余 15 秒"
    banner.render(box, (2, label, 100, 100, "running"), "antigravity", 63)
    assert {"Esc", "退出操控", "已暂停", label} <= labels.keys()


def test_single_progress_stream_and_release(monkeypatch):
    monkeypatch.setenv("WINDOWS_MCP_COOPERATIVE", "1")
    monkeypatch.setenv("WINDOWS_MCP_PROGRESS", "1")
    indicator = control_overlay._Indicator()
    indicator.active = True
    monkeypatch.setattr(control_overlay, "_instance", indicator)
    monkeypatch.setattr(activity, "_worker", Mock(side_effect=AssertionError))
    token = activity.begin("Batch-Tool")
    try:
        activity.step("paste", 1, 5)
        assert indicator.progress.current()[1:] == ("粘贴内容", 1, 5, "running")
        activity.waiting(7.8)
        assert "8 秒" in indicator.progress.current()[1]
    finally:
        activity.finish(token, "Batch 完成 5/5")
    assert indicator.progress.current()[-1] == "done"
    indicator.progress.until = 0
    assert indicator.progress.current()[-1] == "idle"


def test_switch_monitor_redraws_same_window(monkeypatch):
    monkeypatch.setenv("WINDOWS_MCP_COOPERATIVE", "1")
    pane = control_overlay._Indicator()
    first = banner.layout((0, 0, 1920, 1040), 96)
    second = banner.layout((-1440, -80, 0, 2420), 192)
    layout = Mock(side_effect=[first, second])
    monkeypatch.setattr(banner, "active_layout", layout)
    monkeypatch.setattr(banner, "queue_caption", lambda: ("MCP", 1))
    layer = Mock()
    monkeypatch.setattr(control_overlay, "_Layer", layer)
    for target in [first, second]:
        pane.panel_poll = 0
        pane._update_panel((), pane.progress.current())
        assert pane.panel_layout == target
    layer.assert_called_once()
    assert layer.return_value.draw.call_args.args[1:] == (second.x, second.y)
    pane._update_panel((), None)
    layer.return_value.hide.assert_called_once()


def test_no_progress_wait_for_busy_queue(monkeypatch):
    op = banner.operation_queue
    monkeypatch.setattr(op, "enabled", True)
    status = Mock(side_effect=op.QueueError("busy"))
    monkeypatch.setattr(op, "shared", lambda: SimpleNamespace(status=status))
    assert banner.queue_caption() == ("MCP", 0)
    status.assert_called_once_with(timeout_ms=0)
