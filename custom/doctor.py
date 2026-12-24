"""Check a candidate stdio server without sending keyboard, mouse or screenshot requests."""
import asyncio
import json
import os
import sys
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport


async def check(entry: dict, *, probe_status=False):
    """Only the DSH installer requests a runtime report from the new child."""
    server = Path(sys.executable).with_name("windows-mcp.exe")
    if Path(entry["command"]) != server:
        raise ValueError("Expected the current environment's windows-mcp.exe")
    args = entry["args"]
    expected = set(args[args.index("--tools") + 1].split(",")) | {"ControlStatus"}
    env = os.environ | entry["env"] | {
        "ANONYMIZED_TELEMETRY": "false",
        "WINDOWS_MCP_WATCHDOG": "off",
    }
    options = {"cwd": entry["cwd"]} if probe_status else {}
    transport = StdioTransport(command=str(server), args=args, env=env, **options)
    report = None
    async with asyncio.timeout(90):
        async with Client(transport) as client:
            tools = await client.list_tools()
            actual = {tool.name for tool in tools}
            if expected != actual or len(actual) != len(tools):
                raise RuntimeError(f"Invalid tool list. Missing {expected - actual}, unexpected {actual - expected}")
            if probe_status:
                status = next(tool for tool in tools if tool.name == "ControlStatus")
                schema = getattr(status, "input_schema", None) or getattr(status, "inputSchema", None)
                if not isinstance(schema, dict) or "task_timeout_seconds" not in (schema.get("properties") or {}):
                    raise RuntimeError("ControlStatus lacks task_timeout_seconds. Check the DSH build.")
                # Only talk to the candidate process. Do not start a timed task.
                result = await client.call_tool("ControlStatus", {"details": True, "release": True})
                report = result.data
    print(f"OK: stdio, {len(actual)} tools: {', '.join(sorted(actual))}")
    return report


if __name__ == "__main__":
    asyncio.run(check(json.load(sys.stdin)))
