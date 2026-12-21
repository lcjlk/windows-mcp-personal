"""Plan one DSH Desktop server change. Keep unrelated profile bytes intact."""

import argparse
import asyncio
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

import yaml


ENTRY = "mcp-windows-personal"
PLUGIN = "@deepseek-ai/dsh-mcp-manager/server"


class ProfileError(Exception):
    pass


class ProfileLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent) or self.peek_event().anchor:
            raise ProfileError("YAML anchors require manual review.")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep)
        if len(mapping) != len(node.value):
            raise ProfileError("Duplicate YAML key. Check the profile manually.")
        return mapping


def parse(text):
    try:
        rows = yaml.load(text, Loader=ProfileLoader)
    except yaml.YAMLError, RecursionError:
        raise ProfileError("Unsupported YAML. Review cordis.patch.yml manually.") from None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ProfileError("Expected a YAML list of desktop patches.")
    return rows


def server_entry(export):
    # The legacy bridge export already contains the Windows-specific TEMP and UTF-8 settings.
    config = parse((export / "dsh.cordis.patch.yml").read_bytes())[0]["config"]
    config.pop("failOnStartupError", None)
    config.pop("reconnect", None)
    config["toolLoading"] = "on-demand"
    return {"id": ENTRY, "name": PLUGIN, "config": config}


def check_conflicts(obj):
    if isinstance(obj, list):
        for item in obj:
            check_conflicts(item)
    elif isinstance(obj, dict):
        if (
            obj.get("id") in (ENTRY, "windows-mcp-bridge")
            or str(obj.get("serverName", "")).lower() == "windows"
            or (isinstance(obj.get("servers"), dict) and "windows" in obj["servers"])
            or "windows-mcp.exe" in str(obj.get("command", "")).lower()
        ):
            raise ProfileError(
                "Conflicting Windows server or legacy bridge. No automatic replacement."
            )
        for item in obj.values():
            check_conflicts(item)


def plan(original, entry):
    """Allow new registrations, path changes and the default queue timeout on known templates."""
    text = original.decode("utf-8-sig")
    rows = parse(text)
    matches = []
    for i, row in enumerate(rows):
        group = row.get("insert")
        if isinstance(group, list):
            matches.extend(
                (i, j)
                for j, child in enumerate(group)
                if isinstance(child, dict) and child.get("id") == ENTRY
            )
    if len(matches) > 1:
        raise ProfileError("Multiple Personal entries. Resolve duplicates first.")
    newline = "\r\n" if "\r\n" in text else "\n"
    if not matches:
        check_conflicts(rows)
        block = {"insert": [entry]}
        snippet = yaml.safe_dump([block], allow_unicode=True, sort_keys=False, width=512)
        if not rows and text.strip() == "[]":
            text = ""
        result = text + (newline if text and not text.endswith("\n") else "")
        result += snippet.replace("\n", newline)
        rows.append(block)
        action = "add"
    else:
        i, j = matches[0]
        current = rows[i]["insert"][j]
        rows[i]["insert"][j] = None
        check_conflicts(rows)
        if current == entry:
            return "unchanged", original
        cfg = current.get("config")
        if not isinstance(cfg, dict) or not isinstance(cfg.get("cwd"), str):
            raise ProfileError("Unexpected Personal entry. Review manually.")
        old = Path(cfg["cwd"])
        command = old / ".venv" / "Scripts" / "windows-mcp.exe"
        paths = {key: entry["config"][key] for key in ("command", "cwd")}
        env = cfg.get("env")
        setting = "WINDOWS_MCP_QUEUE_TIMEOUT"
        upgrade = (
            isinstance(env, dict)
            and setting not in env
            and entry["config"]["env"].get(setting) == "45"
        )
        if upgrade:
            paths["env"] = env | {setting: "45"}
        candidate = current | {"config": cfg | paths}
        if (
            not old.is_absolute()
            or not isinstance(cfg.get("command"), str)
            or Path(cfg["command"]) != command
            or candidate != entry
        ):
            raise ProfileError(
                "Different mode, tools or custom settings. Preserve them and merge manually."
            )

        # Edit only known fields, preserving comments, order, quotes elsewhere and credentials.
        def field(mapping, key):
            return next(v for k, v in mapping.value if k.value == key)

        doc = yaml.compose(text, Loader=ProfileLoader)
        item = field(doc.value[i], "insert").value[j]
        config = field(item, "config")
        edits = []
        if upgrade:
            mapping = field(config, "env")
            if mapping.flow_style or not mapping.value:
                raise ProfileError("Review inline environment settings manually.")
            mark = mapping.value[0][0].start_mark
            edits.append((mark.index, mark.index, f'{setting}: "45"{newline}' + " " * mark.column))
        for key in ("cwd", "command"):
            if cfg[key] == entry["config"][key]:
                continue
            node = field(config, key)
            if node.style not in (None, "'", '"'):
                raise ProfileError("Cannot safely edit multiline paths.")
            edits.append(
                (
                    node.start_mark.index,
                    node.end_mark.index,
                    json.dumps(entry["config"][key], ensure_ascii=False),
                )
            )
        result = text
        for start, end, value in sorted(edits, reverse=True):
            result = result[:start] + value + result[end:]
        rows[i]["insert"][j] = entry
        action = "upgrade queue" if upgrade else "switch path"
    if parse(result) != rows:
        raise ProfileError("Profile verification failed. No changes written.")
    encoding = "utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
    return action, result.encode(encoding)


def apply_change(path, original, result, backup_dir):
    if result == original:
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / datetime.now().strftime("cordis.patch.%Y%m%d-%H%M%S-%f.yml")
    with backup.open("xb") as output:
        output.write(original)
    print(f"Backup: {backup}")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, suffix=".tmp") as temp:
        staged = Path(temp.name)
        temp.write(result)
    try:
        if path.is_symlink() or path.read_bytes() != original:
            raise ProfileError("Profile changed during setup. Re-run the preview.")
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)
    if path.read_bytes() != result:
        raise ProfileError("Profile changed after writing. Compare it with the backup.")
    return backup


def running(command):
    import psutil

    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").lower() != "windows-mcp.exe":
            continue
        try:
            parent = process.parent()
            if (
                parent
                and parent.name().lower() == "deepseek harness.exe"
                and Path(process.exe()) == command
            ):
                return True
        except psutil.Error, OSError:
            continue
    return False


def main():
    from doctor import check

    parser = argparse.ArgumentParser()
    parser.add_argument("profile", type=Path)
    parser.add_argument("export", type=Path)
    parser.add_argument("version")
    parser.add_argument("profile_hash")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    path = args.profile / "cordis.patch.yml"
    original = path.read_bytes()
    if hashlib.sha256(original).hexdigest() != args.profile_hash.lower():
        raise ProfileError("Profile changed while installing dependencies. Re-run setup.")
    entry = server_entry(args.export)
    config = entry["config"]
    asyncio.run(check(config))
    snippet = args.export / "dsh.manager.patch.yml"
    snippet.write_text(
        yaml.safe_dump([{"insert": [entry]}], sort_keys=False, allow_unicode=True, width=512),
        encoding="utf8",
    )
    print("[4/4] DSH manager | windows | on-demand")
    package = json.loads((args.profile / "package.json").read_text(encoding="utf-8-sig"))
    bundles = package.get("dsh", {}).get("profile", {}).get("bundles", [])
    if (
        not re.fullmatch(r"0\.3\.\d+(?:\.\d+)?", args.version)
        or "@deepseek-ai/dsh-web-app" not in bundles
    ):
        raise ProfileError(
            "Start DSH Desktop 0.3.x with its default desktop profile, or review the export manually."
        )
    action, result = plan(original, entry)
    print(f"Plan: {action} | target: {config['command']}")
    if not args.apply:
        print("Preview only. Client unchanged.")
        return
    backup_dir = Path(os.environ["LOCALAPPDATA"]) / "Windows-MCP-Personal" / "dsh-backup"
    apply_change(path, original, result, backup_dir)
    for _ in range(12):
        if running(Path(config["command"])):
            print("DSH child process detected. Verify mcp__windows__ControlStatus in a fresh chat.")
            return
        time.sleep(1)
    print(
        "Profile saved. Activation pending: restart DSH and verify ControlStatus in a fresh chat."
    )
    sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except (ProfileError, OSError, UnicodeError, json.JSONDecodeError, TimeoutError) as exc:
        sys.exit(f"DSH: {exc}")
