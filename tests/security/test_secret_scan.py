import subprocess
import sys

from helpers import ROOT


def test_repository_has_no_secrets():
    r = subprocess.run([sys.executable, str(ROOT / "tests/security/scan_secrets.py"), str(ROOT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_scanner_detects_planted_key(tmp_path):
    (tmp_path / "leak.txt").write_text("key = AKIA" + "ABCDEFGHIJKLMNOP\n")
    r = subprocess.run([sys.executable, str(ROOT / "tests/security/scan_secrets.py"), str(tmp_path)], capture_output=True, text=True)
    assert r.returncode == 1


def test_gitignore_excludes_state_and_manifests():
    gi = (ROOT / ".gitignore").read_text()
    for pattern in ("state/*", "*.pem", ".env", "manifest*.json"):
        assert pattern in gi
