"""The VLA configuration for the left SO-101 arm: what preflight accepts and refuses. No hardware, no model."""

import json
from pathlib import Path

from robot_app.adapters.vla import LerobotRolloutAdapter
from robot_app.config import LerobotRolloutConfig, load_config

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
