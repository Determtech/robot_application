# Cup-clearing pipeline: end-to-end integration

How the command *"Pick up all cups at the coffee table"* runs from start to finish on the XLeRobot. This page
covers every component, every stage, what each stage hands to the next, and how much of it has run on the robot.

Related documents: [README](../README.md) · [USAGE](USAGE.md) · [NAVIGATION_CONTRACT](NAVIGATION_CONTRACT.md) ·
[INTEGRATION_STATUS](INTEGRATION_STATUS.md)

## 1. Status at a glance

| Part | State | Evidence |
| --- | --- | --- |
| Command parsing (Ollama, `qwen3:8b`) | Real | Real model calls |
| Orchestrator, validation, interlocks, task log | Real | 156 tests, no hardware (including the alignment's own suite) |
| Physical navigation, outbound and return | Real, run on the robot (supervised) | 2026-11-24, and every run since |
| Wheel-port handover (`RELEASE_BASE` / `ACQUIRE_BASE`) | Real, run on the robot | same runs |
| Table alignment (`table_alignment/align_to_table.py`) | Real, run on the robot at the coffee table | 2026-12-17: within 2 cm and about 1° of the taught pose in every run |
| Back-off, 0.25 m straight back (`config/physical_vla.yaml`) | Real, run on the robot | 0.25 m in 5 s, stop confirmed, in every run that reached it |
| VLA cup picking (pi0.5, `coffee_run_29999`, served by openpi) | **Real, run on the robot** | 2026-12-17: 9 of 9 cups into the tray over 3 runs, about 2 min per run |
| Cups-cleared check | **Measured** with `config/physical_vla.yaml`: the head camera sees no cup on the table, 3 looks in a row | Never called the table clear with a cup on it (2026-12-17). Other configs ask the operator |
| Arm-home / travel-ready check | **Measured** with `config/physical_vla.yaml`: the arm within 10° of its start pose | Passed in every run. Other configs ask the operator |

**Short version:** the whole task runs on the robot without anyone answering anything. On 2026-12-17 three
complete runs in a row succeeded: 9 of 9 cups cleared, 8 min 24 s on average
([test report](test_reports/2026-12-17_full_pipeline.md)). A person still stands by: nothing checks the space behind
the robot before it reverses.

## 2. Components

```
                 ┌────────────┐   command (yes/no answers only with operator checks)
                 │  Operator  │──────────────────────────┐
                 └────────────┘                          ▼
┌──────────────┐  HTTP   ┌───────────────────────────────────────────┐
│ Ollama       │◀────────│ robot-app (this repository)               │
│ qwen3:8b     │         │ parser · validation · orchestrator        │
│ gemma4:26b   │         │ interlocks · motion block · task log      │
└──────────────┘         └──┬──────────┬───────────┬──────────┬──────┘
                       HTTP │   subproc│    subproc│   subproc│
                            ▼          ▼           ▼          ▼
                  ┌──────────────┐ ┌──────────────┐ ┌───────────┐ ┌──────────────────┐  websocket  ┌──────────────┐
                  │ room-map VLN │ │ align_to_    │ │ back_off  │ │ openpi_arm_client│────────────▶│ serve_openpi │
                  │ API :8000    │ │ table.py     │ │ .py       │ │ left SO-101,     │             │ pi0.5 (JAX)  │
                  │ bridge,      │ │ tag cube,    │ │ 0.25 m -x │ │ head + wrist cam │             │ :8001        │
                  │ tracking     │ │ wheel pulses │ │           │ │ cup_watch.py     │             └──────────────┘
                  └──────┬───────┘ └──────┬───────┘ └─────┬─────┘ └────────┬─────────┘
                         └───────── wheel serial port ────┘                │
                                  (one owner at a time)              arm bus (left arm)
```

| Component | Location | Interface | Run by |
| --- | --- | --- | --- |
| Application | `~/determ/robot_application` | `robot-app` CLI | the operator |
| Navigation | `~/determ/room-map-v1.0.0`, branch `feature/robot-app-integration` | HTTP, `/api/v1` | started by hand on the DGX; the app never starts or stops it |
| External tracking | Flowbit server and camera feed | used by room-map | room-map |
| Alignment | `table_alignment/` and the library `plugins/xlerobot_table_alignment/` (this repository; moved from XLeRobot 2026-12-24) | `align_to_table.py` subprocess | the app, with the XLeRobot Python |
| Back-off | `scripts/back_off.py` (this repository) | subprocess | the app, with the XLeRobot Python |
| VLA policy server | `scripts/serve_openpi.py`, openpi (JAX) in `.venv-openpi`, checkpoint `models/coffee_run_29999` | websocket, port 8001 | started by hand; the app never starts or stops it |
| VLA arm client | `scripts/openpi_arm_client.py`, lerobot SO-101 driver in `~/determ/XLeRobot/.venv` | subprocess | the app (`vla.adapter: openpi_client`) |
| Cup detector | `scripts/cup_watch.py`, Ollama `gemma4:26b` | called by the arm client | the arm client |
| Parsing | local Ollama server | HTTP | the app, parsing only |

## 3. Stage by stage

Every stage either passes and hands over to the next one, or stops the pipeline with a named reason. A value
that is missing or unknown never counts as success.

### 3.1 Parse and validate (`PARSE_COMMAND`, `VALIDATE_COMMAND`)

- **Input:** free text, e.g. `Pick up all cups at the coffee table`.
- **Interface:** Qwen3 through Ollama returns a typed command: action, object, quantity, table.
- **Pass:** action is pick-up, quantity is *all*, the object is known (`cup`, `cups`, `mug`, `mugs`), and the table
  is configured (`coffee_table`, `computer_table`; "coffee table" is accepted).
- **Fail:** anything else, e.g. "Pick up the cup" (quantity one) is refused before anything moves.

### 3.2 Check navigation (`CHECK_NAVIGATION`)

- **Interface:** `GET /health` and `GET /regions`.
- **Pass:** `ready: true`, `execution_mode` equals the expected mode (`physical` for robot runs), the table's region
  exists. In physical mode with handover, `tracking_live` and `base_port_held` must also be true.
- **Note:** `ready: true` alone never means physical. Simulation is ready too.

### 3.2b Check the table stages before driving (`CHECK_VLA`)

Runs whenever the alignment or the VLA is real, before the base moves, so a problem is found at the start and not at
the table. It reads only.

- **Alignment:** the head camera is found by its USB serial number (`CL876410046`) and reports the name
  "Femto Bolt". Only one room-map base bridge is running: with two, room-map frees the port of one while the other
  keeps it, and the alignment could not start at the table (seen 2026-12-23).
- **VLA (`openpi_client`):** the policy server on port 8001 answers, the arm calibration, the arm port and both
  cameras are present, and the vision model `gemma4:26b` is in Ollama.
- **Fail:** the run stops here; nothing has moved.

### 3.3 Navigate to the table (`NAVIGATE_TO_TABLE`)

- **Interface:** `POST /navigation` with a new operation id, then poll `GET /navigation/{operation_id}` every 0.5 s.

  ```json
  {"api_version": "1.0", "task_id": "task_…", "operation_id": "nav_001_…",
   "execution_mode": "physical",
   "target": {"type": "REGION", "id": "coffee_table"},
   "capture_start_reference": "task_…_start"}
  ```

- room-map saves the current pose as the task's start reference before it moves.
- **Pass (handover predicate):** `status: SUCCEEDED` with `goal_reached`, `base_stopped` and `control_released` all
  true, in the expected mode, for this task and operation.
- **Fail:** rejection, timeout, lost connection, mode change, malformed reply. The app requests a cancel and waits
  until the stop is confirmed. An unconfirmed stop sets the motion block.

### 3.4 Release the wheel port (`RELEASE_BASE`)

- **Why:** room-map's bridge holds the wheel serial port. Alignment and back-off need it.
- **Interface:** `POST /base/release`. Confirmed only by `ok: true` and `base_port_held: false`.
- From here until `ACQUIRE_BASE` room-map cannot drive the base. If the task ends in between, the report says
  `WHEEL PORT: still released`.

### 3.5 Align to the table (`ADJUST_POSE`)

- **Interface:** `table_alignment/align_to_table.py --yes` run in its own folder with the XLeRobot Python. Its
  arguments: the global args (wheel port, `--no-head`, axes distance/heading/lateral, search direction, retries),
  then `--camera`, which robot-app finds from the head camera's serial number just before the run, then the
  table's `adjustment_args`. For the coffee table: tag cube, centre 0.26 m from the front edge, faces
  `front=2,left=3,right=1,back=0` (the top tag 5 is not used), and `--no-orbit`: the base corrects distance,
  heading and lateral offset in place and never circles the table.
- **Target:** `table_alignment/outputs/table_alignment/table_target.json`, kept in git with the camera calibration.
  Last taught 2026-12-23: distance 1.9 cm, lateral +5.8 cm, heading −3.25°. How to teach again:
  [OPERATING_THE_PIPELINE.md](OPERATING_THE_PIPELINE.md) section 7.
- **Refused before the script starts** (nothing moves) if another program holds the wheel port, or the camera is
  not the Femto Bolt.
- **Pass:** exit 0 **and** the trial log's `summary` event says `BASE_READY`.

  | Exit | Meaning | App reaction |
  | --- | --- | --- |
  | 0 + `BASE_READY` | aligned, stop confirmed | continue |
  | 1 | not ready, stop confirmed or never moved | fail the stage |
  | 2 | final stop not confirmed | motion block |
  | traceback / other / no exit | stop unknown | motion block |

- Timeout or Ctrl-C sends SIGTERM (never SIGKILL); the script stops the base itself.

### 3.6 Pick up the cups (`VLA_PICK`)

- **Interface:** `scripts/openpi_arm_client.py --move` with the XLeRobot Python, `vla.adapter: openpi_client`. It
  asks the policy server (`scripts/serve_openpi.py`, pi0.5 `coffee_run_29999`, original JAX weights, port 8001)
  for action chunks and runs the first 25 steps of each on the left SO-101 at 30 Hz, every command at most 15° from
  the present position.
- **Prompt:** "Grab all the cups on the table then put them into the box", the training prompt.
- **Until clear** (`until_clear: true`): while it works, the head camera watches the table (`scripts/cup_watch.py`:
  `gemma4:26b` boxes the cups, a fixed tray region in the picture tells table from tray). When the table looks
  clear and the arm is at a safe moment, the arm goes back to its start pose. Then the camera takes 3 looks. A cup
  found means it carries on. It gives up after `duration_s` (300 s).
- **End:** the arm goes back to its start pose and is released (torque off). The client prints `TABLE CLEAR` or
  `TABLE NOT CLEAR`, then `ARM HOME` or `ARM NOT HOME: <joint> is N degrees away`.
- **Stop:** SIGTERM (Ctrl-C) sends the arm back to the start pose and releases it. An abnormal exit leaves the
  arm's release unconfirmed and sets the motion block.
- The base is not driven during this stage: no program holds the wheel port.
- Alignment and arm client run one after the other; the arm client starts only after the alignment has exited.
- `vla.adapter: lerobot_rollout` (PyTorch, converted checkpoint, `xlerobot_nohead` robot type in `plugins/`) is
  also implemented but is not used on the robot.

### 3.7 Verify the table is cleared (`VERIFY_CLEARED`)

- **`config/physical_vla.yaml` (`verification.cups_cleared: measured`):** nobody is asked. The arm client's
  `TABLE CLEAR` decides: no cup on the table in 3 looks in a row, with the arm back at its start pose. A failed
  look counts as not clear.
- **Other configs (`operator`):** the operator answers yes/no in the terminal.
- **Pass:** `TABLE CLEAR`, or yes. Otherwise (cups left, no answer, no verdict) the task fails here and the robot
  stays at the table.

### 3.8 Prepare for travel (`PREPARE_FOR_TRAVEL`)

- **`config/physical_vla.yaml` (`verification.travel_ready: measured`):** nobody is asked. The arm client's
  `ARM HOME` decides: the first 5 joints measured within 10° of the pose they had on the way to the table.
- **Other configs (`operator`):** the operator confirms the arms are stowed and that it is safe to reverse straight
  back, and then to drive.
- **Nothing checks the space behind the robot**; keep it clear.
- **Pass:** `ARM HOME`, or yes. Otherwise the task fails and the robot stays.

### 3.9 Back off from the table (`BACK_OFF`)

- **Why:** the tray overhangs the table; turning in place first would drag it across the table.
- **Interface:** `scripts/back_off.py --port <wheel port> --distance 0.25 --speed 0.05` in
  `config/physical_vla.yaml` (0.15 m in the other configs): one open-loop pulse at −x, 5 s for 0.25 m, using the
  same `BaseController` as the alignment, then a verified stop.
- Refuses more than 0.30 m or more than 0.08 m/s before touching hardware; refuses if the wheel port is busy.
- **Exit codes:** 0 `BACKED_OFF …` stop confirmed → continue; 1 refused/interrupted, stopped → fail; 2 stop not
  confirmed → motion block. Ctrl-C and SIGTERM still stop the base.

### 3.10 Take the wheel port back (`ACQUIRE_BASE`)

- **Interface:** `POST /base/acquire`. Confirmed only by `ok: true` and `base_port_held: true`. The return goal is
  not sent otherwise.

### 3.11 Return to the start (`RETURN_TO_START`)

- **Interface:** `POST /navigation`, same task id, new operation id:

  ```json
  {"api_version": "1.0", "task_id": "task_…", "operation_id": "nav_002_…",
   "execution_mode": "physical",
   "target": {"type": "SAVED_START", "id": "task_…_start"}}
  ```

- Goes to the pose saved for **this** task, never the `home` region; a reference is never reused after a restart.
- With `navigation.return_match_heading: false` the app adds `"match_heading": false` and the robot stops at the
  start spot without the final turn.
- **Pass:** the same handover predicate as the outbound leg.

### 3.12 Report

Success only if every stage passed. Otherwise the report names the stage and the reason. `run` exits 0 or 1; the
full event stream is in `logs/tasks/<task_id>.jsonl`, child-process output in `logs/`.

## 4. Who owns the base, stage by stage

| Stage | Wheel port held by | Who may move the base |
| --- | --- | --- |
| NAVIGATE_TO_TABLE | room-map bridge | room-map |
| RELEASE_BASE → ADJUST_POSE | `align_to_table.py` | alignment script |
| VLA_PICK → PREPARE_FOR_TRAVEL | nobody (the arm client uses the left arm's bus only) | nobody (arm only) |
| BACK_OFF | `back_off.py` | back-off script |
| ACQUIRE_BASE → RETURN_TO_START | room-map bridge | room-map |

Only one process opens the port at a time; the next one starts after the previous has exited and its stop is
confirmed. Only one room-map bridge may run: `CHECK_VLA` refuses the run otherwise.

## 5. Safety rules across the pipeline

- Real motion needs `safety.allow_real_motion: true` in the config **and** `--confirm-real-motion` on the command
  line. The default config moves nothing.
- Goals carry the expected execution mode, so a disarmed robot (simulation) refuses a physical goal without moving.
  A mode change mid-task cancels the leg and blocks everything after it. With simulated navigation, real
  alignment or VLA stages are refused at config load.
- A timeout or lost connection is never read as "stopped". Cancel requested and cancel confirmed are separate.
- An unconfirmed stop sets a persistent motion block; no task starts until `robot-app clear-motion-block` after
  checking the robot.
- Before the base moves, `CHECK_NAVIGATION` and `CHECK_VLA` check everything the run will need.
- Leaving the table without anyone asked (`verification: measured`) is accepted only with `vla.adapter:
  openpi_client` and `until_clear: true`, and needs both `TABLE CLEAR` and `ARM HOME`. No verdict means the robot
  stays.
- Manipulation is never retried. After a failure at the table the robot stays unless
  `recovery.return_after_manipulation_failure` is on and the operator confirms travel readiness (the back-off runs
  in recovery too).
- One task at a time, across processes. The app never starts/stops Ollama or room-map and never changes ARM.

## 6. Configuration

`config/physical_vla.yaml` is the full robot configuration. The parts that wire the pipeline together:

```yaml
tables:
  coffee_table:
    navigation_region: coffee_table          # table id == room-map region id
    adjustment_args: ["--tag-mount", "cube", "--tag-edge-offset", "0.26",
                      "--cube-faces", "front=2,left=3,right=1,back=0", "--no-orbit"]
objects:
  cup: {aliases: [cup, cups, mug, mugs], vla_task: "Grab all the cups on the table then put them into the box"}
navigation:
  adapter: http
  expected_execution_mode: physical
  base_handover: true
  return_match_heading: true
adjustment:
  adapter: align_to_table                    # runs table_alignment/align_to_table.py; dry_run: false
  align_to_table:
    camera_serial: CL876410046               # head Femto Bolt, found whatever /dev/video number it has
    camera_name: Femto Bolt
back_off:
  adapter: wheels
  distance_m: 0.25
  wheels: {speed_mps: 0.05}
vla:
  adapter: openpi_client
  openpi_client: {port: 8001, until_clear: true, duration_s: 300}
verification: {cups_cleared: measured, travel_ready: measured}
safety:
  allow_real_motion: true
```

`config/physical_adjust.yaml` is the same run with a mock VLA, operator checks and a 0.15 m back-off. For
rehearsals without the robot moving, use `config/vln_sim_handover.yaml` (simulation mode, ARM off, tracking off,
LIVE off, mock back-off).

## 7. Running the full pipeline on the robot

The full procedure is in [OPERATING_THE_PIPELINE.md](OPERATING_THE_PIPELINE.md). Before the run:

1. room-map on `feature/robot-app-integration`, started on the DGX; **one** bridge; external tracking live; ARM on.
2. Tracking axes consistent with the robot (a mismatched up axis makes the robot rotate endlessly).
3. The policy server running and `READY` on port 8001.
4. Tag cube on the coffee table, centre 0.26 m in from the front edge, tag 2 toward the approach side, placed as
   when the target was taught.
5. Clear floor around the table and about 0.25 m behind the aligned pose: the robot reverses without asking anyone.
6. Someone at the robot with the dashboard STOP and the power cutoff within reach.

```bash
cd ~/determ/robot_application
.venv/bin/robot-app --config config/physical_vla.yaml doctor
.venv/bin/robot-app --config config/physical_vla.yaml --confirm-real-motion -v \
    run "Pick up all cups at the coffee table"
```

Stop: Ctrl-C in the terminal first (cancels the leg, or SIGTERMs the script, which stops the base or sends the arm
home), then the dashboard STOP or power cutoff if needed.

## 8. Run records

### 8.1 2026-12-17: complete runs, nobody asked

`config/physical_vla.yaml`, supervised. Details: [test report](test_reports/2026-12-17_full_pipeline.md).

| | Result |
| --- | --- |
| Complete runs | 3 of 3 successful (`task_20261217_200628_7bb142aa`, `…_203714_b87e2a11`, `…_204702_879c7214`) |
| Cups into the tray | 9 of 9 |
| Average time | 8 min 24 s (7 min 46 s to 9 min 18 s): about 3 min each way, 24 s alignment, 2 min picking and checks |
| Alignment | Within 2 cm and about 1° of the taught pose; one lost-tag fault in one run, recovered by the automatic retry |
| Checks | `TABLE CLEAR` never wrong; `ARM HOME` passed every time; no operator input; no motion block |

Three other attempts that day did not finish: one refused at `CHECK_NAVIGATION` while services were starting, and two
stopped by the operator.

### 8.2 2026-12-15: first real cup picking

`task_20261215_015046_05af8536`: 3 of 3 cups moved to the tray in about 100 s inside the pipeline, with operator
checks. The return was stopped by the operator.

### 8.3 2026-11-24: first full physical run

`task_20261124_211144_f6c44305`, `config/physical_adjust.yaml`, supervised, low speeds (0.04 m/s, 14°/s).

| Stage | Result | Time |
| --- | --- | --- |
| NAVIGATE_TO_TABLE | Arrived at `coffee_table`, stopped, start saved | 91 s |
| RELEASE_BASE | Port closed by the bridge | <1 s |
| ADJUST_POSE | `BASE_READY` in 8 steps; error 0.85 cm distance, 0.23 cm lateral, 1.2° heading | 14 s |
| VLA_PICK | Mock | |
| VERIFY_CLEARED, PREPARE_FOR_TRAVEL | Operator: yes, yes | |
| BACK_OFF | 0.150 m in 3.00 s, stop confirmed | 3 s |
| ACQUIRE_BASE | Port reopened | <1 s |
| RETURN_TO_START | Back at the saved start, stopped | 137 s |

Total 4 min 20 s. No cancel, no motion block.

Problems found and fixed on the way:

| Problem | Cause | Fix |
| --- | --- | --- |
| Robot cycled MOVING / TURNING / PLANNING near the start | Turning to the start heading pushed the tracked point outside the 0.12 m arrival circle | room-map `561737f`: the final turn holds within `face_hold_radius` 0.30 m; app option `return_match_heading: false` |
| Robot kept rotating, never reached the table | External tracker's up axis inconsistent with the robot's | Corrected in the tracking settings |
| Tray would touch the coffee table when turning to leave | Turning in place at the aligned pose | `BACK_OFF` stage, 0.15 m straight back (0.25 m since 2026-12-16) |

Problems found and fixed since:

| Problem | Cause | Fix |
| --- | --- | --- |
| Alignment kept turning to search although the cube was in view | After a restart `/dev/video0` was the wrist camera | The head camera is found by serial number, with a name check before the base moves |
| Teach warned about the margin | The top tag sat too close to the image edge at the target pose | The top tag is not used (`--cube-faces`) |
| Alignment refused at the table: wheel port in use | Two room-map bridges were running; room-map freed the port of the other one (2026-12-23) | `CHECK_VLA` refuses the run while more than one bridge runs |

## 9. What is left

| Gap | Needed | Where |
| --- | --- | --- |
| Rear clearance | Nothing senses the space behind the robot before the back-off | future sensor check |
| Success rate | Repeated runs across cup types, positions and lighting; three runs is a small sample | supervised runs |
| Computer table | Alignment not yet run there; it needs its own taught target (`--target`) and tag settings (still 0.3 m) | `tables.computer_table.adjustment_args` |
| Lost front tag during the approach | Keep tracking the cube with the top tag, but measure the final pose with the side tags | `table_alignment/` |
| Where the cups go | Decided by the policy's training data (the tray); the app adds no placement or grasp check | policy |
| Two perception tests | Fail the same way in XLeRobot; marked as expected failures | `plugins/xlerobot_table_alignment/tests` |
