#!/usr/bin/env python
"""Drive the left SO-101 arm with a policy served by scripts/serve_openpi.py.

WITHOUT --move nothing is written to the motors: it reads the cameras and the arm, asks the server and prints what
the arm would do. WITH --move the arm clears the table: it works until the head camera shows no cup on the table,
goes back to where it started, looks three more times with the arm out of the way, and is then released (torque off,
it goes limp). If a cup turns up in those looks it carries on. It gives up after --max-duration seconds.

Run with the XLeRobot Python, with the server already READY:
    ~/determ/XLeRobot/.venv/bin/python scripts/openpi_arm_client.py            # dry run
    ~/determ/XLeRobot/.venv/bin/python scripts/openpi_arm_client.py --move                  # until the table is clear
    ~/determ/XLeRobot/.venv/bin/python scripts/openpi_arm_client.py --move --duration 20    # fixed time, no check

Stopping: Ctrl-C (or SIGTERM) goes back to the start pose and releases. A second Ctrl-C releases at once, wherever
the arm is. Neither is an emergency stop: cut the arm's power for that.

The last lines say "TABLE CLEAR" or "TABLE NOT CLEAR", and "ARM HOME" or "ARM NOT HOME" (measured). Exit codes: 0 finished or stopped, arm released; 1 fault or refused, arm released or never powered;
3 the arm could not be confirmed released.
"""

import argparse
import json
import math
import os
import signal
import sys
import time
from pathlib import Path

import numpy as np
from cup_watch import CupDetector, LookFailed, TableWatcher
from head_camera import head_camera

ROOT = Path(__file__).resolve().parents[1]
OPENPI = Path(os.environ.get("OPENPI_DIR", "~/determ/openpi")).expanduser()
ARM_PORT = "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5B14028826-if00"
WRIST = "/dev/v4l/by-id/usb-Sonix_Technology_Co.__Ltd._USB2.0_CAM1_USB2.0_CAM1-video-index0"
TASK = "Grab all the cups on the table then put them into the box"  # the training prompt
JOINTS = ("shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper")
RETURN_SPEED = 30.0  # degrees per second at most on the way back to the start pose
NEAR_START = 20.0  # degrees: the policy has put the arm back to rest by itself
GRIPPER_OPEN = 55.0  # percent: too wide to be holding a cup (it closed to about 40 on one)
CLEAR_PATIENCE_S = 10.0  # how long a clear table may wait for the policy to put the arm to rest
CONFIRM_LOOKS = 3
HOME_TOLERANCE = 10.0  # degrees: the arm counts as back at its start pose within this
MAX_OUTSIDE_TICKS = 60  # about 5 degrees: how far outside its calibrated range a joint may rest


class Fault(RuntimeError):
    """Something is wrong; stop the run."""


class Stop:
    """First signal: finish the run early. Second: do not even go back to the start pose."""

    def __init__(self) -> None:
        self.count = 0

    def install(self) -> None:
        for number in (signal.SIGINT, signal.SIGTERM):
            signal.signal(number, self._on_signal)

    def _on_signal(self, *_):
        self.count += 1
        print("\nStopping: back to the start pose" if self.count == 1 else "\nReleasing now", flush=True)


# ------------------------------------------------------------------------------------------------ policy server


class PolicyServer:
    """openpi's websocket protocol, with timeouts (openpi's own client waits forever)."""

    def __init__(self, host: str, port: int, timeout_s: float) -> None:
        sys.path.insert(0, str(OPENPI / "packages/openpi-client/src"))
        import websockets.sync.client
        from openpi_client import msgpack_numpy

        self._codec, self._timeout_s = msgpack_numpy, timeout_s
        try:
            connection = websockets.sync.client.connect(
                f"ws://{host}:{port}", compression=None, max_size=None, open_timeout=timeout_s, proxy=None
            )
            self._socket = connection.__enter__()  # kept open for the whole run
            self._socket.recv(timeout=timeout_s)  # metadata
        except Exception as e:
            raise Fault(f"no policy server at {host}:{port} ({type(e).__name__}); start scripts/serve_openpi.py") from e

    def actions(self, observation: dict) -> np.ndarray:
        try:
            self._socket.send(self._codec.packb(observation))
            reply = self._socket.recv(timeout=self._timeout_s)
        except Exception as e:
            raise Fault(f"policy server did not answer ({type(e).__name__}: {e})") from e
        if isinstance(reply, str):
            raise Fault(f"policy server error: {reply.strip().splitlines()[-1]}")
        return check_chunk(self._codec.unpackb(reply).get("actions"))


def check_chunk(chunk) -> np.ndarray:
    chunk = np.asarray(chunk, dtype=float) if chunk is not None else np.empty(0)
    if chunk.ndim != 2 or chunk.shape[1] != len(JOINTS) or not len(chunk):
        raise Fault(f"policy returned shape {chunk.shape}, expected [steps, {len(JOINTS)}]")
    if not np.isfinite(chunk).all():
        raise Fault("policy returned values that are not finite")
    return chunk


# ---------------------------------------------------------------------------------------------------------- arm


class Arm:
    """The SO-101 follower and its two cameras, through lerobot's robot class."""

    def __init__(self, args: argparse.Namespace) -> None:
        from lerobot.cameras.opencv import OpenCVCameraConfig
        from lerobot.robots.so_follower import SO101Follower, SO101FollowerConfig

        def camera(path, size):
            return OpenCVCameraConfig(index_or_path=Path(path), width=size[0], height=size[1], fps=30, fourcc="MJPG")

        if not args.calibration.is_file():
            raise Fault(f"arm calibration file not found: {args.calibration}")
        self.robot = SO101Follower(SO101FollowerConfig(
            port=args.arm_port, id=args.calibration.stem, calibration_dir=args.calibration.parent,
            cameras={"cam_head": camera(args.head or head_camera(), args.head_size),
                     "cam_right_wrist": camera(args.wrist, args.wrist_size)},
        ))
        self.bus = self.robot.bus
        self.powered = False

    def connect(self) -> None:
        """Opens the port and the cameras. Reads only."""
        self.bus.connect()
        if not self.bus.is_calibrated:
            raise Fault("the calibration in the motors differs from the calibration file; not moving")
        for camera in self.robot.cameras.values():
            camera.connect()

    def power_on(self) -> None:
        """Configure as lerobot does, but make every motor's target its present position before torque goes on."""
        enable = self.bus.enable_torque

        def enable_where_it_is(motors=None, num_retry=0):
            present = self.bus.sync_read("Present_Position", normalize=False, num_retry=3)
            goal = resting_goal(present, self.bus.calibration)
            for motor, ticks in goal.items():
                self.bus.write("Goal_Position", motor, ticks, normalize=False, num_retry=3)
            actual = self.bus.sync_read("Goal_Position", normalize=False, num_retry=3)
            if {m: int(v) for m, v in actual.items()} != goal:
                raise Fault(f"motor targets read back as {actual}, expected {goal}; torque left off")
            enable(motors, num_retry=3)

        self.powered = True  # from here on a release is owed, even when this fails half way
        self.bus.enable_torque = enable_where_it_is
        try:
            self.robot.configure()
        finally:
            self.bus.enable_torque = enable

    def state(self) -> np.ndarray:
        present = self.bus.sync_read("Present_Position", num_retry=3)
        return np.array([present[j] for j in JOINTS], dtype=float)

    def images(self) -> dict[str, np.ndarray]:
        return {name: camera.read_latest() for name, camera in self.robot.cameras.items()}

    def command(self, target: np.ndarray) -> None:
        self.bus.sync_write("Goal_Position", dict(zip(JOINTS, map(float, target))))

    def release(self) -> bool:
        """Torque off (only if this program switched it on) and everything closed. False: not confirmed."""
        released = True
        if self.powered:
            try:
                self.bus.disable_torque(num_retry=5)
                torque = self.bus.sync_read("Torque_Enable", normalize=False, num_retry=3)
                released = not any(torque.values())
            except Exception as e:
                print(f"could not release the arm: {e}", flush=True)
                released = False
        try:
            self.bus.disconnect(disable_torque=False)
        except Exception as e:
            print(f"closing the arm port failed: {e}", flush=True)
        for camera in self.robot.cameras.values():
            try:
                camera.disconnect()
            except Exception:  # never connected, or already gone
                pass
        return released


def resting_goal(present: dict, calibration: dict) -> dict[str, int]:
    """Present positions as targets, moved inside each joint's calibrated range when just outside it."""
    goal = {}
    for motor, ticks in present.items():
        limits = calibration[motor]
        goal[motor] = int(min(limits.range_max, max(limits.range_min, ticks)))
        if abs(goal[motor] - ticks) > MAX_OUTSIDE_TICKS:
            raise Fault(f"{motor} rests at {ticks}, outside its range {limits.range_min}..{limits.range_max}")
    return goal


# ---------------------------------------------------------------------------------------------------------- run


def limited(target: np.ndarray, present: np.ndarray, max_step: float) -> np.ndarray:
    return np.clip(target, present - max_step, present + max_step)


def may_go_home(state: np.ndarray, start: np.ndarray, clear_for_s: float) -> bool:
    """The table looks clear: is this a moment to leave the policy, without a cup in the gripper?

    The gripper's own reading cannot tell: holding a cup it stays within 3 percent of its target.
    """
    if np.abs(state - start)[:5].max() <= NEAR_START:
        return True
    return clear_for_s >= CLEAR_PATIENCE_S and state[5] >= GRIPPER_OPEN


def run_policy(arm, server, args, stop, end, start, watcher=None, clock=time.monotonic, sleep=time.sleep,
               record=lambda **_: None) -> str:
    """Ask for a chunk, execute its first steps, repeat. Returns "stopped", "elapsed" or "looks clear"."""
    first, period = True, 1 / args.fps
    while True:
        if stop.count:
            return "stopped"
        if clock() >= end:
            return "elapsed"
        state, images, asked = arm.state(), arm.images(), clock()
        if watcher is not None:
            watcher.update(images["cam_head"])
            since = watcher.clear_since
            if since is not None and may_go_home(state, start, clock() - since):
                return "looks clear"
        chunk = server.actions({"images": images, "state": state, "prompt": args.task})
        seconds = clock() - asked
        # The gripper is left out: pi0.5 often opens it at once from rest (41 -> 85 percent), which touches
        # nothing, and every command, the gripper's too, is still limited to --max-step from the present position.
        jump = np.abs(chunk[0] - state)[:5]
        record(state=state.tolist(), chunk=chunk.tolist(), infer_s=seconds)
        print(f"arm {np.round(state, 1)} -> {np.round(chunk[min(args.steps, len(chunk)) - 1], 1)}  ({seconds:.2f} s)",
              flush=True)
        if first and jump.max() > args.max_first_step:
            raise Fault(f"first command is {jump.max():.1f} away on {JOINTS[jump.argmax()]}; not moving")
        first = False
        if not args.move:
            sleep(1.0)
            continue
        next_tick = clock()
        for target in chunk[: args.steps]:
            if stop.count or clock() >= end:
                break
            arm.command(limited(target, arm.state(), args.max_step))
            next_tick += period
            sleep(max(0.0, next_tick - clock()))


def return_to(arm, start: np.ndarray, args, stop, sleep=time.sleep) -> bool:
    """Straight line in joint space, at RETURN_SPEED at most. A second stop signal abandons it."""
    here = arm.state()
    steps = max(1, math.ceil(max(3.0, np.abs(start - here).max() / RETURN_SPEED) * args.fps))
    for i in range(1, steps + 1):
        if stop.count > 1:
            return False
        arm.command(limited(here + (start - here) * i / steps, arm.state(), args.max_step))
        sleep(1 / args.fps)
    return True


def home_error(arm, start: np.ndarray) -> tuple[float, str]:
    """Largest distance of a joint from the start pose, as measured. The gripper does not matter for driving."""
    off = np.abs(arm.state() - start)[:5]
    return float(off.max()), JOINTS[int(off.argmax())]


def confirm_clear(arm, look, stop, sleep=time.sleep) -> bool:
    """Several looks in a row, all without a cup on the table. A look that fails counts as not clear."""
    for _ in range(CONFIRM_LOOKS):
        sleep(0.7)  # a new picture, and the arm at rest
        if stop.count:
            return False
        try:
            seen = look(arm.images()["cam_head"])
        except LookFailed as e:
            print(f"check: could not look ({e})", flush=True)
            return False
        print(f"check: {seen}", flush=True)
        if not seen.clear:
            return False
    return True


def clear_table(arm, server, args, stop, start, look, watcher, record, clock=time.monotonic, sleep=time.sleep) -> str:
    """Run the policy until the table is confirmed clear. Returns "clear", "not clear" or "stopped"."""
    end = clock() + args.max_duration
    while True:
        outcome = run_policy(arm, server, args, stop, end, start, watcher, clock, sleep, record)
        if outcome == "stopped":
            return outcome
        print("The table looks clear: going back to check" if outcome == "looks clear"
              else f"Time limit of {args.max_duration:g} s reached: going back to check", flush=True)
        return_to(arm, start, args, stop, sleep)
        clear = confirm_clear(arm, look, stop, sleep)
        if stop.count:
            return "stopped"
        if clear or outcome == "elapsed":
            return "clear" if clear else "not clear"
        print("Not clear yet: carrying on", flush=True)
        watcher.reset()


def run(arm, connect_server, args, stop, record=lambda **_: None, look=None, start_look=None, **timing) -> int:
    """The whole session around an arm object. Always releases what it powered.

    ``look`` (picture -> cup_watch.Look) is needed unless --duration is given; ``start_look`` is for tests.
    """
    fault, outcome, start, home = "", "", None, ""
    clock, sleep = timing.get("clock", time.monotonic), timing.get("sleep", time.sleep)
    try:
        server = connect_server()
        arm.connect()
        start = arm.state()
        if args.until_clear:
            sleep(0.7)
            seen = look(arm.images()["cam_head"])  # also proves the vision model works before anything moves
            print(f"cups: {seen}", flush=True)
            if seen.clear and confirm_clear(arm, look, stop, sleep):
                outcome = "clear"
        if args.move and not stop.count and outcome != "clear":
            arm.power_on()
        if outcome == "clear":
            pass  # nothing to do
        elif args.until_clear and args.move:
            watcher = TableWatcher(look, clock=clock, **({"start": start_look} if start_look else {}))
            outcome = clear_table(arm, server, args, stop, start, look, watcher, record, clock, sleep)
        else:
            outcome = run_policy(arm, server, args, stop, clock() + args.duration, start, None, clock, sleep, record)
    except Exception as e:
        fault = str(e) if isinstance(e, Fault) else f"{type(e).__name__}: {e}"
        print(f"FAULT: {fault}", flush=True)
    already_home = outcome in ("clear", "not clear") and not fault
    if arm.powered and start is not None and stop.count < 2 and not already_home:
        try:
            print("Back to the start pose", flush=True)
            return_to(arm, start, args, stop, sleep)
        except Exception as e:
            fault = fault or f"return to the start pose failed: {e}"
            print(f"Could not go back to the start pose: {e}", flush=True)
    if start is not None:
        try:
            sleep(0.3)
            off, joint = home_error(arm, start)
            home = "ARM HOME" if off <= HOME_TOLERANCE else f"ARM NOT HOME: {joint} is {off:.0f} degrees away"
        except Exception as e:
            home = f"ARM NOT HOME: could not read it ({e})"
    powered = arm.powered
    if not arm.release():
        print("ARM NOT CONFIRMED RELEASED: keep clear and cut its power", flush=True)
        return 3
    if fault:
        print(f"Rollout ended by a terminal fault: {fault}", flush=True)
        return 1
    print(home, flush=True)
    if outcome in ("clear", "not clear"):
        print("TABLE CLEAR" if outcome == "clear" else "TABLE NOT CLEAR", flush=True)
    elif outcome == "elapsed":
        print("Duration limit reached", flush=True)
    if powered:
        ending = ", arm released"
    elif args.move:
        ending = " (the arm did not need to move and was never switched on)"
    else:
        ending = " (dry run, nothing was written to the motors)"
    print("Rollout finished" + ending, flush=True)
    return 0


def check(arm) -> int:
    """Everything the run opens, opened and read once. Writes nothing to the motors."""
    try:
        arm.connect()
        state, images = arm.state(), arm.images()
        print(f"CHECK OK: arm at {np.round(state, 1)}, " + ", ".join(
            f"{name} {image.shape[1]}x{image.shape[0]}" for name, image in images.items()), flush=True)
        return 0
    except Exception as e:
        print(f"CHECK FAILED: {e}", flush=True)
        return 1
    finally:
        arm.release()


def size(text: str) -> tuple[int, int]:
    width, height = text.lower().split("x")
    return int(width), int(height)


def positive(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive number, got {text}")
    return value


def parse(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--move", action="store_true", help="REALLY move the arm; without it this is a dry run")
    parser.add_argument("--check", action="store_true",
                        help="only open both cameras and read the arm, then exit: 0 all fine, 1 not")
    parser.add_argument("--task", default=TASK, help="prompt (default: the training prompt)")
    parser.add_argument("--duration", type=positive,
                        help="run for this many seconds and stop, without looking at the table")
    parser.add_argument("--max-duration", type=positive, default=300.0,
                        help="without --duration: give up on clearing the table after this many seconds")
    parser.add_argument("--vision-model", default="gemma4:26b", help="Ollama model that finds the cups")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--fps", type=positive, default=30.0, help="rate the training data was recorded at")
    parser.add_argument("--steps", type=int, default=25, help="steps executed of each 50-step prediction")
    parser.add_argument("--max-step", type=positive, default=15.0,
                        help="largest distance of a command from the present position (degrees; percent for the gripper)")
    parser.add_argument("--max-first-step", type=positive, default=20.0, help="refuse to start if a joint, not the gripper, is commanded further than this")
    parser.add_argument("--server-timeout", type=positive, default=5.0, help="seconds")
    parser.add_argument("--arm-port", default=ARM_PORT)
    parser.add_argument("--calibration", type=Path, default=ROOT / "config/calibration/xlerobot_left.json")
    parser.add_argument("--head", help="default: the Femto Bolt colour stream, found by serial number")
    parser.add_argument("--head-size", type=size, default=(1280, 720))
    parser.add_argument("--wrist", default=WRIST)
    parser.add_argument("--wrist-size", type=size, default=(640, 480))
    parser.add_argument("--log", type=Path, help="write every arm reading and prediction to this JSONL file")
    args = parser.parse_args(argv)
    if args.steps < 1:
        parser.error("--steps must be at least 1")
    args.until_clear = args.duration is None
    if args.until_clear and tuple(args.head_size) != (1280, 720):
        parser.error("finding the tray needs --head-size 1280x720")
    args.duration = args.duration or 20.0  # the length of a dry run
    return args


def main() -> int:
    args, stop = parse(), Stop()
    stop.install()
    np.set_printoptions(suppress=True, linewidth=140)
    if args.check:
        try:
            return check(Arm(args))
        except Exception as e:
            print(f"CHECK FAILED: {e}", flush=True)
            return 1
    print("MOVING THE LEFT ARM" if args.move else "DRY RUN: the arm will not move", flush=True)
    log = None
    if args.log:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        log = args.log.open("w")

    def record(**entry):
        if log:
            log.write(json.dumps({"time": time.time(), **entry}) + "\n")
            log.flush()

    try:
        detector = None
        if args.until_clear:
            detector = CupDetector(args.vision_model)
            print(f"Loading {args.vision_model} to look for cups", flush=True)
            detector.load()
        arm = Arm(args)
    except Exception as e:
        print(f"Rollout ended by a terminal fault: {e}", flush=True)
        return 1
    return run(arm, lambda: PolicyServer(args.host, args.port, args.server_timeout), args, stop, record, look=detector)


if __name__ == "__main__":
    sys.exit(main())
