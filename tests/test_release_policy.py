from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from verify_release import check_file, VERSION


@pytest.mark.parametrize(
    "path,content",
    [
        ("client-config/codex.toml", b""),
        ("custom/settings.local.json", b""),
        (".env", b""),
        ("read.txt", b"ghp_" + b"x" * 36),
        ("src/settings.py", b"C:" + b"/Us" + b"ers/example/Documents"),
        ("LICENSE.md", b"removed"),
        ("NOTICE.md", b"Missing attribution"),
    ],
)
def test_refuse_sensitive_or_incomplete_files(path, content):
    with pytest.raises(ValueError):
        check_file(path, content)


def test_only_stable_version():
    assert VERSION.fullmatch("0.5.0")
    assert not VERSION.fullmatch("0.5.0-rc.1")
