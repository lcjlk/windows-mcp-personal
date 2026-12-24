"""Synthetic frames and mocked responses only. No desktop, credential or network access."""

import base64
from collections import Counter
from contextlib import nullcontext
from io import BytesIO
import json
from unittest.mock import MagicMock, Mock

from PIL import Image, ImageDraw
import pytest

from windows_mcp import vision
from windows_mcp.desktop import control, focus_recovery, window_capture
from windows_mcp.infrastructure import activity


CFG = vision.Settings("modelscope", *vision.PRESETS["modelscope"])
SCOPE = ((7, 11, 12, 13, -20, 0, 300, 180), "Test window", 0, "test")


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(vision, "_cached", None)
    monkeypatch.setattr(vision, "_idle_session", None)
    monkeypatch.setattr(vision, "configured", lambda: CFG)
    monkeypatch.setattr(vision.Settings, "token", lambda self: "synthetic")
    monkeypatch.setattr(vision.requests, "Session", Mock(side_effect=AssertionError("no network")))
    monkeypatch.delenv("WINDOWS_MCP_VISION_DETAIL", raising=False)
    monkeypatch.setenv("WINDOWS_MCP_VISION_CACHE_SECONDS", "8")
    counts = Counter()
    monkeypatch.setattr(activity, "count", lambda key, amount=1: counts.update({key: amount}))
    yield counts
    if vision._cached:
        vision._cached[3].cancel()


def _frame(width=320, height=180):
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    for x in range(12):
        draw.rectangle((10 + x * 18, 20, 20 + x * 18, 30 + 6 * x), fill="teal")
    for x, y, color in [
        (0, 0, "red"),
        (width - 20, 0, "green"),
        (0, height - 20, "blue"),
        (width - 20, height - 20, "yellow"),
    ]:
        draw.rectangle((x, y, x + 19, y + 19), fill=color)
    return image


def _response(text="OK", usage=None, status=200):
    response = MagicMock()
    response.__enter__.return_value = response
    response.status_code = status
    response.raw.read.return_value = json.dumps(
        {"choices": [{"message": {"content": text}}], "usage": usage}
    ).encode()
    return response


@pytest.mark.parametrize(
    "question,expected",
    [
        ("是什么颜色？", (1024, 576)),
        ("What shape?", (1024, 576)),
        ("仅概括界面", (1440, 810)),
        ("图表标题、数字与颜色", (1600, 900)),
        ("button color and position", (1600, 900)),
    ],
)
def test_adaptive_frame_retains_all_edges_and_original_frame(question, expected):
    frame = _frame(1920, 1080)
    size, sent, data = vision._encode(frame, vision._profile(question))
    raw = base64.b64decode(data)
    assert frame.size == (1920, 1080) and sent == len(raw)
    with Image.open(BytesIO(raw)) as decoded:
        assert size == decoded.size == expected
        w, h = size
        for x, y, expected_rgb in [
            (2, 2, (255, 0, 0)),
            (w - 3, 2, (0, 128, 0)),
            (2, h - 3, (0, 0, 255)),
            (w - 3, h - 3, (255, 255, 0)),
        ]:
            assert max(abs(a - b) for a, b in zip(decoded.getpixel((x, y)), expected_rgb)) < 15


def test_high_detail_override_without_upscaling(monkeypatch):
    monkeypatch.setenv("WINDOWS_MCP_VISION_DETAIL", "high")
    profile = vision._profile("color")
    assert profile == ((1600, 1200), 88)
    assert vision._encode(_frame(), profile)[0] == (320, 180)


def test_cache_does_not_cross_exact_frame_query_identity_provider_or_credential(
    monkeypatch, isolated
):
    frame = _frame()
    post = Mock(return_value="answer")
    monkeypatch.setattr(vision, "_post", post)
    encode = Mock(wraps=vision._encode)
    monkeypatch.setattr(vision, "_encode", encode)

    def call(image=frame, cfg=CFG, token="synthetic", question="column count", scope=SCOPE):
        return vision.analyze(cfg, token, image, question, scope=scope)

    first = call()
    first["observation"] = "tampered"
    hit = call(frame.copy())
    assert hit["cached"] and hit["observation"] == "answer"
    assert post.call_count == encode.call_count == 1
    image = frame.copy()
    image.putpixel((151, 111), (254, 255, 255))
    assert not call(image).get("cached")
    assert not call(frame).get("cached")
    for kw in [
        dict(scope=((7, 11, 12, 99, -20, 0, 300, 180), *SCOPE[1:])),
        dict(scope=(SCOPE[0], "new", 0, "test")),
        dict(scope=(*SCOPE[:-1], "other-client")),
        dict(token="rotated"),
        dict(question="number of rows"),
        dict(cfg=vision.Settings("custom", "https://example.invalid/v1", "test")),
    ]:
        assert not call(**kw).get("cached")
        assert not call().get("cached")
    assert post.call_count == encode.call_count == isolated["vision_requests"] == 15
    assert isolated["vision_cache_hits"] == 1
    assert "synthetic" not in repr(vision._cached) and "column count" not in repr(vision._cached)
    assert "Test window" not in repr(vision._cached)


def test_expiry_and_probe_bypass(monkeypatch):
    post = Mock(return_value="blue")
    monkeypatch.setattr(vision, "_post", post)
    args = CFG, "synthetic", _frame(), "color?"
    vision.analyze(*args, scope=SCOPE)
    key, _, result, timer = vision._cached
    monkeypatch.setattr(vision, "_cached", (key, 0, result, timer))
    assert not vision.analyze(*args, scope=SCOPE).get("cached")
    vision._expire(key)  # An old timer must not remove a newer entry.
    assert vision._cached is not None
    vision._expire(vision._cached[0])
    assert vision._cached is None
    vision.analyze(*args)
    vision.analyze(*args)
    monkeypatch.setenv("WINDOWS_MCP_VISION_CACHE_SECONDS", "0")
    vision.analyze(*args, scope=SCOPE)
    vision.analyze(*args, scope=SCOPE)
    assert post.call_count == 6
    assert vision._cached is None


def test_session_reuse_and_credential_separation(monkeypatch, isolated):
    example, other = MagicMock(), MagicMock()
    example.post.side_effect = [
        _response(
            "first synthetic", {"prompt_tokens": 80, "completion_tokens": 3, "total_tokens": 83}
        ),
        _response("second", {"prompt_tokens": 12}),
    ]
    other.post.return_value = _response("another", {"prompt_tokens": True, "total_tokens": -1})
    factory = Mock(side_effect=[example, other])
    monkeypatch.setattr(vision.requests, "Session", factory)
    assert vision._post(CFG, "synthetic", CFG.model, [], 5) == "first [hidden]"
    assert vision._post(CFG, "secondkey", CFG.model, [], 5) == "second"
    cfg = vision.Settings("custom", "https://example.invalid/v1", "model")
    assert vision._post(cfg, "", cfg.model, [], 5) == "another"
    assert factory.call_count == 2 and example.trust_env is False
    assert example.cookies.clear.call_count == 2
    example.close.assert_called_once()
    assert example.post.call_args_list[1].kwargs["headers"] == {"Authorization": "Bearer secondkey"}
    assert other.post.call_args.kwargs["headers"] == {}
    for call in example.post.call_args_list:
        assert not call.kwargs["allow_redirects"]
        assert call.kwargs["json"]["enable_thinking"] is False
    assert isolated == {
        "vision_usage_reports": 2,
        "vision_prompt_tokens": 92,
        "vision_completion_tokens": 3,
        "vision_total_tokens": 83,
    }


@pytest.mark.parametrize(
    "source", ["timeout", "raw_timeout", "429", "503", "tls", "401", "redirect", "oversize"]
)
def test_errors_fallback_and_metrics(monkeypatch, isolated, source):
    first, second = MagicMock(), MagicMock()
    if source == "timeout":
        first.post.side_effect = vision.requests.Timeout("private")
    elif source == "raw_timeout":
        first.post.return_value = _response()
        first.post.return_value.raw.read.side_effect = vision.ReadTimeoutError(
            None, "url", "private"
        )
    elif source == "tls":
        first.post.side_effect = vision.requests.exceptions.SSLError("private")
    elif source == "oversize":
        first.post.return_value = _response()
        first.post.return_value.raw.read.return_value = b"x" * (256 * 1024 + 1)
    else:
        first.post.return_value = _response(status=302 if source == "redirect" else int(source))
    second.post.return_value = _response("fallback")
    factory = Mock(side_effect=[first, second])
    monkeypatch.setattr(vision.requests, "Session", factory)
    args = CFG, "synthetic", _frame(), "read title"
    if source in ("timeout", "raw_timeout", "429", "503"):
        result = vision.analyze(*args, scope=SCOPE)
        assert result["fallback"] and result["model"] == CFG.fallback
        assert second.post.call_args.args[0] == first.post.call_args.args[0]
        assert isolated["vision_requests"] == 2
        assert isolated["vision_429"] == int(source == "429")
        assert isolated["vision_timeouts"] == int(source in ("timeout", "raw_timeout"))
        assert (
            isolated["vision_upload_bytes"]
            == 2 * vision._encode(args[2], vision._profile(args[3]))[1]
        )
    else:
        with pytest.raises(vision.VisionError) as raised:
            vision.analyze(*args, scope=SCOPE)
        assert "private" not in str(raised.value)
        assert factory.call_count == 1 and vision._cached is None
    first.close.assert_called_once()


def test_observe_checks_actual_title_identity_and_cancel_even_on_hit(monkeypatch, isolated):
    target = window_capture.Target(SCOPE[0], SCOPE[1])
    capture = Mock(side_effect=lambda _: _frame())
    post = Mock(return_value="left blue")
    monkeypatch.setattr(control, "physical_escape_serial", lambda: 1)
    monkeypatch.setattr(control, "escape_since", lambda serial: False)
    monkeypatch.setattr(focus_recovery, "observing", nullcontext)
    monkeypatch.setattr(window_capture, "bind", lambda _: target)
    monkeypatch.setattr(window_capture, "capture", capture)
    monkeypatch.setattr(window_capture, "inspect_window", lambda _: target)
    monkeypatch.setattr(vision, "_post", post)
    args = "hwnd:7", SCOPE[1], "color?"
    assert "[Vision=ON]" in vision.observe(*args)
    second = vision.observe(*args)
    assert json.loads(second.split("\n")[1])["cached"]
    assert capture.call_count == 2 and post.call_count == 1
    assert isolated["vision_calls"] == 2
    assert "VISION_ERROR" in vision.observe("hwnd:7", "mismatch", "color?")
    monkeypatch.setattr(window_capture, "inspect_window", lambda _: None)
    assert "VISION_ERROR" in vision.observe(*args)
    monkeypatch.setattr(control, "escape_since", lambda serial: True)
    assert "ESC_ABORT" in vision.observe(*args)
    assert post.call_count == 1


def test_no_fallback_after_cancellation(monkeypatch):
    stopped = False

    def cancel(*args):
        nonlocal stopped
        stopped = True
        raise vision.VisionError("HTTP_429")

    post = Mock(side_effect=cancel)
    monkeypatch.setattr(vision, "_post", post)
    with pytest.raises(vision.VisionError, match="CANCELLED"):
        vision.analyze(CFG, "synthetic", _frame(), "test", scope=SCOPE, cancelled=lambda: stopped)
    post.assert_called_once()
    assert vision._cached is None
