"""Checks for scripts/openpi_arm_client.py with a fake arm and server. Run by test_openpi_arm_client.py (needs numpy)."""

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cup_watch  # noqa: E402
import openpi_arm_client as client  # noqa: E402

REST = np.array([-4.0, -87.0, 97.0, 64.0, -4.0, 2.0])


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(seconds, 1e-3)


class FakeArm:
    def __init__(self, releases=True, fail_on_command=None):
        self.position, self.powered, self.commands = REST.copy(), False, []
        self.releases, self.fail_on_command, self.released = releases, fail_on_command, False

    def connect(self): ...

    def power_on(self):
        self.powered = True

    def state(self):
        return self.position.copy()

    def images(self):
        return {"cam_head": None}

    def command(self, target):
        assert self.powered and not self.released
        if self.fail_on_command is not None and len(self.commands) >= self.fail_on_command:
            raise ConnectionError("bus lost")
        self.commands.append((self.position.copy(), target.copy()))
        self.position = target.copy()

    def release(self):
        self.released = True
        return self.releases


def session(*argv, offset=5.0, arm=None, on_call=None):
    argv = [*argv] if "--duration" in argv else [*argv, "--duration", "20"]
    args, stop, clock, arm = client.parse(argv), client.Stop(), Clock(), arm or FakeArm()

    def actions(observation):
        clock.now += 0.25
        if on_call:
            on_call(stop)
        return client.check_chunk(observation["state"] + np.linspace(0.1, offset, 50)[:, None])

    code = client.run(arm, lambda: SimpleNamespace(actions=actions), args, stop, clock=clock, sleep=clock.sleep)
    return code, arm


def check_dry_run_is_the_default_and_never_powers_or_commands():
    code, arm = session("--duration", "5")
    assert code == 0 and not arm.powered and not arm.commands and arm.released


def check_a_move_returns_to_the_start_and_releases():
    code, arm = session("--move", "--duration", "3")
    assert code == 0 and arm.commands and arm.released
    assert np.allclose(arm.position, REST)


def check_every_command_is_limited():
    code, arm = session("--move", "--duration", "3", "--max-step", "2", offset=400.0)
    assert code == 0 and max(np.abs(t - p).max() for p, t in arm.commands) <= 2.0 + 1e-9


def check_first_stop_returns_second_stop_releases_at_once():
    def once(stop):
        stop.count = 1
    code, arm = session("--move", on_call=once)
    assert code == 0 and np.allclose(arm.position, REST) and arm.released

    def twice(stop):
        stop.count = 2
    code, arm = session("--move", on_call=twice)
    assert code == 0 and not arm.commands and arm.released


def check_faults_release_the_arm():
    code, arm = session("--move", arm=FakeArm(fail_on_command=3))
    assert code == 1 and arm.released

    def lost(stop):
        raise client.Fault("policy server did not answer")
    code, arm = session("--move", on_call=lost)
    assert code == 1 and arm.released and np.allclose(arm.position, REST)


def check_an_unconfirmed_release_is_reported():
    assert session("--move", "--duration", "1", arm=FakeArm(releases=False))[0] == 3


def check_a_far_first_command_is_refused():
    arm = FakeArm()
    args, stop, clock = client.parse(["--move", "--duration", "20"]), client.Stop(), Clock()
    server = SimpleNamespace(actions=lambda o: client.check_chunk(np.tile(REST + 40, (50, 1))))
    assert client.run(arm, lambda: server, args, stop, clock=clock, sleep=clock.sleep) == 1
    assert np.allclose(arm.position, REST)


def check_a_gripper_that_opens_at_once_is_not_refused_but_limited():
    arm = FakeArm()
    args, stop, clock = client.parse(["--move", "--duration", "3"]), client.Stop(), Clock()
    wide = REST.copy()
    wide[5] += 45.0
    server = SimpleNamespace(actions=lambda o: client.check_chunk(np.tile(wide, (50, 1))))
    assert client.run(arm, lambda: server, args, stop, clock=clock, sleep=clock.sleep) == 0
    assert arm.commands and max(np.abs(t - p).max() for p, t in arm.commands) <= args.max_step + 1e-9


def check_bad_predictions_are_refused():
    for bad in (None, np.zeros((50, 7)), np.full((50, 6), np.nan), np.zeros((0, 6))):
        try:
            client.check_chunk(bad)
        except client.Fault:
            continue
        raise AssertionError(f"accepted {bad}")


def check_power_on_targets_are_the_present_position():
    limits = {"gripper": SimpleNamespace(range_min=2046, range_max=3461)}
    assert client.resting_goal({"gripper": 2500}, limits) == {"gripper": 2500}
    assert client.resting_goal({"gripper": 2045}, limits) == {"gripper": 2046}
    try:
        client.resting_goal({"gripper": 1000}, limits)
    except client.Fault:
        return
    raise AssertionError("accepted a joint far outside its range")


def check_power_on_order_on_lerobots_own_configure():
    """Torque must go on only after the targets were written; checked against the installed lerobot."""
    from contextlib import contextmanager

    from lerobot.robots.so_follower import SO101Follower, SO101FollowerConfig

    calls, goal = [], {}

    class Bus:
        motors = dict.fromkeys(client.JOINTS)
        calibration = {j: SimpleNamespace(range_min=0, range_max=4095) for j in client.JOINTS}

        def enable_torque(self, motors=None, num_retry=0):
            calls.append("torque on")

        def disable_torque(self, motors=None, num_retry=0):
            calls.append("torque off")

        @contextmanager
        def torque_disabled(self):
            self.disable_torque()
            try:
                yield
            finally:
                self.enable_torque()

        def configure_motors(self): ...
        def set_operating_mode(self, *_): ...

        def sync_read(self, name, **_):
            return dict(goal) if name == "Goal_Position" else dict.fromkeys(client.JOINTS, 2000)

        def write(self, name, motor, value, **_):
            calls.append(name)
            if name == "Goal_Position":
                goal[motor] = value

    arm = client.Arm.__new__(client.Arm)
    arm.robot = SO101Follower(SO101FollowerConfig(port="/dev/none", id="test", calibration_dir=Path(sys.argv[1])))
    arm.bus = arm.robot.bus = Bus()
    arm.powered = False
    arm.power_on()
    assert calls[0] == "torque off" and calls[-7:] == ["Goal_Position"] * 6 + ["torque on"], calls
    assert calls.count("torque on") == 1 and goal == dict.fromkeys(client.JOINTS, 2000) and arm.powered


class Table:
    """Cups disappear one by one while the arm works; ``policy`` moves away from rest until the table is empty."""

    def __init__(self, cups, every=8.0, hidden=0, broken=False):
        self.cups, self.every, self.hidden, self.broken = cups, every, hidden, broken
        self.clock, self.stop, self.arm, self.at_home_looks = Clock(), client.Stop(), FakeArm(), 0

    def left(self):
        return max(0, self.cups - int(self.clock.now / self.every))

    def look(self, _image):
        if self.broken and self.arm.powered:
            raise cup_watch.LookFailed("no answer")
        left = self.left()
        if self.hidden and np.allclose(self.arm.position, REST, atol=0.5) and self.arm.powered and not left:
            self.hidden -= 1  # seen only once the arm is out of the way
            return cup_watch.Look(1, 0)
        return cup_watch.Look(left, self.cups - left)

    def actions(self, observation):
        self.clock.now += 0.25
        away = REST + np.array([0, 40, -30, -40, -60, 60]) if self.left() else REST
        return observation["state"] + np.clip(away - observation["state"], -30, 30) * np.linspace(0.04, 1, 50)[:, None]

    def run(self, *argv):
        args = client.parse(["--move", *argv])
        return client.run(self.arm, lambda: SimpleNamespace(actions=self.actions), args, self.stop, look=self.look,
                          start_look=lambda work: work(), clock=self.clock, sleep=self.clock.sleep)


def said(function):
    import contextlib
    import io

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = function()
    return code, out.getvalue()


def check_it_works_until_the_table_is_clear_then_goes_home():
    table = Table(cups=3)
    code, out = said(table.run)
    assert code == 0 and "TABLE CLEAR" in out and "NOT CLEAR" not in out, out
    assert "ARM HOME" in out.splitlines(), out
    assert 24 <= table.clock.now < 60 and np.allclose(table.arm.position, REST) and table.arm.released


def check_a_cup_found_in_the_final_check_makes_it_carry_on():
    code, out = said(Table(cups=2, hidden=1).run)
    assert code == 0 and "carrying on" in out and out.rstrip().splitlines()[-2] == "TABLE CLEAR", out


def check_it_gives_up_at_the_time_limit():
    table = Table(cups=99)
    code, out = said(lambda: table.run("--max-duration", "30"))
    assert code == 0 and "TABLE NOT CLEAR" in out and np.allclose(table.arm.position, REST) and table.arm.released, out


def check_a_blind_camera_is_never_a_clear_table():
    code, out = said(lambda: Table(cups=1, broken=True).run("--max-duration", "30"))
    assert code == 0 and "TABLE NOT CLEAR" in out, out


def check_an_already_clear_table_moves_nothing():
    table = Table(cups=0)
    code, out = said(table.run)
    assert code == 0 and "TABLE CLEAR" in out and not table.arm.powered and not table.arm.commands
    assert "never switched on" in out and "dry run" not in out, out


def check_it_does_not_leave_with_a_cup_in_the_gripper():
    away = REST + np.array([40, 40, 0, 0, 0, 0])
    assert not client.may_go_home(np.r_[away[:5], 40.0], REST, 60)
    assert not client.may_go_home(np.r_[away[:5], 70.0], REST, 2)
    assert client.may_go_home(np.r_[away[:5], 70.0], REST, 12)
    assert client.may_go_home(np.r_[REST[:5] + 10, 40.0], REST, 0)


def check_boxes_are_sorted_into_table_and_tray():
    def box(left, top, right, bottom):  # pixels, as measured on real pictures
        return left / 1280, top / 720, right / 1280, bottom / 720
    assert cup_watch.in_tray(box(696, 161, 846, 357)) and cup_watch.in_tray(box(748, 285, 922, 483))
    for cup in ((337, 288, 519, 400), (444, 135, 578, 310), (295, 38, 444, 231), (387, 111, 537, 313)):
        assert not cup_watch.in_tray(box(*cup))
    assert cup_watch.parse_boxes("```json\n[]\n```") == []
    assert len(cup_watch.parse_boxes('[{"box_2d": [0, 10, 500, 400], "label": "cup"}]')) == 1
    for bad in ("", "There are no cups", '[{"label": "cup"}]', '[{"box_2d": [1, 2, 3]}]', '[{"box_2d": [0, 0, 2000, 9]}]'):
        try:
            cup_watch.parse_boxes(bad)
        except cup_watch.LookFailed:
            continue
        raise AssertionError(f"accepted {bad!r}")


def check_an_arm_that_does_not_get_home_is_reported():
    table = Table(cups=1)
    command = table.arm.command

    def stuck(target):
        command(target)
        table.arm.position[1] = REST[1] + 25  # held up by something

    table.arm.command = stuck
    code, out = said(lambda: table.run("--max-duration", "40"))
    assert "ARM NOT HOME: shoulder_lift is 25 degrees away" in out and "ARM HOME" not in out.splitlines(), out


def check_a_cup_seen_only_in_an_enlarged_view_counts():
    detector, asked = cup_watch.CupDetector("none"), []
    picture = np.random.default_rng(0).integers(0, 255, (720, 1280, 3), dtype=np.uint8)
    lying = [(337 / 1280, 288 / 720, 519 / 1280, 400 / 720)]
    tray = [(696 / 1280, 161 / 720, 846 / 1280, 357 / 720)]

    def boxes(_rgb, view):
        asked.append(view)
        return {0: tray, 310: lying, 570: []}[view[0]]

    detector.boxes = boxes
    look = detector(picture)
    assert not look.clear and (look.table, look.tray) == (1, 1) and len(asked) == 2
    detector.boxes = lambda _rgb, view: tray if view[0] == 0 else []
    assert detector(picture).clear
    for bad in (np.zeros((720, 1280, 3), dtype=np.uint8), picture[:480, :640]):
        try:
            detector(bad)
        except cup_watch.LookFailed:
            continue
        raise AssertionError("accepted an unusable picture")


if __name__ == "__main__":
    for name, check in list(globals().items()):
        if name.startswith("check_"):
            check()
            print("ok", name)
