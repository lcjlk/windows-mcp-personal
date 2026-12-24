"""Exercise real hook handlers and the Batch wait loop on isolated state, no OS input."""

import ctypes
import os
import threading
import time
from unittest.mock import patch

from windows_mcp.desktop import control, focus_recovery
from windows_mcp.desktop.control_context import current_request_closed, current_token
from windows_mcp.tools import batch


def main():
    os.environ.update(WINDOWS_MCP_CLIENT="off", WINDOWS_MCP_COOPERATIVE="1")
    owner = control.ControlCoordinator()
    owner._state = "ready"
    token = owner.begin_call("Batch")
    ct = current_token.set(token)
    rc = current_request_closed.set(threading.Event())
    mouse = control._MouseHookData()

    def press():
        owner._physical_mouse(0, 0x201, ctypes.addressof(mouse))

    def release():
        owner._physical_mouse(0, 0x202, ctypes.addressof(mouse))

    try:
        with (
            # Match the actual cooperative hook path. A separate desktop test
            # can dispatch a synthetic Escape and change the global async bit.
            patch.object(control, "physical_escape_serial", side_effect=lambda: owner.esc_serial),
            patch.object(control, "get_controller", return_value=owner),
            patch.object(control._user32, "CallNextHookEx", return_value=0),
            patch.object(batch, "get_controller", return_value=owner),
        ):
            assert not batch.escape_guard.reset()
            for hold in (False, True):
                session = focus_recovery.Session(owner, batch.escape_guard, False)
                cfg = {"focus": session}

                def event():
                    press()
                    if not hold:
                        release()

                thread = threading.Timer(0.2, event)
                thread.start()
                try:
                    batch._run_step(None, owner, dict(op="wait", duration=1), ctx_cfg=cfg)
                except focus_recovery.StopFocus as exc:
                    assert hold and "FOCUS_TIMEOUT" in str(exc)
                finally:
                    thread.join()
                elapsed = time.monotonic() - owner.shared_input_at
                print(
                    "held" if hold else "click",
                    round(elapsed, 3),
                    owner.status()["state"],
                    focus_recovery.diagnostics(owner)["events"][-2:],
                    flush=True,
                )
                assert session.expired == hold and bool(session.resumes) != hold
                assert (15 <= elapsed < 15.25) if hold else (3 <= elapsed < 3.25)
                assert owner.status()["state"] == "ai" and not owner.lease_expirations
                if hold:
                    release()
    finally:
        current_token.reset(ct)
        current_request_closed.reset(rc)
        owner.end_call(token)
        print("release", owner.release()["state"])


if __name__ == "__main__":
    main()
