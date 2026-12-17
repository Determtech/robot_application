"""Find a USB camera's /dev/video device by its serial number, whatever number or USB port it got.

Neither /dev/videoN nor the by-id or by-path names are stable for the head Femto Bolt:
- the numbers change between boots (on 2026-12-17 /dev/video0 was the left-wrist camera);
- the colour and the infrared stream claim the same by-id name, and the one that loads last gets it;
- by-path changes when the camera is plugged into another USB port.
The serial number and the USB interface (00 colour, 02 infrared on the Femto Bolt) do not change.

No dependencies beyond the standard library: scripts/head_camera.py loads this from the XLeRobot environment.
"""

from __future__ import annotations

from pathlib import Path

HEAD_CAMERA_SERIAL = "CL876410046"
COLOUR_INTERFACE = "00"


def video_device(serial: str, interface: str = COLOUR_INTERFACE,
                 sys_class: Path = Path("/sys/class/video4linux")) -> str:
    """The capture node (index 0) of USB interface ``interface`` of the camera with this serial number."""
    for node in sorted(sys_class.glob("video*")):
        usb_interface = (node / "device").resolve()
        try:
            if (
                (node / "index").read_text().strip() == "0"
                and (usb_interface / "bInterfaceNumber").read_text().strip() == interface
                and (usb_interface.parent / "serial").read_text().strip() == serial
            ):
                return f"/dev/{node.name}"
        except OSError:  # not a USB camera
            continue
    raise RuntimeError(f"camera with serial number {serial} not found; is it plugged in?")
