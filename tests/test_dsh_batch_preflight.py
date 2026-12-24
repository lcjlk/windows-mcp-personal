"""DSH request regressions. A bad later step must not dispatch even the first step."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from windows_mcp.tools import batch


@pytest.fixture
def endpoint():
    tools = {}
    server = SimpleNamespace(tool=lambda **kw: lambda fn: tools.update({kw["name"]: fn.__wrapped__}))
    desktop = Mock(side_effect=AssertionError("unexpected desktop access"))
    batch.register(server, get_desktop=desktop, get_analytics=lambda: None)
    yield tools["Batch"]
    desktop.assert_not_called()


@pytest.mark.parametrize("bad, hint", [
    ({"key": "Return"}, '"shortcut":"enter"'),
    ({"op": "key", "key": "Return"}, '"shortcut":"enter"'),
    ({"op": "shortcut", "key": "Return"}, '"shortcut":"enter"'),
    ({"op": "shortcut", "shortcut": "PRIVATE_VALUE"}, '"shortcut":"enter"'),
    ({"op": "PRIVATE_VALUE"}, "不支持"),
    ({"paste": "PRIVATE_VALUE"}, '"op":"paste"'),
    ({"click_idx": 3, "rev": 4}, '"index"'),
    ({"op": "click_idx", "click_idx": 3, "rev": 4}, '"index"'),
    ({"op": "click_idx", "index": True}, "index"),
    ({"op": "click_idx", "index": 2, "rev": "PRIVATE_VALUE"}, "rev"),
    ({"op": "type", "text": "PRIVATE_VALUE"}, '"op":"paste"'),
    ({"op": "click_text", "click_text": "PRIVATE_VALUE"}, '"text"'),
    ({"op": "ensure_window", "value": "PRIVATE_VALUE"}, '"name"'),
    ({"op": "switch"}, "name"),
    ({"op": "await_window", "name": "A|B"}, "完整窗口标题"),
    ({"op": "click", "loc": [1, True]}, "loc"),
    ({"op": "click", "loc": [1, 2], "clicks": 4}, "clicks"),
    ({"op": "click_idx", "index": 5, "button": "PRIVATE_VALUE"}, "button"),
    ({"op": "set_value", "value": "PRIVATE_VALUE"}, "index"),
    ({"op": "set_value", "index": 0}, "value"),
    ({"op": "expect"}, "absent"),
    ({"op": "while_not_text", "text": "A", "steps": [["right"]], "max_iters": 21}, "max_iters"),
])
def test_invalid_tail_stops_entire_request(endpoint, bad, hint):
    steps = [{"op": "paste", "text": "PRIVATE_VALUE"}, bad]
    with pytest.raises(ValueError) as rejected:
        endpoint(steps=json.dumps(steps), stop_on_error="false")
    message = str(rejected.value)
    assert "steps[1]" in message and hint in message and "PRIVATE_VALUE" not in message


def test_invalid_branch_stops_outer_batch_before_dispatch(endpoint):
    branch = {"op": "if_text", "text": "OK", "then": [["home"]], "else": [{"op": "key"}]}
    with pytest.raises(ValueError, match=r"steps\[1\].else: steps\[0\].*shortcut"):
        endpoint(steps=[["ctrl+home"], branch])


def test_invalid_timeout_is_rejected_without_echoing_value(endpoint):
    with pytest.raises(ValueError, match="等待时间必须是数字") as rejected:
        endpoint(steps=[["ctrl+home"], {"op": "wait_text", "text": "OK", "timeout": "PRIVATE_VALUE"}])
    assert "PRIVATE_VALUE" not in str(rejected.value)


def test_top_level_sheet_describes_paste_scope(endpoint):
    with pytest.raises(ValueError, match=r"顶层 expected_sheet.*paste.*expected_cell.*未执行"):
        endpoint(steps=[{"op": "paste", "text": "sample"}], expected_sheet="Sheet1")


@pytest.mark.parametrize("change", [
    {"expected_cell": "B1"}, {"expected_sheet": "Sheet2"}, {"expected_cell": None},
    {"expected_sheet": None},
])
def test_select_paste_requires_same_target(endpoint, change):
    target = {"expected_sheet": "Sheet1", "expected_cell": "A1"}
    with pytest.raises(ValueError, match=r"steps\[1\].*select_cell"):
        endpoint(steps=[{"op": "select_cell", **target}, {"op": "paste", "text": "x", **target, **change}])


def test_existing_shorthands_aliases_and_checked_grid_pair():
    target = {"expected_sheet": "Sheet1", "expected_cell": "A1"}
    steps = [
        {"action": "SWITCH", "window": "hwnd:123"},
        {"op": "ensure_window", "window": "App", "launch": "false"},
        {"op": "click_idx", "index": "0", "rev": "2"},
        {"op": "set_value", "index": 0, "value": None},
        ["ctrl+home", "enter"],
        {"op": "select_cell", **target},
        {"op": "paste", **target, "expected_before": "", "text": "a\tb"},
    ]
    parsed = batch._parse_steps(json.dumps(steps))
    assert parsed[0]["op"] == "switch"
    assert parsed[4:6] == [{"op": "shortcut", "shortcut": k} for k in steps[4]]
    assert parsed[-2:] == steps[-2:]


def test_substituted_recipe_checked_before_any_input(endpoint):
    template = [{"op": "click_idx", "index": "{{idx}}"}, {"op": "key"}]
    with pytest.raises(ValueError, match=r"steps\[1\].*shortcut"):
        endpoint(steps=template, recipe_vars={"idx": 3})
    with pytest.raises(ValueError, match=r"steps\[0\].*index"):
        endpoint(steps=template[:1], recipe_vars={"idx": "invalid"})
