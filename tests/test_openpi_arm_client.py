"""Runs openpi_arm_client_checks.py with the XLeRobot Python (numpy, lerobot). Fake arm, no hardware."""

import subprocess
from pathlib import Path

import pytest

PYTHON = Path("/home/hche984/determ/XLeRobot/.venv/bin/python")


def test_openpi_arm_client_with_a_fake_arm(tmp_path):
    if not PYTHON.is_file():
        pytest.skip("no XLeRobot environment")
    checks = Path(__file__).with_name("openpi_arm_client_checks.py")
    done = subprocess.run([str(PYTHON), str(checks), str(tmp_path)], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count("ok check_") == 18
