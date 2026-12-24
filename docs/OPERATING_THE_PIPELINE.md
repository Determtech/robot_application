# Operating the cup-clearing pipeline

How to run the whole pipeline on the robot from start to finish. It covers starting the services, checking them,
running a task, watching it, stopping it, recovering from a failure and shutting down. It is written for
`config/physical_vla.yaml`: real navigation, real alignment, real cup picking with the left arm, and no questions
asked before the robot drives home.

To install the software for the first time, see [SETUP_AND_RUN.md](SETUP_AND_RUN.md). For how the stages work
inside, see [CUP_CLEARING_PIPELINE.md](CUP_CLEARING_PIPELINE.md).

> **This configuration moves the base and the left arm, and it reverses and drives home without asking anyone.**
> Someone stays beside the robot for the whole run, with a hand near the power cutoff. Nothing checks the space
> behind the robot before it reverses 0.25 m.

## 1. What happens in one run

| # | Stage | What it does | If it fails |
| --- | --- | --- | --- |
| 1 | `PARSE_COMMAND`, `VALIDATE_COMMAND` | `qwen3:8b` turns the sentence into a task. Only "pick up all cups at <table>" is accepted | Nothing moves |
| 2 | `START_TASK` | Reserves the robot (one task at a time) | Nothing moves |
| 3 | `CHECK_NAVIGATION` | `GET /health`: room-map is ready, in physical mode, with tracking live and the bridge holding the wheel port | Nothing moves |
| 4 | `CHECK_VLA` | Policy server on port 8001 answers; arm, head camera and wrist camera open (read only); `gemma4:26b` is in Ollama; the alignment camera is found by its serial number and is the Femto Bolt; only one room-map base bridge runs | Nothing moves |
| 5 | `NAVIGATE_TO_TABLE` | room-map drives to the coffee table and saves the start pose | Base stopped where it is |
| 6 | `RELEASE_BASE` | room-map frees the wheel port | Robot stays at the table |
| 7 | `ADJUST_POSE`, `CONFIRM_MANIPULATION_READY` | `align_to_table.py` lines the base up to the tag cube, then exits | Robot stays at the table |
| 8 | `VLA_PICK` | pi0.5 moves the cups into the tray with the left arm, until the head camera sees no cup on the table (at most 5 min). The arm then goes back to where it started and is released | Robot stays at the table |
| 9 | `VERIFY_CLEARED` | Camera check: no cup on the table, three looks in a row with the arm out of the way | Robot stays at the table |
| 10 | `PREPARE_FOR_TRAVEL` | Arm check: measured within 10° of its start position | Robot stays at the table |
| 11 | `BACK_OFF` | The base reverses 0.25 m straight back (5 s at 0.05 m/s), then the stop is checked | Motion block if the stop is not confirmed |
| 12 | `ACQUIRE_BASE` | room-map takes the wheel port back | Robot stays where it is |
| 13 | `RETURN_TO_START` | room-map drives back to the saved start pose and turns to the start heading | Base stopped where it is |

The task succeeds only when the robot is back at the start, stopped, with control released.

## 2. Before the session

### 2.1 The room

- Robot at its start spot, cups on the coffee table within reach of the left arm, the tray empty.
- Tag cube on the coffee table: centre 0.26 m in from the front edge, tag 2 facing the approach side (faces
  `front=2, left=3, right=1, back=0`; the top tag 5 is not used). Put it where it was when the target was taught.
- Clear floor in front of the table (the alignment may turn in place up to 360°).
- About 0.25 m clear behind the robot's position at the table.
- Nothing in the left arm's path.

### 2.2 Services (DGX)

```bash
systemctl is-active ollama || sudo systemctl start ollama
cd ~/determ/room-map-v1.0.0
./start_roommap.sh            # never while a task runs
./start_bridge.sh             # its own terminal, leave it open. Once only: check with  pgrep -af base_bridge
```

Start the bridge only once. A second bridge keeps the wheel port after room-map frees it, and the alignment then
cannot start (see section 6). `doctor` flags two bridges, and `CHECK_VLA` refuses the run before the base moves.

In the dashboard (`http://192.168.150.220:8000`): TRACKING enabled (External), the robot's position and heading
match the real robot, then **ARM on**.

On the workstation: the camera feed server and the external tracker are running.

### 2.3 The policy server

In its own terminal, left open. Wait for `READY`:

```bash
cd ~/determ/robot_application
JAX_PLATFORMS=cuda XLA_PYTHON_CLIENT_PREALLOCATE=false \
.venv-openpi/bin/python scripts/serve_openpi.py --port=8001 \
    --default-prompt="Grab all the cups on the table then put them into the box" \
    policy:checkpoint --policy.config=pi05_so101_tableclean --policy.dir=models/coffee_run_29999/29999
```

Port 8000 is room-map; the policy server must use 8001. One server can serve many tasks; leave it running between
runs.

## 3. Check before every run

All from `~/determ/robot_application`. None of these moves anything.

```bash
.venv/bin/robot-app --config config/physical_vla.yaml status     # motion block must be "not set"
.venv/bin/robot-app --config config/physical_vla.yaml doctor     # every line [ok], or [--] with a reason
```

If you want to check the arm and cameras on their own:

```bash
~/determ/XLeRobot/.venv/bin/python scripts/openpi_arm_client.py --check          # opens and reads, writes nothing
~/determ/XLeRobot/.venv/bin/python scripts/openpi_arm_client.py --duration 3     # dry run: predictions, no motion
```

`--check` should end with `CHECK OK: arm at [...], cam_head 1280x720, ...`. The dry run should end with
`ARM HOME` and `Rollout finished (dry run, nothing was written to the motors)`.

## 4. Run

```bash
.venv/bin/robot-app --config config/physical_vla.yaml --confirm-real-motion -v \
    run "Pick up all cups at the coffee table"
```

A complete run takes about 8 minutes (7 min 46 s to 9 min 18 s on 2026-12-17): about 3 minutes to the table,
10 to 50 s of alignment, about 2 minutes of cup picking and checks, 6 s of back-off and about 3 minutes back.

What to watch for:

- The arm should start moving within a few seconds of `VLA_PICK`. Each cup takes about 30 to 50 s.
- The arm log shows `cups: N on the table, M in the tray` as it works, then `TABLE CLEAR` and `ARM HOME`.
- After `VERIFY_CLEARED` and `PREPARE_FOR_TRAVEL` the base reverses at once. Nobody is asked.

To be asked before the robot drives away (for example for the first runs in a new room), set both
`verification` entries in `config/physical_vla.yaml` to `operator`.

## 5. Stopping

In this order, as far as you need to go:

1. **Ctrl-C in the robot-app terminal.** It stops whatever runs now: it cancels the navigation leg, or stops the
   alignment, the arm or the back-off. During the cup picking the arm goes back to its start position and is
   released.
2. **Dashboard STOP**, for the base.
3. **Power cutoff.**

Prefer Ctrl-C while robot-app is waiting on a navigation leg; the dashboard STOP alone can leave robot-app
unsure whether the base stopped.

## 6. After a failure

Read the report at the end of the run: the failed stage and the reason. Then:

| Failed at | Where the robot is | What to do |
| --- | --- | --- |
| `PARSE_COMMAND`, `VALIDATE_COMMAND` | Not moved | Use "Pick up all cups at the coffee table" |
| `CHECK_NAVIGATION` | Not moved | Usually tracking off, ARM off, or `base_port_held: false`. For the last, start the bridge, or have it take the port back: `curl -X POST http://localhost:8000/api/v1/base/acquire` |
| `CHECK_VLA` | Not moved | Start the policy server (2.3) and wait for `READY`; check `--check` (section 3); `ollama pull gemma4:26b` if the vision model is missing. "camera with serial number ... not found": plug in the head camera. "2 room-map base bridges are running": `./stop_bridge.sh`, then `./start_bridge.sh` once |
| `NAVIGATE_TO_TABLE` | Stopped on the way | Check why in the dashboard, put the robot back at the start, run again |
| `ADJUST_POSE` | At the table, wheel port released | Check the tag cube is visible and placed as in 2.1. "wheel port ... is in use by another program": two bridges are running; `./stop_bridge.sh`, `./start_bridge.sh` once, then have room-map take the port back (below) |
| `VLA_PICK` | At the table, arm released | Look at `logs/subprocess/<task_id>_vla.log` |
| `VERIFY_CLEARED` | At the table, arm released | Cups are left (`TABLE NOT CLEAR` after 5 min). Move them by hand or run again |
| `PREPARE_FOR_TRAVEL` | At the table, arm released | The arm did not get back to its start position (`ARM NOT HOME` in the arm log). Move it back by hand |
| `BACK_OFF`, `ACQUIRE_BASE`, `RETURN_TO_START` | Between the table and the start | Check the robot, drive or carry it back to the start |

After any failure at the table, the report may say `WHEEL PORT: still released`: room-map cannot drive until it
takes the port back. Do it yourself with `curl -X POST http://localhost:8000/api/v1/base/acquire`, or restart the
bridge.

The robot does not drive home by itself after a failure at the table
(`recovery.return_after_manipulation_failure: false`).

### Motion block

When a stop could not be confirmed, robot-app refuses new tasks. `status` shows the reason. Check that the robot
is stopped and safe, then:

```bash
.venv/bin/robot-app --config config/physical_vla.yaml clear-motion-block
```

### Alignment problems

| Symptom | Cause | What to do |
| --- | --- | --- |
| Wheel port in use by another program | Two room-map bridges are running (2026-12-23) | `./stop_bridge.sh` stops them all; start one bridge |
| The robot keeps turning to search although the cube is in view | It is looking through the wrong camera, e.g. the wrist camera after a restart | robot-app now finds the head camera by serial number. Check with `doctor`: the alignment line must be `[ok]` |
| "perception lost: saw [5]" and a retry | The front tag left the view while driving close | Usually fixed by the automatic retry. If it repeats, check the cube is placed as when taught |
| Final pose off by several centimetres | The cube was moved, or the target was taught with other tag settings | Put the cube back, or teach again (section 7) |

## 7. Teaching the table pose again

Needed after the cube, the table or the head camera has moved. The alignment code, the calibration and the taught
target are in this repository (`table_alignment/`). Park the robot by hand at the pose it should reach, with the
cube placed as in 2.1 and the bridge stopped or released. Teaching reads the camera only; nothing moves.

```bash
cd ~/determ/robot_application/table_alignment
CAM=$(cd .. && .venv/bin/python -c "import sys; sys.path.insert(0, 'src'); from robot_app.cameras import video_device; print(video_device('CL876410046'))")
cp outputs/table_alignment/table_target.json outputs/table_alignment/table_target_$(date +%F).json   # backup
~/determ/XLeRobot/.venv/bin/python table_perception.py --camera $CAM --size 1280x720 --fourcc MJPG \
    teach --no-head --tag-mount cube --tag-edge-offset 0.26 --cube-faces front=2,left=3,right=1,back=0 \
    --target outputs/table_alignment/table_target.json --frames 30
```

The tag arguments must match the table's `adjustment_args` in the config. The teach should not warn about the
margin (tag corners at least 120 px from the image edge). Last taught 2026-12-23: distance 1.9 cm, lateral
+5.8 cm, heading −3.25°, corners 170 px from the edge. Commit the new `table_target.json` to keep it; the dated
backups are not tracked.

## 8. Shutting down

1. Dashboard STOP and **ARM off**.
2. Ctrl-C in the policy server terminal.
3. `./stop_bridge.sh`, then `./stop_roommap.sh` (in `~/determ/room-map-v1.0.0`).

Don't run `start_teleop.sh` together with the bridge or an alignment: all three open the wheel port.

## 9. Settings

All in `config/physical_vla.yaml`.

| Setting | Now | Effect |
| --- | --- | --- |
| `back_off.distance_m` | 0.25 | Reverse distance after the cup picking, at most 0.30 m |
| `back_off.wheels.speed_mps` | 0.05 | Reverse speed, at most 0.08 m/s |
| `verification.cups_cleared` | `measured` | `measured`: the camera decides. `operator`: you are asked |
| `verification.travel_ready` | `measured` | `measured`: the arm position decides. `operator`: you are asked |
| `vla.openpi_client.duration_s` | 300 | Longest time the arm works before giving up |
| `vla.openpi_client.extra_args` | `--fps 30 --steps 25 --max-step 15` | Arm client options, see `scripts/openpi_arm_client.py --help` |
| `navigation.return_match_heading` | true | `false`: stop at the start spot without the final turn |
| `recovery.return_after_manipulation_failure` | false | `true`: drive home after a failure at the table, once travel is confirmed |

## 10. Logs

| Path | Content |
| --- | --- |
| `logs/tasks/<task_id>.jsonl` | Every event of one task, with times |
| `logs/subprocess/<task_id>_adjustment.log` | Alignment output |
| `logs/subprocess/<task_id>_vla.log` | Arm client output: cup counts, `TABLE CLEAR`, `ARM HOME` |
| `logs/subprocess/<task_id>_back_off.log` | Back-off output |
| `runtime/motion_block.json` | The motion block, when set |

To see the stages of the last task:

```bash
.venv/bin/python - <<'EOF'
import glob, json
path = sorted(glob.glob("logs/tasks/*.jsonl"))[-1]
print(path)
for line in open(path):
    event = json.loads(line)
    if event["event"] in ("stage", "task_finished"):
        print(event["time"][11:19], event.get("stage", "FINISHED"), event.get("status", ""),
              event.get("detail", event.get("reason", "")))
EOF
```
