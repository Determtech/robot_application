#!/usr/bin/env python
"""Run the VLA policy on live cameras and live arm angles, and print what it WOULD command. Never moves the arm.

Only motor registers are read: no goal, no torque, no configuration is written. The check fails (exit 1) when the
calibration in the motors differs from the calibration file, when a joint is outside its training range, or when the
first commanded position is far from where the arm is.

Run with the XLeRobot Python:
    HF_HUB_OFFLINE=1 ~/determ/XLeRobot/.venv/bin/python scripts/vla_dry_check.py --task "pick up the cup"
"""

import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import torch
from head_camera import head_camera
from lerobot.configs.policies import PreTrainedConfig
from lerobot.motors import Motor, MotorCalibration, MotorNormMode
from lerobot.motors.feetech import FeetechMotorsBus
from lerobot.policies.factory import get_policy_class, make_pre_post_processors
from lerobot.utils import register_third_party_plugins

ROOT = Path(__file__).resolve().parents[1]
ARM_PORT = "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5B14028826-if00"
WRIST = "/dev/v4l/by-id/usb-Sonix_Technology_Co.__Ltd._USB2.0_CAM1_USB2.0_CAM1-video-index0"


def read_arm(port: str, calibration_file: Path) -> tuple[list[str], np.ndarray, list[str]]:
    calibration = {k: MotorCalibration(**v) for k, v in json.loads(calibration_file.read_text()).items()}
    motors = {
        name: Motor(c.id, "sts3215", MotorNormMode.RANGE_0_100 if name == "gripper" else MotorNormMode.DEGREES)
        for name, c in calibration.items()
    }
    bus = FeetechMotorsBus(port=port, motors=motors, calibration=calibration)
    bus.connect(handshake=False)
    try:
        problems = []
        for name, c in calibration.items():
            for register, expected in (
                ("Homing_Offset", c.homing_offset),
                ("Min_Position_Limit", c.range_min),
                ("Max_Position_Limit", c.range_max),
            ):
                actual = bus.read(register, name, normalize=False)
                if actual != expected:
                    problems.append(f"{name} {register}: motor has {actual}, calibration file has {expected}")
        position = np.array([bus.read("Present_Position", name) for name in motors], dtype=np.float32)
    finally:
        bus.disconnect(disable_torque=False)  # leave the torque setting as it was
    return list(motors), position, problems


def grab(device: str, width: int, height: int) -> np.ndarray:
    capture = cv2.VideoCapture(device, cv2.CAP_V4L2)
    capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    frame = None
    for _ in range(30):  # let the exposure settle
        try:
            ok, image = capture.read()
        except cv2.error:  # the Femto Bolt sometimes sends an empty MJPG frame
            continue
        frame = image if ok else frame
    capture.release()
    if frame is None:
        sys.exit(f"no image from {device}")
    if frame.shape[:2] != (height, width):
        sys.exit(f"{device} gave {frame.shape[1]}x{frame.shape[0]}, asked for {width}x{height}")
    return cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)


def size(text: str) -> tuple[int, int]:
    width, height = text.lower().split("x")
    return int(width), int(height)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--policy", type=Path, default=ROOT / "models/coffee_run_29999_lerobot")
    parser.add_argument("--calibration", type=Path, default=ROOT / "config/calibration/xlerobot_left.json")
    parser.add_argument("--port", default=ARM_PORT)
    parser.add_argument("--head", help="default: the Femto Bolt colour stream, found by serial number")
    parser.add_argument("--head-size", type=size, default=(1280, 720))
    parser.add_argument("--wrist", default=WRIST)
    parser.add_argument("--wrist-size", type=size, default=(640, 480))
    parser.add_argument("--task", action="append", required=True, help="prompt; repeat to compare prompts")
    parser.add_argument("--max-first-step", type=float, default=15.0, help="largest accepted first command, degrees")
    parser.add_argument("--save", type=Path, help="folder for the two camera images")
    args = parser.parse_args()

    names, state, problems = read_arm(args.port, args.calibration)
    head, wrist = grab(args.head or head_camera(), *args.head_size), grab(args.wrist, *args.wrist_size)
    if args.save:
        args.save.mkdir(parents=True, exist_ok=True)
        for name, image in (("head", head), ("wrist", wrist)):
            cv2.imwrite(str(args.save / f"{name}.png"), cv2.cvtColor(image, cv2.COLOR_RGB2BGR))

    register_third_party_plugins()  # the checkpoint names the openpi_image_resize step
    config = PreTrainedConfig.from_pretrained(args.policy)
    policy = get_policy_class(config.type).from_pretrained(args.policy, config=config, strict=True).to("cuda").eval()
    pre, post = make_pre_post_processors(config, pretrained_path=str(args.policy))
    stats = next(s for s in pre.steps if hasattr(s, "stats") and s.stats).stats["observation.state"]
    low, high = (np.asarray(stats[k], dtype=np.float32) for k in ("q01", "q99"))
    for name, value, lo, hi in zip(names, state, low, high):
        if not lo - 5 <= value <= hi + 5:
            problems.append(f"{name} is at {value:.1f}, outside the training range {lo:.1f}..{hi:.1f}")

    def predict(task: str, arm: np.ndarray) -> np.ndarray:
        def tensor(image: np.ndarray) -> torch.Tensor:
            return torch.from_numpy(image).permute(2, 0, 1).float() / 255

        torch.manual_seed(0)  # same starting noise, so differences come from the inputs
        frame = {
            "observation.images.base_0_rgb": tensor(head),
            "observation.images.left_wrist_0_rgb": tensor(wrist),
            "observation.state": torch.from_numpy(arm.copy()),
            "task": task,
        }
        with torch.no_grad():
            return post(policy.predict_action_chunk(pre(frame))).float().cpu().numpy()[0]

    np.set_printoptions(precision=1, suppress=True, linewidth=140)
    print("joints      ", names)
    print("train q01   ", low)
    print("train q99   ", high)
    print("arm now     ", state)
    for task in args.task:
        start = time.time()
        chunk = predict(task, state)
        print(f"\ntask {task!r}: {len(chunk)} actions, {time.time() - start:.2f} s")
        for i in sorted({0, len(chunk) // 4, len(chunk) // 2, 3 * len(chunk) // 4, len(chunk) - 1}):
            print(f"  action[{i:2d}] ", chunk[i])
        print("  largest change between two actions", np.abs(np.diff(chunk, axis=0)).max(axis=0))
        step = np.abs(chunk[0] - state)
        if not np.isfinite(chunk).all():
            problems.append(f"{task!r}: the policy returned non-finite values")
        elif step.max() > args.max_first_step:
            problems.append(f"{task!r}: first command moves {names[step.argmax()]} by {step.max():.1f}")

    # Does the policy use the arm angles? Its first command should follow a shifted reading.
    shift = np.where(state > (low + high) / 2, -10, 10).astype(np.float32)
    moved = predict(args.task[0], state + shift)[0] - predict(args.task[0], state)[0]
    print("\nreading shifted by  ", shift)
    print("first command moved ", moved)

    print("\nPROBLEMS:" if problems else "\nOK: calibration matches, arm in range, first command close to the arm")
    for problem in problems:
        print(" -", problem)
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
