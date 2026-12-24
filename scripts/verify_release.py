"""Validate committed sources and the actual installer before a GitHub release."""

import argparse
import hashlib
from pathlib import Path
import re
import subprocess
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
LICENSES = {
    "LICENSE.md": "20ced59173768e20e91a43e3a80443aa1200b129c134f07f0cc45779747a1743",
    "LICENSES/Apache-2.0.txt": "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
}
CREDITS = ("Jeomon George", "MythrynOS", "yinkaisheng")
SECRET = re.compile(
    rb"github_pat_[\w]{40,}|gh[pousr]_[\w]{30,}|-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----"
    rb"|AKIA[A-Z0-9]{16}|sk-[\w-]{35,}|AIza[\w-]{35}|xox[baprs]-[\w-]{20,}"
    rb"|(?i:\bms-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b)"
    rb"""|(?i:(?:password|api_key|access_token)\s*[:=]\s*['"][a-z0-9_+/=-]{24,}['"])"""
)
LOCAL = re.compile(rb"(?i)(?:[A-Z]:/+Users/+|/(?:home|Users)/+)([^/\r\n]+)|[A-Z]:/+chatgpt gzq/")
VERSION = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)")
VISION_FILES = {
    "src/windows_mcp/vision.py", "Setup-Vision.cmd", "custom/setup-vision.ps1", "COOPERATIVE.md",
}


def check_file(name, data):
    path = Path(name)
    if (
        any(
            x.lower().startswith(("client-config", ".venv", ".git/")) or x.lower() == ".git"
            for x in path.parts
        )
        or path.name.lower() in (
            "settings.local.json", ".env", "vision.toml", "pointer-proof.png", "cooperative-preview.png"
        )
        or path.name.lower().startswith("vision.toml.")
        or re.fullmatch(r"Windows-MCP-r\d+-验收\.md", path.name, re.I)
        or (path.name.startswith(".env.") and path.name != ".env.example")
        or path.suffix.lower() in {".pem", ".key", ".pfx", ".p12", ".bak", ".log"}
    ):
        raise ValueError(f"Local or sensitive file: {name}")
    if SECRET.search(data):
        raise ValueError(f"Possible secret in {name}; value suppressed")
    for match in LOCAL.finditer(data.replace(b"\\", b"/")):
        if name.startswith("tests/") and match[1] in (b"me", b"John Doe", b"Public"):
            continue
        raise ValueError(f"Local path in {name}; value suppressed")
    if name in LICENSES and hashlib.sha256(data).hexdigest() != LICENSES[name]:
        raise ValueError(f"Review license changes before updating fingerprint: {name}")
    if name in {"NOTICE.md", "README.md"}:
        if any(author.encode() not in data for author in CREDITS):
            raise ValueError(f"Missing attribution in {name}")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--tag")
    cli.add_argument("--dist", type=Path)
    cli.add_argument("--dsh-preview", action="store_true")
    args = cli.parse_args()
    if args.dsh_preview and args.tag:
        cli.error("A DSH preview must not be tagged as a formal release.")
    head = git("rev-parse", "HEAD").decode().strip()
    version = git("show", "HEAD:VERSION").decode().strip()
    if not VERSION.fullmatch(version) or (args.tag is not None and args.tag != "v" + version):
        raise ValueError("Expected a vMAJOR.MINOR.PATCH tag matching VERSION")
    files = {}
    raw = git("ls-tree", "-r", "-z", "HEAD")
    with subprocess.Popen(
        ["git", "cat-file", "--batch"], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as proc:
        for record in raw.rstrip(b"\0").split(b"\0"):
            meta, raw_name = record.split(b"\t", 1)
            mode, kind, sha = meta.split()
            if kind != b"blob" or mode not in (b"100644", b"100755"):
                raise ValueError("Unexpected symlink or submodule")
            name = raw_name.decode()
            proc.stdin.write(sha + b"\n")
            proc.stdin.flush()
            size = int(proc.stdout.readline().split()[-1])
            data = proc.stdout.read(size)
            proc.stdout.read(1)
            check_file(name, data)
            files[name] = data
        proc.stdin.close()
    required = {*LICENSES, "NOTICE.md", "README.md", "VERSION", "SECURITY.md", "Install.cmd"}
    if VISION_FILES.intersection(files):
        required.update(VISION_FILES)
    if required - files.keys():
        raise ValueError("Required files missing")
    if args.dist:
        root = "Windows-MCP-DSH-r11" if args.dsh_preview else "Windows-MCP-Personal"
        if args.dsh_preview:
            required.update({
                "DSH.cmd", "DSH-START.md", "custom/dsh-tests/02-开发版r11-DSH测试.txt",
                "custom/settings.json", "custom/doctor.py", "custom/export-clients.ps1",
                "src/windows_mcp/desktop/excel_select.py", "src/windows_mcp/tools/query_budget.py",
            })
            required.update(n for n in files if n.startswith("src/windows_mcp/") and n.endswith((".py", ".json")))
        archive = args.dist / (root + ".zip")
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if (args.dist / "SHA256SUMS.txt").read_text().strip() != f"{digest}  {archive.name}":
            raise ValueError("Checksum mismatch")
        with ZipFile(archive) as package:
            seen = set()
            for item in package.namelist():
                name = item.removeprefix(root + "/")
                if name == item or name in seen or "\\" in name or ".." in name.split("/"):
                    raise ValueError("Invalid path or duplicate file in archive")
                data = package.read(item)
                expected = files.get(name) if name != "COMMIT.txt" else (head + "\n").encode()
                if name.endswith(".cmd") and expected is not None:
                    expected = expected.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                if data != expected:
                    raise ValueError(f"Archive differs from commit: {name}")
                check_file(name, data)
                seen.add(name)
            if (
                required
                | {"COMMIT.txt", "custom/setup.ps1", "custom/dsh.ps1", "custom/dsh_profile.py",
                   "uv.lock", "src/windows_mcp/__main__.py"}
            ) - seen:
                raise ValueError("Incomplete installer")
    print(f"Verified {len(files)} files at {head} for {version}")


if __name__ == "__main__":
    main()
