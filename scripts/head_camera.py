"""Find the colour stream of the head Femto Bolt, whatever /dev/video number or USB port it got.

The search itself is robot_app.cameras (standard library only), shared with the table alignment.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from robot_app.cameras import HEAD_CAMERA_SERIAL as SERIAL, video_device  # noqa: E402


def head_camera(serial: str = SERIAL, sys_class: Path = Path("/sys/class/video4linux")) -> str:
    try:
        return video_device(serial, sys_class=sys_class)
    except RuntimeError:
        raise RuntimeError(f"head camera (Femto Bolt {serial}) not found; is it plugged in?") from None


if __name__ == "__main__":
    print(head_camera())
