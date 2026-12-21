"""Exercise the profile planner without touching a live DSH installation."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock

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
        "args": ["serve", "--tools", "WindowState,DisplayInventory"],
        "env": {"WINDOWS_MCP_CLIENT": "deepseek-harness"},
        "failOnStartupError": False,
        "reconnect": {"enabled": False},
    }
    (tmp_path / "dsh.cordis.patch.yml").write_text(yaml.safe_dump([{"config": cfg}]), "utf8")
    return server_entry(tmp_path)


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


@pytest.mark.parametrize("mode", ["preview", "apply", "pending", "invalid", "changed", "failed"])
def test_installer_flow(tmp_path, entry, monkeypatch, mode):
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
    if mode != "preview":
        argv.append("--apply")
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(dsh_profile, "running", lambda path: mode != "pending")
    monkeypatch.setattr(dsh_profile.time, "sleep", lambda seconds: None)
    check = AsyncMock(side_effect=TimeoutError if mode == "failed" else None)
    monkeypatch.setattr(doctor, "check", check)
    if mode == "pending":
        with pytest.raises(SystemExit) as err:
            dsh_profile.main()
        assert err.value.code == 2
    elif mode in ("invalid", "changed", "failed"):
        with pytest.raises((ProfileError, TimeoutError)):
            dsh_profile.main()
    else:
        dsh_profile.main()
    backups = list(tmp_path.glob("Windows-MCP-Personal/dsh-backup/*.yml"))
    if mode in ("apply", "pending"):
        check.assert_awaited_once_with(entry["config"])
        assert parse(path.read_bytes()) == parse(original) + [{"insert": [entry]}]
        assert len(backups) == 1 and backups[0].read_bytes() == original
    else:
        assert not backups and path.read_bytes() == original
