"""Isolation, cancellation and crash recovery against real Win32 objects."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys
import threading
import time
import uuid

import pytest

from windows_mcp.desktop import operation_queue as q
from windows_mcp.infrastructure import activity
from windows_mcp.infrastructure.analytics import with_analytics


@pytest.fixture
def queue(monkeypatch):
    instance = q.Queue("Local\\MCP.Test." + uuid.uuid4().hex)
    monkeypatch.setattr(q, "shared", lambda: instance)
    monkeypatch.setattr(q, "enabled", True)
    monkeypatch.setenv("WINDOWS_MCP_CLIENT", "codex")
    monkeypatch.setenv("WINDOWS_MCP_PROGRESS", "0")
    monkeypatch.setattr(q.win32api, "GetAsyncKeyState", lambda key: 0)
    return instance


def wait_for(predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_fifo_and_pending_return_invalidated(queue):
    order = []

    def worker(i):
        with queue.turn():
            order.append(i)
            time.sleep(0.04)
            order.append(i)

    with ThreadPoolExecutor(max_workers=4) as pool:
        with queue.turn():
            ticket = q.ticket()
            assert not q.superseded()
            jobs = []
            for i in range(4):
                jobs.append(pool.submit(worker, i))
                wait_for(lambda: queue.status()["waiting"] == i + 1)
            assert q.superseded()
        for job in jobs:
            job.result()
    assert order == [0, 0, 1, 1, 2, 2, 3, 3]
    with pytest.raises(q.QueueError, match="Superseded"), queue.turn(expected=ticket):
        pytest.fail()
    assert queue.status()["active"] is None


def test_delayed_return_only_once(queue):
    with queue.turn():
        old = q.ticket()
    with queue.turn(expected=old):
        assert queue.status()["active"] == "codex"
    with pytest.raises(q.QueueError), queue.turn(expected=old):
        pytest.fail()


def test_single_click_arms_fallback_without_changing_receipt(queue, monkeypatch):
    from windows_mcp.desktop import focus_recovery as focus

    monkeypatch.setenv("WINDOWS_MCP_POINTER", "virtual")
    monkeypatch.setattr(q, "_target", lambda *args: "target")
    monkeypatch.setattr(focus.ai_client, "locate", lambda hint: "client")
    calls = []
    monkeypatch.setattr(focus, "arm_fallback", lambda *args: calls.append(args))
    assert q.run("Click-Tool", lambda: "clicked") == "clicked"
    assert calls == [("client", "target", 8)]
    q.run("Click-Tool", lambda: "[ESC_ABORT]")
    assert len(calls) == 1


def test_expired_ticket_does_not_run(queue):
    with queue.turn():
        with pytest.raises(q.QueueError, match="QUEUE_TIMEOUT"), queue.turn(timeout=0.05):
            pytest.fail()
        assert queue.status()["waiting"] == 0


@pytest.mark.parametrize("reason", ["target", "escape", "cancel"])
def test_waiter_removed(queue, reason):
    cancel = threading.Event()
    seen = iter([123, 456])

    def worker():
        token = activity.cancel_flag.set(cancel)
        try:
            with queue.turn(target=lambda: next(seen)):
                pytest.fail()
        finally:
            activity.cancel_flag.reset(token)

    with ThreadPoolExecutor() as pool:
        with queue.turn():
            future = pool.submit(worker)
            wait_for(lambda: queue.status()["waiting"] == 1)
            if reason == "escape":
                queue.abort_waiters()
            elif reason == "cancel":
                cancel.set()
        code = {"target": "TARGET_CHANGED", "escape": "ESC_ABORT", "cancel": "CANCELLED"}[reason]
        with pytest.raises(q.QueueError, match=code):
            future.result()
    assert queue.status()["waiting"] == 0
    with queue.turn():
        assert queue.status()["this_server"] == 1


def test_exception_releases_turn(queue):
    with pytest.raises(ValueError), queue.turn():
        raise ValueError()
    assert queue.status()["active"] is None


def test_process_exit_releases_orphan(queue):
    code = """
import os,sys
from windows_mcp.desktop.operation_queue import Queue
with Queue(sys.argv[1]).turn():
    print('owned',flush=True)
    sys.stdin.readline()
    os._exit(19)
"""
    with subprocess.Popen(
        [sys.executable, "-c", code, queue.name],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        assert child.stdout.readline().strip() == "owned"
        assert queue.status()["active"] == "codex"
        assert queue.status()["this_server"] == 0
        with ThreadPoolExecutor() as pool:

            def follow():
                with queue.turn(timeout=8):
                    return queue.status()["this_server"]

            future = pool.submit(follow)
            try:
                wait_for(lambda: queue.status()["waiting"] == 1)
            finally:
                child.stdin.write("exit\n")
                child.stdin.flush()
            assert child.wait(timeout=5) == 19
            assert future.result() == 1
    assert queue.status()["active"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("generic", [False, True])
async def test_cancelled_worker_keeps_turn_until_it_exits(queue, generic):
    started, finish = threading.Event(), threading.Event()

    @with_analytics(None, "Batch-Tool", run_sync_in_thread=generic)
    def block():
        started.set()
        finish.wait(4)
        return "done"

    job = asyncio.create_task(block())
    try:
        assert await asyncio.to_thread(started.wait, 2)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert queue.status()["active"] == "codex"
        with pytest.raises(q.QueueError, match="QUEUE_TIMEOUT"), queue.turn(timeout=0.05):
            pytest.fail()
    finally:
        finish.set()
        await asyncio.to_thread(wait_for, lambda: queue.status()["active"] is None)
