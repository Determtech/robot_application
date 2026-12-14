"""Find the colour stream of the head Femto Bolt, whatever /dev/video number it got.

The colour and the infrared stream of the camera claim the same name in /dev/v4l/by-id, and the one that loads last
gets it: after a restart on 2026-12-14 that name led to the infrared stream (1024 wide, Y16). The serial number and
the USB interface (00 colour, 02 infrared) do not change.
"""

from pathlib import Path

SERIAL = "CL876410046"
COLOUR_INTERFACE = "00"


def head_camera(serial: str = SERIAL, sys_class: Path = Path("/sys/class/video4linux")) -> str:
    for node in sorted(sys_class.glob("video*")):
        interface = (node / "device").resolve()
        try:
            if (
                (node / "index").read_text().strip() == "0"
                and (interface / "bInterfaceNumber").read_text().strip() == COLOUR_INTERFACE
                and (interface.parent / "serial").read_text().strip() == serial
            ):
                return f"/dev/{node.name}"
        except OSError:  # not a USB camera
            continue
    raise RuntimeError(f"head camera (Femto Bolt {serial}) not found; is it plugged in?")


if __name__ == "__main__":
    print(head_camera())
