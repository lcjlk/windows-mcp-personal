"""DSH's concise Chinese catalog must not alter capabilities or leak to other profiles."""
import asyncio
import copy

from fastmcp import Client, FastMCP

from windows_mcp import __main__ as cli, language
from windows_mcp.tools import register_all


def test_dsh_catalog_is_opt_in_and_schema_compatible(monkeypatch):
    monkeypatch.setenv("WINDOWS_MCP_COMPACT", "1")
    monkeypatch.setenv("WINDOWS_MCP_POINTER", "virtual")
    app = FastMCP("test-dsh", instructions=cli.instructions)
    register_all(app, get_desktop=lambda: None, get_analytics=lambda: None)
    names = set(language._VIRTUAL_ZH)
    cli._apply_tool_filter(app, sorted(names - {"ControlStatus"}), [])

    async def catalog(client_tag, lang="zh-CN"):
        monkeypatch.setenv("WINDOWS_MCP_CLIENT", client_tag)
        await language.apply(app, language.text_for(lang))
        async with Client(app) as client:
            tools = await client.list_tools()
            return (client.instructions, {t.name: t.description for t in tools},
                    {t.name: copy.deepcopy((t.input_schema, t.output_schema)) for t in tools})

    async def check():
        default = await catalog("codex")
        profile = await catalog("deepseek-harness")
        rules, tools, schemas = profile
        assert rules != default[0]
        assert set(tools) == names and len(names) == 13
        assert schemas == default[2]
        assert profile == await catalog("dsh", "zh-SG")
        assert default == await catalog("codex")
        assert language.text_for("en-US") is None  # the registered English catalog is left intact
        assert await catalog("dsh", "fr-FR") == await catalog("auto", "fr-FR")
        assert sum(len(v.encode()) for v in tools.values()) < .8 * sum(len(v.encode()) for v in default[1].values())
        assert all(w in rules for w in ("ESC_ABORT", "TASK_TIMEOUT", "release=true", "用户接管", "破坏性", "完整软件窗口"))
        assert all(w in tools["Batch"] for w in ('"op"', "select_cell", "expected_cell", "expected_sheet", "strict_formulas"))
        assert "task_timeout_seconds" in tools["ControlStatus"]
        assert "QUERY_LIMIT" in tools["WindowState"]
        assert "获外发授权" in tools["Screenshot"]
        monkeypatch.setenv("WINDOWS_MCP_COMPACT", "0")
        assert await catalog("deepseek-harness") == await catalog("codex")
        monkeypatch.setenv("WINDOWS_MCP_COMPACT", "1")
        monkeypatch.setenv("WINDOWS_MCP_POINTER", "system")
        assert await catalog("deepseek-harness") == await catalog("codex")

    asyncio.run(check())
