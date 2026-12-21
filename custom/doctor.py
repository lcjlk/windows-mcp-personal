"""Check the local stdio handshake and tool list without calling desktop tools."""
import asyncio
import json
import os
import sys
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport


async def check(entry: dict) -> None:
    server = Path(sys.executable).with_name("windows-mcp.exe")
    if Path(entry["command"]) != server:
        raise ValueError("Expected the current environment's windows-mcp.exe")
    args = entry["args"]
    expected = set(args[args.index("--tools") + 1].split(",")) | {"ControlStatus"}
    env = os.environ | entry["env"] | {
        "ANONYMIZED_TELEMETRY": "false",
        "WINDOWS_MCP_WATCHDOG": "off",
    }
    transport = StdioTransport(command=str(server), args=args, env=env)
    async with asyncio.timeout(90):
        async with Client(transport) as client:
            actual = {tool.name for tool in await client.list_tools()}
    if expected != actual:
        raise RuntimeError(f"Missing {expected - actual}, unexpected {actual - expected}")
    print(f"OK: stdio, {len(actual)} tools: {', '.join(sorted(actual))}")


if __name__ == "__main__":
    asyncio.run(check(json.load(sys.stdin)))
