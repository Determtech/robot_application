"""Use the xlerobot_table_alignment package kept in this repository, not a copy installed in the environment.

The scripts in this folder run with the XLeRobot environment's Python, which may also have the XLeRobot
repository's own copy installed; importing this module first puts plugins/xlerobot_table_alignment ahead of it.
"""

import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "plugins" / "xlerobot_table_alignment"
if str(PACKAGE) not in sys.path:
    sys.path.insert(0, str(PACKAGE))
