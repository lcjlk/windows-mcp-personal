import pytest

from windows_mcp.infrastructure import activity
from windows_mcp.infrastructure.analytics import with_analytics
from windows_mcp.tools.batch import _brief_details
from windows_mcp.tools.window_state import _rows


def test_compact_keeps_control_data_and_diff(monkeypatch):
    items = [
        dict(index=i, type="Button", patterns=["inv", "tog"],
             desc=f"[#{i}] Button '单元{i}' ({i},8) checked [inv,tog]")
        for i in range(12)
    ]
    monkeypatch.delenv("WINDOWS_MCP_COMPACT", raising=False)
    full = _rows(items, "+ ")
    assert full == ["+ " + e["desc"] for e in items]
    monkeypatch.setenv("WINDOWS_MCP_COMPACT", "1")
    rows = _rows(items, "+ ")
    assert rows[0] == "+ Button [inv,tog] ×12"
    assert len("".join(rows)) < len("".join(full))
    for i in range(12):
        assert rows[i + 1] == f"  #{i} '单元{i}' ({i},8) checked"
    assert _rows(items[:2], "~ ")[0] == "~ " + items[0]["desc"]


def test_brief_keeps_read_skips_and_warnings():
    steps = [{"op": op} for op in ("wait", "read", "click_idx", "move", "paste")]
    lines = ["1. wait(1)", "2. read(x)", "3. skipped", "4. warning", "5. paste(len=3)"]
    assert _brief_details(steps, lines) == lines[1:4]


@pytest.mark.parametrize(("response", "status"), [
    ("Batch 完成 2/2", "done"), ("[ESC_ABORT]", "stopped"), ("Batch 暂停", "paused"),
    ("Batch 部分失败", "partial"), ("Batch 中止", "stopped"), ("Error", "error"),
])
async def test_worker_progress_and_privacy(monkeypatch, response, status):
    events = []
    monkeypatch.setenv("WINDOWS_MCP_PROGRESS", "1")
    monkeypatch.setattr(activity, "_emit", events.append)

    @with_analytics(None, "Batch-Tool", run_sync_in_thread=False)
    def run(secret):
        activity.step("type", 0, 2)
        activity.nested("read")
        activity.step(secret, 1, 2)
        return response + "\n" + secret

    await run("private form value")
    assert events[1][1:4] == ("输入文字", 0, 2)
    assert events[2][1:4] == ("读取内容", 0, 2)
    assert events[-1][-1] == status
    assert "private form value" not in repr(events)
    assert activity._current.get() is None


async def test_error_and_disable(monkeypatch):
    events = []
    monkeypatch.setattr(activity, "_emit", events.append)
    monkeypatch.setenv("WINDOWS_MCP_PROGRESS", "0")
    assert activity.begin("Click-Tool") is None
    assert not events
    monkeypatch.setenv("WINDOWS_MCP_PROGRESS", "1")

    @with_analytics(None, "Click-Tool")
    def run():
        raise ValueError("private text")

    with pytest.raises(ValueError):
        await run()
    assert events[-1][-1] == "error"
    assert "private text" not in repr(events)
