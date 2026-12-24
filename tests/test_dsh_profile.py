"""Exercise the profile planner without touching a live DSH installation."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom"))
from dsh_profile import ProfileError, apply_change, parse, plan, server_entry
import dsh_profile
import doctor


@pytest.fixture
def entry(tmp_path):
    cfg = {
        "serverName": "windows",
        "transport": "stdio",
        "command": str(tmp_path / ".venv" / "Scripts" / "windows-mcp.exe"),
        "cwd": str(tmp_path),
        "args": ["serve", "--transport", "stdio", "--language", "zh-CN", "--tools", "WindowState,DisplayInventory"],
        "env": {
            "WINDOWS_MCP_CLIENT": "deepseek-harness",
            "WINDOWS_MCP_CONTROL": "true",
            "WINDOWS_MCP_COOPERATIVE": "1",
            "WINDOWS_MCP_POINTER": "virtual",
        },
        "failOnStartupError": False,
        "reconnect": {"enabled": False},
    }
    (tmp_path / "dsh.cordis.patch.yml").write_text(yaml.safe_dump([{"config": cfg}]), "utf8")
    return server_entry(tmp_path)


@pytest.fixture
def runtime():
    return {
        "build": "coop-3.15.8-r11-dsh-dev",
        "enabled": True,
        "cooperative": True,
        "pointer_mode": "virtual",
        "timing": {
            "wait_mode": "intervention", "resume_idle_seconds": 3,
            "batch_wait_limit_seconds": 15, "auto_return_seconds": 8,
        },
        "notice": {"layout": "top_center", "exit": "physical_esc"},
        "capture_policy": "explicit_full_window_only",
    }


def test_new_profile_and_repeat(tmp_path, entry):
    assert entry["config"]["toolLoading"] == "on-demand"
    assert "reconnect" not in entry["config"]
    original = b"\xef\xbb\xbf# keep\r\n- id: agent-default-model\r\n  config: {provider: trae}\r\n"
    action, result = plan(original, entry)
    assert action == "add" and result.startswith(original)
    path = tmp_path / "cordis.patch.yml"
    path.write_bytes(original)
    backup = apply_change(path, original, result, tmp_path / "backups")
    assert path.read_bytes() == result
    assert backup.read_bytes() == original
    assert plan(result, entry) == ("unchanged", result)
    assert apply_change(path, result, result, tmp_path / "backups") is None


def test_switch_path_only(entry, tmp_path):
    old = deepcopy(entry)
    root = tmp_path / "旧版 测试"
    old["config"].update(cwd=str(root), command=str(root / ".venv" / "Scripts" / "windows-mcp.exe"))
    _, data = plan(b"[]\n", old)
    data = data.replace(b"toolLoading: on-demand", b"toolLoading: on-demand # keep me")
    action, result = plan(data, entry)
    assert action == "switch path"
    assert b"# keep me" in result
    assert parse(result) == [{"insert": [entry]}]


@pytest.mark.parametrize(
    "data",
    [
        b"- id: windows-mcp-bridge\n",
        b"- id: mcp-manager\n  config: {servers: {windows: {}}}\n",
        b"- id: other\n  config: {serverName: windows}\n",
        b"- id: other\n  id: duplicate\n",
        b"- id: &ref other\n",
        b"- id: !!js invalid\n",
        b"- id: mcp-windows-personal\n  disabled: true\n",
        b"invalid: yaml",
    ],
)
def test_conflicting_profiles_fail_closed(entry, data):
    with pytest.raises(ProfileError):
        plan(data, entry)


def test_custom_tool_policy_and_duplicates(entry):
    _, data = plan(b"[]", entry)
    with pytest.raises(ProfileError):
        plan(data + data, entry)
    entry["config"]["args"][-1] += ",Batch"
    with pytest.raises(ProfileError):
        plan(data, entry)


def test_queue_upgrade_preserves_client_and_other_settings(entry):
    _, data = plan(b"- id: agent-default-model\n  config: {provider: trae}\n", entry)
    entry["config"]["env"]["WINDOWS_MCP_QUEUE_TIMEOUT"] = "45"
    action, updated = plan(data, entry)
    assert action == "upgrade queue"
    assert (
        b"".join(
            line for line in updated.splitlines(True) if b"WINDOWS_MCP_QUEUE_TIMEOUT" not in line
        )
        == data
    )
    assert plan(updated, entry) == ("unchanged", updated)
    entry["config"]["env"]["WINDOWS_MCP_QUEUE_TIMEOUT"] = "90"
    with pytest.raises(ProfileError):
        plan(data, entry)


def test_concurrent_write(tmp_path, entry):
    path = tmp_path / "cordis.patch.yml"
    path.write_bytes(b"- id: concurrent\n")
    _, data = plan(b"[]", entry)
    with pytest.raises(ProfileError, match="changed"):
        apply_change(path, b"[]", data, tmp_path / "backups")
    assert path.read_bytes() == b"- id: concurrent\n"


@pytest.mark.parametrize("mode", ["preview", "observe", "apply", "pending", "invalid", "changed", "failed", "disabled"])
def test_installer_flow(tmp_path, entry, runtime, monkeypatch, mode):
    original = b"- id: agent-default-model\n  config: {provider: trae}\n"
    profile = tmp_path / "desktop"
    profile.mkdir()
    path = profile / "cordis.patch.yml"
    path.write_bytes(original)
    package = {"dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-web-app"]}}}
    (profile / "package.json").write_text(json.dumps(package), encoding="utf8")
    digest = hashlib.sha256(original).hexdigest() if mode != "changed" else "0" * 64
    version = "0.3.0.0" if mode != "invalid" else "unknown"
    argv = ["dsh_profile.py", str(profile), str(tmp_path), version, digest]
    if mode == "observe":
        argv.append("--observe")
    elif mode != "preview":
        argv.append("--apply")
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(sys, "executable", str(tmp_path / ".venv" / "Scripts" / "python.exe"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(dsh_profile, "running", lambda path: mode != "pending")
    monkeypatch.setattr(dsh_profile.time, "sleep", lambda seconds: None)
    if mode == "disabled":
        runtime["cooperative"] = False
    check = AsyncMock(return_value=runtime, side_effect=TimeoutError if mode == "failed" else None)
    monkeypatch.setattr(doctor, "check", check)
    if mode == "pending":
        with pytest.raises(SystemExit) as err:
            dsh_profile.main()
        assert err.value.code == 2
    elif mode in ("invalid", "changed", "failed", "disabled"):
        with pytest.raises((ProfileError, TimeoutError)):
            dsh_profile.main()
    else:
        dsh_profile.main()
    backups = list(tmp_path.glob("Windows-MCP-Personal/dsh-backup/*.yml"))
    if mode in ("apply", "pending"):
        check.assert_awaited_once_with(entry["config"], probe_status=True)
        assert parse(path.read_bytes()) == parse(original) + [{"insert": [entry]}]
        assert len(backups) == 1 and backups[0].read_bytes() == original
    else:
        assert not backups and path.read_bytes() == original
    if mode in ("disabled", "changed", "failed"):
        assert not (tmp_path / "dsh.manager.patch.yml").exists()


@pytest.fixture
def fake_stdio(monkeypatch, entry, runtime, tmp_path):
    """Exercise doctor.check without connecting to a client, subprocess or desktop."""
    monkeypatch.setattr(sys, "executable", str(tmp_path / ".venv" / "Scripts" / "python.exe"))
    status = SimpleNamespace(name="ControlStatus", input_schema={"properties": {"task_timeout_seconds": {}}})
    tools = [SimpleNamespace(name="WindowState"), SimpleNamespace(name="DisplayInventory"), status]
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.list_tools.return_value = tools
    client.call_tool.return_value = SimpleNamespace(data=runtime)
    transport = Mock()
    monkeypatch.setattr(doctor, "Client", Mock(return_value=client))
    monkeypatch.setattr(doctor, "StdioTransport", transport)
    return client, transport


@pytest.mark.parametrize("observe", [True, False])
async def test_only_dsh_probes_candidate(entry, fake_stdio, observe):
    config = entry["config"]
    client, transport = fake_stdio
    if not observe:
        config["args"][-1] += ",Batch"
        client.list_tools.return_value.append(SimpleNamespace(name="Batch"))
    await doctor.check(config)
    client.call_tool.assert_not_awaited()
    await dsh_profile.check_candidate(config, observe=observe)
    client.call_tool.assert_awaited_once_with("ControlStatus", {"details": True, "release": True})
    sent = transport.call_args.kwargs
    assert sent["args"] == config["args"] and sent["cwd"] == config["cwd"]
    assert sent["command"] == config["command"] and sent["env"]["WINDOWS_MCP_COOPERATIVE"] == "1"


@pytest.mark.parametrize("key,value", [
    ("build", "coop-3.15.8-r10"), ("enabled", False), ("enabled", 1), ("cooperative", False),
    ("pointer_mode", "system"), ("timing.resume_idle_seconds", 1), ("timing.batch_wait_limit_seconds", 12),
    ("timing.auto_return_seconds", 0), ("timing.wait_mode", "batch"),
    ("notice.exit", "standard"), ("notice.layout", None), ("capture_policy", "display"),
    ("timing", None), ("notice", []),
])
async def test_runtime_policy_mismatch_fails_closed(entry, runtime, fake_stdio, key, value):
    container = runtime
    if "." in key:
        parent, key = key.split(".")
        container = runtime[parent]
    container[key] = value
    with pytest.raises(ProfileError, match="ControlStatus mismatch"):
        await dsh_profile.check_candidate(entry["config"], observe=False)


@pytest.mark.parametrize("key", ["WINDOWS_MCP_CONTROL", "WINDOWS_MCP_COOPERATIVE", "WINDOWS_MCP_CLIENT",
                                 "WINDOWS_MCP_POINTER"])
async def test_no_fallback_to_inherited_safety_flags(entry, fake_stdio, monkeypatch, key):
    config = entry["config"]
    monkeypatch.setenv(key, config["env"].pop(key))
    with pytest.raises(ProfileError, match="requires"):
        await dsh_profile.check_candidate(config, observe=False)
    fake_stdio[1].assert_not_called()


@pytest.mark.parametrize("mode", ["observe", "missing", "timeout", "extra", "no_report"])
async def test_doctor_rejects_unexpected_dsh_capabilities(entry, fake_stdio, mode):
    client, transport = fake_stdio
    tools = client.list_tools.return_value
    if mode == "observe":
        entry["config"]["args"][-1] += ",Batch"
    elif mode == "missing":
        tools.pop()
    elif mode == "extra":
        tools.append(SimpleNamespace(name="Click"))
    elif mode == "timeout":
        tools[-1].input_schema = {"properties": {}}
    else:
        client.call_tool.return_value.data = None
    with pytest.raises(ProfileError):
        await dsh_profile.check_candidate(entry["config"], observe=True)
    if mode != "no_report":
        client.call_tool.assert_not_awaited()
    if mode == "observe":
        transport.assert_not_called()
