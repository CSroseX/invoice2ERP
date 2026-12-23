"""Guards on the Docker build context (.dockerignore), used by the demo image build."""
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _ignored(path: str) -> bool:
    """Whether .dockerignore leaves `path` out of the build context (last matching rule wins)."""
    ignored = False
    for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines():
        rule = line.strip()
        if not rule or rule.startswith("#"):
            continue
        negate = rule.startswith("!")
        pattern = rule.lstrip("!").rstrip("/")
        if fnmatch(path, pattern) or fnmatch(path, pattern + "/*") or path.startswith(pattern + "/"):
            ignored = not negate
    return ignored


def test_image_leaves_out_secrets_and_local_state():
    for path in [".env", "logs/audit.jsonl", ".venv/bin/python"]:
        assert _ignored(path), f"{path} should be excluded by .dockerignore"


def test_demo_image_dependencies_are_pinned():
    """An unpinned package could change OCR results or memory use on any image rebuild."""
    lines = (ROOT / "backend" / "process" / "requirements.txt").read_text(encoding="utf-8").splitlines()
    packages = [line for line in lines if line.strip() and not line.startswith("#")]
    assert packages and all("==" in line for line in packages)
