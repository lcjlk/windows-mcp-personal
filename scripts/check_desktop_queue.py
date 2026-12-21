"""Manual Windows desktop integration test. Use a free desktop, leave the test window focused."""

import asyncio
import json
import os
import sys
import threading
import time
import uuid

import win32api
import win32con as wc
import win32gui as gui

TITLE = "Windows MCP FIFO " + uuid.uuid4().hex[:10]
HOSTS = ["codex", "deepseek-harness", "vscode", "antigravity"]
events = []


def create_test_window():
    def handle(hwnd, msg, param, data):
        if msg == wc.WM_DESTROY:
            gui.PostQuitMessage(0)
            return 0
        if msg == wc.WM_COMMAND and param in range(1, 5):
            events.append(param)
            print(f"Native button {param} | {time.monotonic():.3f}", flush=True)
            return 0
        return gui.DefWindowProc(hwnd, msg, param, data)

    cls = gui.WNDCLASS()
    cls.hInstance = win32api.GetModuleHandle(None)
    cls.lpszClassName = TITLE
    cls.lpfnWndProc = handle
    cls.hbrBackground = wc.COLOR_WINDOW + 1
    gui.RegisterClass(cls)
    wnd = gui.CreateWindow(
        TITLE, TITLE, wc.WS_OVERLAPPEDWINDOW, 130, 180, 620, 160, 0, 0, cls.hInstance, None
    )
    for i in range(4):
        gui.CreateWindow(
            "BUTTON",
            HOSTS[i],
            wc.WS_CHILD | wc.WS_VISIBLE,
            8 + 149 * i,
            24,
            145,
            46,
            wnd,
            i + 1,
            cls.hInstance,
            None,
        )
    gui.ShowWindow(wnd, wc.SW_SHOW)
    return wnd


def pump(loop, ready):
    try:
        window = create_test_window()
    except Exception as error:
        loop.call_soon_threadsafe(ready.set_exception, error)
        return
    loop.call_soon_threadsafe(ready.set_result, window)
    gui.PumpMessages()


class Server:
    def __init__(self, name):
        self.name = name
        self.calls = {}
        self.serial = 0

    async def start(self):
        env = dict(
            os.environ,
            WINDOWS_MCP_CLIENT=self.name,
            WINDOWS_MCP_POINTER="virtual",
            WINDOWS_MCP_PROGRESS="1",
            WINDOWS_MCP_COMPACT="1",
            ANONYMIZED_TELEMETRY="false",
            WINDOWS_MCP_CONTROL="false",
        )
        self.child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "windows_mcp",
            "serve",
            "--transport",
            "stdio",
            "--tools",
            "ControlStatus,Batch",
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        self.reader = asyncio.create_task(self.read())
        await self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": self.name, "version": "test"},
            },
        )
        self.notify("notifications/initialized", {})

    async def read(self):
        while line := await self.child.stdout.readline():
            message = json.loads(line)
            if (future := self.calls.get(message.get("id"))) and not future.done():
                future.set_result(message)

    def notify(self, method, params, **extra):
        payload = {"jsonrpc": "2.0", "method": method, "params": params, **extra}
        self.child.stdin.write((json.dumps(payload) + "\n").encode())

    def request(self, method, params):
        self.serial += 1
        future = self.calls[self.serial] = asyncio.get_running_loop().create_future()
        self.notify(method, params, id=self.serial)
        return future

    def batch(self, delay):
        press = {"op": "invoke_text", "text": self.name, "exact": True, "fallback_click": False}
        return self.request(
            "tools/call",
            {
                "name": "Batch",
                "arguments": {
                    "window": TITLE,
                    "return_to_client": False,
                    "steps": [press, {"op": "wait", "duration": delay}, press],
                },
            },
        )

    async def status(self):
        r = await self.request("tools/call", {"name": "ControlStatus", "arguments": {}})
        return r["result"]["structuredContent"]["desktop_queue"]

    async def wait_for(self, n):
        async with asyncio.timeout(5):
            while True:
                info = await self.status()
                if info["active"] == "codex" and info["waiting"] == n:
                    print(info, flush=True)
                    return
                await asyncio.sleep(0.04)

    async def close(self):
        if hasattr(self, "child"):
            self.child.stdin.close()
            await asyncio.wait_for(self.child.wait(), 20)
            await self.reader


async def main():
    clients = [Server(name) for name in HOSTS]
    window = None
    try:
        async with asyncio.timeout(180):
            await asyncio.gather(*(s.start() for s in clients))
            assert (await clients[0].status())["active"] is None
            loop = asyncio.get_running_loop()
            ready = loop.create_future()
            thread = threading.Thread(target=pump, args=(loop, ready), daemon=True)
            thread.start()
            window = await ready
            await asyncio.sleep(0.35)
            if gui.GetForegroundWindow() != window:
                print("Waiting for test window focus", flush=True)
                async with asyncio.timeout(30):
                    while gui.GetForegroundWindow() != window:
                        await asyncio.sleep(0.1)
            for cancel in (False, True):
                events.clear()
                calls = []
                for index, client in enumerate(clients):
                    calls.append(client.batch(2.2 if not index else 0.35))
                    await clients[0].wait_for(index)
                if cancel:
                    clients[1].notify("notifications/cancelled", {"requestId": clients[1].serial})
                    await clients[0].wait_for(2)
                    calls.pop(1)
                results = await asyncio.gather(*calls)
                for r in results:
                    print(str(r.get("result", r))[:145], flush=True)
                    assert not r.get("error") and not r["result"].get("isError")
                await asyncio.sleep(0.25)
                assert events == ([1, 1, 3, 3, 4, 4] if cancel else [1, 1, 2, 2, 3, 3, 4, 4]), (
                    events
                )
                print("PASS", "cancel" if cancel else "FIFO", events, flush=True)
            assert (await clients[0].status())["active"] is None
    finally:
        if window and gui.IsWindow(window):
            gui.PostMessage(window, wc.WM_CLOSE, 0, 0)
            thread.join(timeout=2)
        await asyncio.gather(*(s.close() for s in clients))


if __name__ == "__main__":
    asyncio.run(main())
