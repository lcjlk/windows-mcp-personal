"""Exercise profile selection without launching an elevated process or using the network."""
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or not shutil.which("pwsh"),
    reason="Windows PowerShell 7 required",
)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "MCP 测试"
    source = Path(__file__).resolve().parents[1] / "custom"
    tools = root / "custom"
    tools.mkdir(parents=True)
    for name in ("export-clients.ps1", "setup.ps1", "settings.json", "resolve-gsudo.ps1"):
        shutil.copyfile(source / name, tools / name)
    server = root / ".venv/Scripts/windows-mcp.exe"
    server.parent.mkdir(parents=True)
    server.touch()
    return root


def invoke(root, *args):
    return subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", "custom/setup.ps1",
         "-SkipInstall", *args],
        cwd=root, capture_output=True, timeout=30,
    )


def read_entry(root):
    out = root / "out"
    key = "windows-mcp-personal"
    entry = json.loads((out / "mcp.json").read_text("utf8"))["mcpServers"][key]
    vscode = json.loads((out / "vscode.mcp.json").read_text("utf8"))["servers"][key]
    codex = tomllib.loads((out / "codex.toml").read_text("utf8"))["mcp_servers"][key]
    for name, value in entry.items():
        assert vscode[name] == codex[name] == value
    for client in ("gemini", "chatgpt", "deepseek-harness"):
        custom = json.loads((out / f"{client}.mcp.json").read_text("utf8"))["mcpServers"][key]
        assert custom == {**entry, "env": {**entry["env"], "WINDOWS_MCP_CLIENT": client}}
    assert '"WINDOWS_MCP_CLIENT":"deepseek-harness"' in (out / "dsh.cordis.patch.yml").read_text("utf8")
    return entry


@pytest.mark.parametrize("flags", [[], ["-StandardDesktop"], ["-Observe"]])
def test_current_permissions(project, flags):
    (project / "custom/resolve-gsudo.ps1").write_text("throw 'unexpected elevation'")
    result = invoke(project, "-ExportClients", "out", *flags)
    assert result.returncode == 0, result.stderr
    entry = read_entry(project)
    assert entry["command"] == str(project / ".venv/Scripts/windows-mcp.exe")
    assert entry["env"]["ANONYMIZED_TELEMETRY"] == "false"
    assert entry["env"]["WINDOWS_MCP_POINTER"] == "virtual"
    assert entry["env"]["WINDOWS_MCP_COMPACT"] == "1"
    assert entry["env"]["WINDOWS_MCP_PROGRESS"] == "1"
    assert entry["env"]["WINDOWS_MCP_CONTROL"] == "true"
    assert entry["env"]["WINDOWS_MCP_COOPERATIVE"] == "1"
    tools = set(entry["args"][-1].split(","))
    if "-Observe" in flags:
        assert tools == {"WindowState", "DisplayInventory"}
    else:
        assert len(tools) == 12 and {"Batch", "Click"} <= tools
        assert tools.isdisjoint({"Registry", "PowerShell", "FileSystem"})
    assert invoke(project, "-ExportClients", "out").returncode != 0


def test_cooperative_export_preserves_overrides_and_excludes_credentials(project):
    settings = {"env": {"WINDOWS_MCP_WAIT_MODE": "batch", "WINDOWS_MCP_RETURN_AFTER": "12",
                        "WINDOWS_MCP_COOPERATIVE": "0", "VISION_API_KEY": "private-example"}}
    (project / "custom/settings.local.json").write_text(json.dumps(settings), encoding="utf8")
    result = invoke(project, "-ExportClients", "out")
    assert result.returncode == 0, result.stderr
    env = read_entry(project)["env"]
    assert env["WINDOWS_MCP_WAIT_MODE"] == "batch"
    assert env["WINDOWS_MCP_RETURN_AFTER"] == "12"
    assert env["WINDOWS_MCP_COOPERATIVE"] == "0"
    for path in (project / "out").iterdir():
        assert "private-example" not in path.read_text("utf8")


def test_admin_requires_explicit_choice(project):
    helper = project / "custom/resolve-gsudo.ps1"
    helper.write_text("param([string]$GsudoPath)\n'C:\\Tools\\gsudo.exe'\n", encoding="utf8")
    assert invoke(project, "-ExportClients", "out", "-AdminDesktop").returncode == 0
    entry = read_entry(project)
    assert entry["command"] == r"C:\Tools\gsudo.exe"
    assert entry["args"][:4] == ["--direct", "--loglevel", "Error",
                                 str(project / ".venv/Scripts/windows-mcp.exe")]


@pytest.mark.parametrize("flags", [
    ["-AdminDesktop", "-StandardDesktop"], ["-AdminDesktop", "-Observe"],
    ["-Observe", "-StandardDesktop"], ["-GsudoPath", "fake.exe"],
    ["-AdminDesktop", "-Check"], ["-AdminDesktop", "-GsudoPath", "fake.exe"],
])
def test_reject_invalid_options(project, flags):
    (project / "fake.exe").write_bytes(b"unsigned")
    assert invoke(project, "-ExportClients", "out", *flags).returncode != 0
    assert not (project / "out").exists()


def test_empty_allowlist_fails_closed(project):
    (project / "custom/settings.local.json").write_text(
        '{"excludeTools":["WindowState","DisplayInventory"]}'
    )
    assert invoke(project, "-ExportClients", "out", "-Observe").returncode != 0
    assert not (project / "out").exists()
