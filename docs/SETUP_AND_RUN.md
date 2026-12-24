# Setting up and running the robot application

This guide covers installing every part of the XLeRobot cup-clearing system and running it, from an all-mock
test on a laptop to a supervised run on the real robot. To learn how the stages fit together, see
[CUP_CLEARING_PIPELINE.md](CUP_CLEARING_PIPELINE.md).

> **Safety first.** The default configuration moves nothing. Anything that moves the robot needs
> `safety.allow_real_motion: true` in the config file **and** `--confirm-real-motion` on the command line. Run on
> the robot only with someone beside it, hand on the base power cutoff.

## 1. What runs where

| Machine | What runs there |
| --- | --- |
| **DGX** (`192.168.150.220`) | robot-app, Ollama (`qwen3:8b`), room-map (dashboard and VLN API on port 8000), the base bridge. The robot's USB devices (wheel serial port, camera) are plugged in here |
| **Workstation** (`192.168.150.159`) | Camera feed server and external tracker (the 6 room cameras). room-map's LIVE source is `http://192.168.150.159:9000` |

Workstation scripts (such as those in `~/Desktop/RoomMap`) belong on the workstation. Do not run them on the DGX.

## 2. Repositories

| Repository | Path on the DGX | Branch | Remote |
| --- | --- | --- | --- |
| robot_application | `~/determ/robot_application` | `robot-application` | `github.com/haochen1050/robot_application` |
| room-map (navigation) | `~/determ/room-map-v1.0.0` | `feature/robot-app-integration` | `github.com/lali995/room-map` |
| XLeRobot (alignment, lerobot env) | `~/determ/XLeRobot` | — | `github.com/haochen1050/XLeRobot` |

The room-map folder keeps the name `v1.0.0` because its launchers refer to it. The code is v1.1.0 plus the
integration branch.

## 3. One-time setup

### 3.1 robot_application

Needs Python 3.12 and [`uv`](https://github.com/astral-sh/uv).

```bash
cd ~/determ
git clone -b robot-application https://github.com/haochen1050/robot_application.git
cd robot_application
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/python -m pytest -m "not ollama"        # should pass with no hardware
```

### 3.2 Ollama and the parsing model

```bash
systemctl is-active ollama || sudo systemctl start ollama
ollama pull qwen3:8b
```

The application calls `http://localhost:11434`. It never starts or stops Ollama.

### 3.3 room-map (navigation)

```bash
cd ~/determ/room-map-v1.0.0
git fetch origin
git checkout feature/robot-app-integration
```

Install room-map and its `.venv` the way its own documentation describes (VLN v1.1.0 User Guide and DGX
Deployment). The integration branch adds what the application needs:

- `/base/release` and `/base/acquire` (wheel-port handover);
- `tracking_live`, `bridge_connected` and `base_port_held` in `/health`;
- a final status that reports only a real arrival as `SUCCEEDED`;
- the final-turn hold (`face_hold_radius`);
- the `match_heading` option for `SAVED_START`.

In the dashboard (`http://192.168.150.220:8000`), check that the regions `coffee_table` and `computer_table`
exist. The application uses these ids as its table names.

### 3.4 XLeRobot environment (alignment, back-off, VLA)

The alignment script, `scripts/back_off.py` and `lerobot-rollout` all run with the XLeRobot Python,
`~/determ/XLeRobot/.venv/bin/python`.

```bash
cd ~/determ/XLeRobot
PY=.venv/bin/python
uv pip install --python $PY "lerobot[dataset,pi,feetech]==0.7.0" pyzmq
uv pip install --python $PY -e software/plugins/lerobot_robot_xlerobot
uv pip install --python $PY --no-deps -e ~/determ/robot_application/plugins/lerobot_robot_xlerobot_nohead
```

### 3.5 Table alignment calibration (on the robot, once per camera mount)

Run these from `~/determ/robot_application/table_alignment` with the XLeRobot Python. Calibration and the taught
target are saved to `outputs/table_alignment/` in that folder and kept in git, so a fresh clone already has this
robot's calibration. The full procedure is in that folder's `README.md`. The alignment library is
`plugins/xlerobot_table_alignment`; the scripts import it from there, so it needs no install.
On this robot the camera is fixed, so add `--no-head` wherever the README allows it.

1. **Wheel directions:** `python wheels.py --pulse-test`, then `python wheels.py`. W must go forward, A left, and Q
   counter-clockwise. Stop if any of them is wrong.
2. **Camera intrinsics** for the camera in use (`realsense-intrinsics`, or `orbbec-intrinsics` with `--camera`,
   `--size` and `--fourcc`).
3. **Extrinsics:** lay the tag flat on the floor, then run `calibrate-extrinsics --tag-x <m> --tag-y <m> --no-head`.
4. **Tag cube on the table:** use `watch --tag-mount cube --tag-edge-offset 0.3` and move the robot by hand to check
   the errors change the right way.
5. **Teach:** park the robot exactly where it should stop, then run
   `teach --tag-mount cube --tag-edge-offset 0.3 --no-head`.

Redo steps 3 and 5 if the camera is moved. The options used here must match the table's `adjustment_args` in
the config (`--tag-mount cube --tag-edge-offset 0.3 --no-orbit`).

### 3.6 Device paths

The configs use stable paths:

- **Wheels:** `/dev/serial/by-id/usb-1a86_USB_Single_Serial_5B14114980-if00`. It shows up as `/dev/ttyACMn`, and the
  number can change between boots.
- **Head camera (alignment and arm client):** found by its serial number, `CL876410046`, and its colour interface
  (`src/robot_app/cameras.py`), just before it is used. It keeps working after a restart and when the camera is
  plugged into another USB port. Fixed paths did not: `/dev/videoN` numbers change between boots (on 2026-12-17
  `/dev/video0` was the left-wrist camera, so the alignment turned full circles without seeing the tag), by-id
  can lead to the infrared stream, and by-path changes with the USB port. Set by
  `adjustment.align_to_table.camera_serial`; `camera_name: Femto Bolt` refuses any other camera before the robot
  leaves for the table. A new head camera needs its serial number there and in `robot_app/cameras.py` (`HEAD_CAMERA_SERIAL`).

If the hardware changes, update `adjustment.align_to_table.args` and `back_off.wheels.port` in the config.

### 3.7 External tracking (workstation)

The camera feed server reads the 6-camera group from the Flowbit server and serves frames and the point cloud
on `http://192.168.150.159:9000`. In the room-map dashboard:

- set LIVE to that address;
- enable TRACKING (External);
- check that the robot's position **and heading** match the real robot.

A tracker whose up axis does not match the robot's makes the robot rotate endlessly.

## 4. Every session: start the services

```bash
systemctl is-active ollama || sudo systemctl start ollama
cd ~/determ/room-map-v1.0.0
./start_roommap.sh            # restarts room-map if running; never while a task runs
./start_bridge.sh             # second terminal, leave open (not for the bench alignment test, 5.4)
```

Open the dashboard at `http://192.168.150.220:8000` and leave **ARM off** until a physical run.

Then check the application's view:

```bash
cd ~/determ/robot_application
.venv/bin/robot-app --config <config> doctor
```

`doctor` checks the configuration, Ollama, navigation (`GET /health` and `GET /regions` only), the scripts, the
Python environments and the wheel port. Every line should be `[ok]`, or `[--]` with an explanation, before a run.

## 5. Running, step by step

Work up this ladder. Each step adds one real part.

### 5.1 Everything mock (no robot, no room-map)

```bash
.venv/bin/robot-app run "Pick up all cups at table B"
.venv/bin/robot-app run "Go to table A"
.venv/bin/robot-app parse "Pick up all mugs at table A"     # parse only
.venv/bin/robot-app shell                                   # one command per line
```

### 5.2 Simulated navigation (`config/vln_sim.yaml`)

room-map drives its virtual robot. The real base does not move. Set ARM **off**, and turn TRACKING and LIVE **off**:
- with tracking live, a simulation goal ends at once as `UNKNOWN_END`;
- with LIVE on, the return can fail with `NO_PATH`.

```bash
.venv/bin/robot-app --config config/vln_sim.yaml doctor
.venv/bin/robot-app --config config/vln_sim.yaml -v run "Pick up all cups at the coffee table"
```

### 5.3 Simulated navigation with the wheel-port handover (`config/vln_sim_handover.yaml`)

As 5.2, with the bridge running. The real port is freed and taken back, and the back-off is mock. Expected stages
are `NAVIGATE_TO_TABLE`, `RELEASE_BASE`, the table stages, `BACK_OFF` (simulated), `ACQUIRE_BASE` and
`RETURN_TO_START`.

```bash
.venv/bin/robot-app --config config/vln_sim_handover.yaml doctor     # base handover must be [ok]
.venv/bin/robot-app --config config/vln_sim_handover.yaml -v run "Pick up all cups at the coffee table"
```

If the virtual robot gets stuck switching between PLANNING and MOVING, reset the map, or restart room-map, which
puts it back at its start.

### 5.4 Real alignment only, robot placed by hand (`config/adjust_bench.yaml`) — moves the base

Stop the bridge first (`./stop_bridge.sh`), because it holds the wheel port. Put the robot in front of the table and
the tag cube on the table.

```bash
.venv/bin/robot-app --config config/adjust_bench.yaml doctor
.venv/bin/robot-app --config config/adjust_bench.yaml --confirm-real-motion -v run "Pick up all cups at table B"
```

### 5.5 Physical navigation (`config/physical_nav.yaml`) — moves the base

You need:
- the bridge running;
- tracking live and correct;
- low speeds in ROBOT > TUNING (about 0.04 m/s, 14°/s);
- one short goal from the dashboard first;
- the area clear;
- **ARM on**.

```bash
.venv/bin/robot-app --config config/physical_nav.yaml doctor        # all [ok] only with ARM on
.venv/bin/robot-app --config config/physical_nav.yaml --confirm-real-motion -v run "Go to the coffee table"
```

### 5.6 Full pipeline on the robot (`config/physical_adjust.yaml`) — moves the base

Everything from 5.5, plus:
- the tag cube on the table, its centre 0.3 m in from the front edge, a face toward the approach side;
- clear floor in front of the table: the alignment may turn in place up to 360° to find the cube (it does not
  circle the table, `--no-orbit`);
- room behind the robot for the 0.15 m back-off.

```bash
.venv/bin/robot-app --config config/physical_adjust.yaml doctor
.venv/bin/robot-app --config config/physical_adjust.yaml --confirm-real-motion -v \
    run "Pick up all cups at the coffee table"
```

What happens:
1. The robot drives to the table and saves its start pose.
2. room-map frees the wheel port.
3. The alignment reaches `BASE_READY`.
4. The VLA runs as a mock.
5. You answer two questions: are the cups cleared, and is it safe to reverse and drive?
6. The base reverses 0.15 m.
7. room-map takes the port back and drives the robot to the start.

The first full run took 4 min 20 s.

### 5.7 Full pipeline with cup picking (`config/physical_vla.yaml`) — moves the base and the left arm

Everything from 5.6. The cups must be within reach of the left arm, and the arm's path clear.

Terminal 1, the policy server. Leave it running and wait for `READY`:

```bash
JAX_PLATFORMS=cuda XLA_PYTHON_CLIENT_PREALLOCATE=false \
.venv-openpi/bin/python scripts/serve_openpi.py --port=8001 \
    --default-prompt="Grab all the cups on the table then put them into the box" \
    policy:checkpoint --policy.config=pi05_so101_tableclean --policy.dir=models/coffee_run_29999/29999
```

Terminal 2:

```bash
.venv/bin/robot-app --config config/physical_vla.yaml doctor
.venv/bin/robot-app --config config/physical_vla.yaml --confirm-real-motion -v \
    run "Pick up all cups at the coffee table"
```

The task stops at `CHECK_VLA`, before the base moves, when the policy server or the vision model is missing. At the
table the arm works until the head camera shows no cup on it, for at most 5 minutes, goes back to its start pose and
is released. If cups remain, the robot stays at the table.

**Nobody is asked before the robot drives away.** When the camera shows a clear table and the arm is measured back in
its start pose, the base reverses 0.25 m and drives to the start. Keep the space behind the robot clear. To be asked
again, set both `verification` entries to `operator`.

### Commands the parser accepts

- Only "pick up all <object> at <table>" is accepted. "Pick up the cup" means quantity one and is refused.
- Objects: cup, cups, mug, mugs.
- Tables:
  - the VLN configs: coffee table, computer table;
  - the mock and bench configs: table A, table B.
- Navigation only: "Go to the coffee table".
- No LLM: `run --json '{"intent":"pick_up_all","table_id":"coffee_table","object":"cup"}'`.

## 6. Stopping and shutting down

- **During a run:** press Ctrl-C in robot-app first. It cancels the navigation leg, or sends SIGTERM to the
  alignment or back-off script, which stops the base. Then use the dashboard STOP or the power cutoff if needed.
  Don't use the dashboard STOP while robot-app is waiting on a leg, unless you have to.
- **Motion block:** if a stop could not be confirmed, robot-app refuses new tasks. Check the robot, then run
  `.venv/bin/robot-app clear-motion-block`.
- **Wheel port left released:** if the report says `WHEEL PORT: still released`, room-map cannot drive until
  the port is taken back. Restart the bridge.
- **Shutdown order:** STOP and ARM off, then `./stop_bridge.sh`, then `./stop_roommap.sh`. Don't run
  `start_teleop.sh` together with the bridge or an alignment, because all three open the wheel port.

## 7. Settings you may want to change

| Setting | File | Effect |
| --- | --- | --- |
| `navigation.return_match_heading` | physical configs | `false`: stop at the start spot without the final turn |
| `back_off.distance_m`, `back_off.wheels.speed_mps` | `physical_adjust.yaml` | Reverse distance (≤ 0.30 m) and speed (≤ 0.08 m/s) |
| `adjustment.align_to_table.dry_run` | adjust configs | `true`: measure only, the base does not move during alignment |
| `tables.<id>.adjustment_args` | all configs | Per-table tag and table-shape options. They must match `teach` |
| `navigation.execution_timeout_s` | VLN configs | Deadline per navigation leg (600 s at low speed) |
| `recovery.return_after_manipulation_failure` | all configs | Return home after a failure at the table, once the operator confirms |
| `vla.adapter` | all configs | `mock`, except `config/physical_vla.yaml`: `openpi_client`. Start `scripts/serve_openpi.py` first (port 8001) and dry-run `scripts/openpi_arm_client.py`. `lerobot_rollout` runs the converted PyTorch checkpoint instead (`scripts/build_vla_checkpoint.py`, `scripts/vla_dry_check.py`) |

## 8. Logs and tests

| Path | Content |
| --- | --- |
| `logs/tasks/<task_id>.jsonl` | Every event of one task |
| `logs/subprocess/<task_id>_adjustment.log`, `_back_off.log`, `_vla.log` | Script output |
| `runtime/motion_block.json` | The motion block, when set |
| `runtime/task.lock` | One-task-at-a-time lock |

```bash
.venv/bin/python -m pytest                     # 137 tests, about 45 s, no hardware
.venv/bin/python -m pytest -m "not ollama"     # without the real Ollama call
```

No test contacts the deployed navigation service or moves hardware.

## 9. Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Command refused at `VALIDATE` | Not "pick up all …", or the table is unknown in this config | Use "Pick up all cups at the coffee table" |
| Refused at `CHECK_NAVIGATION`, mode mismatch | ARM is not set to match the config | ARM on for the physical configs, off for the sim configs |
| `tracking_live` or `base_port_held` false | Tracking off or the bridge not running | Enable TRACKING, then run `start_bridge.sh` |
| Sim goal ends `UNKNOWN_END` | Tracking live during a simulation run | Turn TRACKING off |
| Sim return fails `NO_PATH` | LIVE on during a simulation run | Turn LIVE off |
| Virtual robot stuck PLANNING / MOVING | Simulator replanning near obstacles | Reset the map, or restart room-map |
| Robot rotates endlessly on a physical leg | The tracker's up axis doesn't match the robot's | Fix the tracking settings, then check the dashboard heading |
| Robot cycles near the start | Old room-map without `face_hold_radius` | Update to `feature/robot-app-integration`, or set `return_match_heading: false` |
| Alignment refused: wheel port busy | The bridge or teleop holds the port | `base_handover: true` with physical navigation, or stop the bridge for bench runs |
| Alignment fails to find the tag | Cube not visible or wrong options | Check the cube's placement, and that `adjustment_args` match `teach` |
| `doctor` VLA problems (401 on tokenizer) | Gated `google/paligemma-3b-pt-224` | Hugging Face access and `hf auth login`. Only needed for the real VLA |
| New tasks refused: motion block | A stop could not be confirmed | Check the robot, then `robot-app clear-motion-block` |
