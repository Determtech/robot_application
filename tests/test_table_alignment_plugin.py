"""The table alignment package and scripts run inside the XLeRobot environment (they need lerobot and OpenCV), so
their tests do too."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "xlerobot_table_alignment"
XLEROBOT_PYTHON = ROOT.parent / "XLeRobot" / ".venv" / "bin" / "python"


def test_table_alignment_suite_passes_in_the_xlerobot_environment():
    if not XLEROBOT_PYTHON.is_file():
        pytest.skip(f"{XLEROBOT_PYTHON} not found")
    run = subprocess.run(
        [str(XLEROBOT_PYTHON), "-m", "pytest", "-q", "-p", "no:cacheprovider", str(PLUGIN / "tests")],
        capture_output=True, text=True, cwd=PLUGIN,
    )
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-2000:]


def test_the_alignment_scripts_use_this_repositorys_package():
    if not XLEROBOT_PYTHON.is_file():
        pytest.skip(f"{XLEROBOT_PYTHON} not found")
    probe = "import _vendored, xlerobot_table_alignment as m; print(m.__file__)"
    run = subprocess.run([str(XLEROBOT_PYTHON), "-c", probe], capture_output=True, text=True,
                         cwd=ROOT / "table_alignment")
    assert run.returncode == 0, run.stderr
    assert Path(run.stdout.strip()).is_relative_to(PLUGIN)
