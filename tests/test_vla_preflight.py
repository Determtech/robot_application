"""The VLA configuration for the left SO-101 arm: what preflight accepts and refuses. No hardware, no model."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from robot_app.adapters.vla import LerobotRolloutAdapter, OpenpiClientAdapter
from robot_app.config import LerobotRolloutConfig, OpenpiClientConfig, load_config

ROOT = Path(__file__).resolve().parents[1]


def checkpoint(folder: Path, tokenizer: str) -> Path:
    folder.mkdir()
    (folder / "policy_preprocessor.json").write_text(
        json.dumps({"steps": [{"config": {"tokenizer_name": tokenizer}}]})
    )
    return folder


def test_a_tokenizer_shipped_with_the_checkpoint_is_accepted(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "empty"))
    policy = checkpoint(tmp_path / "policy", "tokenizer")
    assert LerobotRolloutAdapter._tokenizer_problems(policy)  # named but not there
    (policy / "tokenizer").mkdir()
    assert LerobotRolloutAdapter._tokenizer_problems(policy) == []


def test_a_missing_arm_calibration_is_reported(tmp_path):
    config = LerobotRolloutConfig(
        robot_args=["--robot.type=so101_follower", "--robot.id=left", f"--robot.calibration_dir={tmp_path}"]
    )
    adapter = LerobotRolloutAdapter(config, tmp_path)
    assert "calibration file not found" in adapter._calibration_problems()[0]
    (tmp_path / "left.json").write_text("{}")
    assert adapter._calibration_problems() == []


def test_physical_vla_config_uses_the_left_arm_not_the_wheel_board():
    config = load_config(ROOT / "config" / "physical_vla.yaml")
    assert config.vla_moves_robot and config.adjustment_moves_robot
    args = config.vla.lerobot_rollout.robot_args
    assert "--robot.type=so101_follower" in args
    assert any(a.startswith("--robot.max_relative_target=") for a in args)
    port = next(a.split("=", 1)[1] for a in args if a.startswith("--robot.port="))
    assert port != config.back_off.wheels.port
    assert LerobotRolloutAdapter(config.vla.lerobot_rollout, ROOT)._calibration_problems() == []


def test_openpi_resize_step_matches_the_geometry_openpi_uses():
    python = Path("/home/hche984/determ/XLeRobot/.venv/bin/python")
    code = (
        "import torch; from lerobot_policy_openpi_resize import OpenpiImageResizeStep as S\n"
        "x=torch.ones(1,3,720,1280); o=S().observation({'observation.images.a': x, 'observation.state': torch.ones(6)})\n"
        "y=o['observation.images.a']; assert y.shape==(1,3,224,224)\n"
        "assert y[0,:,:49].max()==0 and y[0,:,49:175].min()==1 and y[0,:,175:].max()==0\n"
        "fine=torch.zeros(3,480,640); fine[...,::2]=1\n"  # one-pixel stripes average out only when antialiased
        "z=S()._resize(fine)[:,60:160,20:200]; assert (z-0.5).abs().max()<0.2\n"
    )
    if not python.is_file() or subprocess.run([str(python), "-c", "import lerobot_policy_openpi_resize"],
                                              capture_output=True).returncode:
        pytest.skip("lerobot_policy_openpi_resize is not installed in the XLeRobot environment")
    done = subprocess.run([str(python), "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def openpi_run(tmp_path, body):
    script = tmp_path / "client.py"
    script.write_text(body)
    config = OpenpiClientConfig(python=sys.executable, script=str(script), workdir=str(tmp_path), duration_s=2)
    return OpenpiClientAdapter(config, tmp_path).run("task_t", "grab the cups")


def test_openpi_client_results_map_like_a_rollout(tmp_path):
    done = openpi_run(tmp_path, "import sys; assert '--move' in sys.argv and '--task=grab the cups' in sys.argv\n"
                                "print('Duration limit reached'); print('Rollout finished, arm released')")
    assert done.completed and done.stopped is True
    fault = openpi_run(tmp_path, "print('Rollout ended by a terminal fault: x'); raise SystemExit(1)")
    assert not fault.completed and fault.stopped is True
    unreleased = openpi_run(tmp_path, "print('ARM NOT CONFIRMED RELEASED'); raise SystemExit(3)")
    assert not unreleased.completed and unreleased.stopped is None


def test_openpi_client_reports_whether_the_table_is_clear(tmp_path):
    clear = openpi_run(tmp_path, "import sys; assert '--max-duration=2' in sys.argv\n"
                                 "print('ARM HOME'); print('TABLE CLEAR'); print('Rollout finished, arm released')")
    assert clear.completed and clear.stopped is True and clear.cleared is True and clear.arm_home is True
    away = openpi_run(tmp_path, "print('ARM NOT HOME: elbow_flex is 30 degrees away'); print('TABLE CLEAR'); "
                                "print('Rollout finished, arm released')")
    assert away.completed and away.cleared is True and away.arm_home is False and "elbow_flex" in away.reason
    cups = openpi_run(tmp_path, "print('TABLE NOT CLEAR'); print('Rollout finished, arm released')")
    assert not cups.completed and cups.stopped is True and "still on the table" in cups.reason
    assert cups.cleared is False


def test_openpi_preflight_needs_the_policy_server(tmp_path):
    config = OpenpiClientConfig(python=sys.executable, script=__file__, calibration=__file__, port=1)
    assert any("no openpi policy server" in p for p in OpenpiClientAdapter(config, tmp_path).preflight())


def test_openpi_preflight_reports_a_camera_or_arm_that_does_not_open(tmp_path):
    def problems(body):
        script = tmp_path / "client.py"
        script.write_text(body)
        config = OpenpiClientConfig(python=sys.executable, script=str(script))
        return OpenpiClientAdapter(config, tmp_path)._hardware_problems()

    assert problems("import sys; assert '--check' in sys.argv and '--move' not in sys.argv") == []
    found = problems("print('CHECK FAILED: no camera'); raise SystemExit(1)")
    assert found == ["left arm or cameras: CHECK FAILED: no camera"]


def test_the_head_camera_is_the_colour_stream_whatever_its_number(tmp_path):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        from head_camera import head_camera
    finally:
        sys.path.pop(0)
    usb = tmp_path / "usb"
    usb.mkdir()
    (usb / "serial").write_text("CL1\n")
    for node, interface, index in (("video0", "02", "0"), ("video1", "00", "1"), ("video2", "00", "0")):
        (usb / interface).mkdir(exist_ok=True)
        (usb / interface / "bInterfaceNumber").write_text(interface + "\n")
        (tmp_path / "class" / node).mkdir(parents=True)
        (tmp_path / "class" / node / "index").write_text(index + "\n")
        (tmp_path / "class" / node / "device").symlink_to(usb / interface)
    assert head_camera("CL1", tmp_path / "class") == "/dev/video2"
    with pytest.raises(RuntimeError, match="not found"):
        head_camera("CL2", tmp_path / "class")
