import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
REPO = PLUGIN.parents[1]
# This repository's xlerobot_table_alignment and alignment scripts, ahead of any installed copy.
sys.path[:0] = [str(PLUGIN), str(REPO / "table_alignment")]
# The XLeRobot robot class, only for the kinematics parity test (skipped without it).
XLEROBOT_SRC = REPO.parent / "XLeRobot" / "software" / "src"
if XLEROBOT_SRC.is_dir():
    sys.path.append(str(XLEROBOT_SRC))
