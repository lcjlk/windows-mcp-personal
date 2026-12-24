"""Fake the identity and dimensions of a complete application window."""

from unittest.mock import patch
from windows_mcp.desktop import window_capture


def target(bounds=(0, 0, 800, 600)):
    return window_capture.Target((1, 2, 3, 4, *bounds), "Demo")


def bind(bounds=(0, 0, 800, 600)):
    def lookup(name, region, display):
        assert name == "Demo" and region is None and display is None
        return target(bounds)

    return patch.object(window_capture, "bind", side_effect=lookup)


def geometry(monitors, display, region, default):
    if region:
        return tuple(region)
    if display:
        r = monitors[display[0]]
        return (r.left, r.top, r.right, r.bottom)
    return default
