# Cup-clearing pipeline: end-to-end integration

How the command *"Pick up all cups at the coffee table"* runs from start to finish on the XLeRobot. This page
covers every component, every stage, what each stage hands to the next, and how much of it has run on the robot.

Related documents: [README](../README.md) · [USAGE](USAGE.md) · [NAVIGATION_CONTRACT](NAVIGATION_CONTRACT.md) ·
[INTEGRATION_STATUS](INTEGRATION_STATUS.md)

## 1. Status at a glance

| Part | State | Evidence |
| --- | --- | --- |
| Command parsing (Ollama, `qwen3:8b`) | Real | Real model calls |
| Orchestrator, validation, interlocks, task log | Real | 137 tests, no hardware |
| Physical navigation, outbound and return | Real, run on the robot (supervised) | `task_20261124_211144_f6c44305` |
| Wheel-port handover (`RELEASE_BASE` / `ACQUIRE_BASE`) | Real, run on the robot | same task |
| Table alignment (`align_to_table.py`) | Real, run on the robot at the coffee table | `BASE_READY`, 8 steps |
| Back-off, 0.15 m straight back | Real, run on the robot | 0.150 m in 3.00 s, stop confirmed |
| VLA cup picking (pi0.5, `coffee_run_29999`) | **Real, run on the robot** inside the pipeline 2026-12-15 (`task_20261215_015046_05af8536`): 3 of 3 cups moved to the tray in about 100 s, the camera and the operator agreed the table was clear | The return leg of that run was stopped by the operator; a run without questions (`verification: measured`) has not been done yet |
| Cups-cleared check | Operator confirmation | No sensor can measure it |
| Arms-stowed / travel-ready check | Operator confirmation | No sensor can measure it |

**Short version:** everything except the manipulation itself has run on the robot. The robot drives to the
table, lines up, backs away and drives home. The cups are not picked up yet.

## 2. Components

```
                 ┌────────────┐   command, yes/no answers
                 │  Operator  │──────────────────────────┐
                 └────────────┘                          ▼
┌──────────────┐  HTTP   ┌───────────────────────────────────────────┐
│ Ollama       │◀────────│ robot-app (this repository)               │
│ qwen3:8b     │         │ parser · validation · orchestrator        │
└──────────────┘         │ interlocks · motion block · task log      │
                         └──┬──────────┬───────────┬──────────┬──────┘
                       HTTP │   subproc│    subproc│   subproc│
                            ▼          ▼           ▼          ▼
                  ┌──────────────┐ ┌──────────────┐ ┌───────────┐ ┌────────────────┐
                  │ room-map VLN │ │ align_to_    │ │ back_off  │ │ lerobot-rollout│
                  │ API :8000    │ │ table.py     │ │ .py       │ │ pi0.5 (mock)   │
                  │ bridge,      │ │ tag cube,    │ │ 0.15 m -x │ │ xlerobot_nohead│
                  │ tracking     │ │ wheel pulses │ │           │ │                │
                  └──────┬───────┘ └──────┬───────┘ └─────┬─────┘ └───────┬────────┘
                         └───────── wheel serial port ────┘               │
                                  (one owner at a time)          arm buses (later)
```

| Component | Location | Interface | Run by |
| --- | --- | --- | --- |
| Application | `~/determ/robot_application` | `robot-app` CLI | the operator |
| Navigation | `~/determ/room-map-v1.0.0`, branch `feature/robot-app-integration` | HTTP, `/api/v1` | started by hand on the DGX; the app never starts or stops it |
| External tracking | Flowbit server and camera feed | used by room-map | room-map |
| Alignment | `~/determ/XLeRobot/software/examples/table_alignment` | `align_to_table.py` subprocess | the app, with the XLeRobot Python |
| Back-off | `scripts/back_off.py` (this repository) | subprocess | the app, with the XLeRobot Python |
| VLA | lerobot 0.7.0 in `~/determ/XLeRobot/.venv`, model `models/pi05_base/` | `lerobot-rollout` subprocess | the app (mock for now) |
| Parsing | local Ollama server | HTTP | the app, parsing only |

## 3. Stage by stage

Every stage either passes and hands over to the next one, or stops the pipeline with a named reason. A value
that is missing or unknown never counts as success.

### 3.1 Parse and validate (`PARSE`, `VALIDATE`)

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

- **Interface:** `align_to_table.py --yes` run in its own folder, with the global args (camera, wheel port,
  `--no-head`, axes distance/heading/lateral, search direction, retries) plus the table's `adjustment_args`
  (tag cube 0.3 m from the edge, `--no-orbit`: the base corrects distance, heading and lateral in place and never
  circles the table).
- **Pass:** exit 0 **and** the trial log's `summary` event says `BASE_READY`.

  | Exit | Meaning | App reaction |
  | --- | --- | --- |
  | 0 + `BASE_READY` | aligned, stop confirmed | continue |
  | 1 | not ready, stop confirmed or never moved | fail the stage |
  | 2 | final stop not confirmed | motion block |
  | traceback / other / no exit | stop unknown | motion block |

- Timeout or Ctrl-C sends SIGTERM (never SIGKILL); the script stops the base itself.

### 3.6 Pick up the cups (`VLA_PICK`) — mock today

- **Planned interface:**

  ```
  lerobot-rollout --policy.path=<checkpoint> --robot.type=xlerobot_nohead <robot args> \
      --strategy.type=base --inference.type=rtc --play_sounds=false \
      --task="pick up all the cups on the table" --duration=<s> --return_to_initial_position=true
  ```

- `xlerobot_nohead` (in `plugins/`) has no head motors, never prompts on connect, and with `lock_base` (default)
  sends zero base velocities, so the policy cannot drive the robot off the aligned pose.
- **Pass:** exit 0 with "Duration limit reached" means only **the rollout completed**. It says nothing about the cups.
- Alignment and rollout share serial buses, so the rollout starts only after the alignment process has exited.

### 3.7 Verify the table is cleared (`VERIFY_CLEARED`)

- **Interface:** the operator answers yes/no in the terminal. With `verification.cups_cleared: measured`
  (`config/physical_vla.yaml`) nobody is asked: the head camera must show no cup on the table, three times in a row
  with the arm back at its start pose.
- **Pass:** yes. No, or no answer (no terminal), fails the task here and the robot stays at the table.

### 3.8 Prepare for travel (`PREPARE_FOR_TRAVEL`)

- **Interface:** the operator confirms the arms are stowed and that it is safe to *reverse 0.15 m straight back, and
  then to drive*. With `verification.travel_ready: measured` (`config/physical_vla.yaml`) nobody is asked: the arm
  must be measured within 10° of the pose it had on the way to the table. **Nothing checks the space behind the
  robot**; keep it clear.
- **Pass:** yes. Otherwise the task fails and the robot stays.

### 3.9 Back off from the table (`BACK_OFF`)

- **Why:** the tray overhangs the table; turning in place first would drag it across the table.
- **Interface:** `scripts/back_off.py --port <wheel port> --distance 0.15 --speed 0.05` (0.25 m, 5 s in
  `config/physical_vla.yaml`), one open-loop pulse of
  3 s at −x, using the same `BaseController` as the alignment, then a verified stop.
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
| VLA_PICK | rollout (arm buses; base locked to zero) | nobody (arms only) |
| BACK_OFF | `back_off.py` | back-off script |
| ACQUIRE_BASE → RETURN_TO_START | room-map bridge | room-map |

Only one process opens the port at a time; the next one starts after the previous has exited and its stop is
confirmed.

## 5. Safety rules across the pipeline

- Real motion needs `safety.allow_real_motion: true` in the config **and** `--confirm-real-motion` on the command
  line. The default config moves nothing.
- Goals carry the expected execution mode, so a disarmed robot (simulation) refuses a physical goal without moving.
  A mode change mid-task cancels the leg and blocks everything after it. With simulated navigation, real
  alignment or VLA stages are refused at config load.
- A timeout or lost connection is never read as "stopped". Cancel requested and cancel confirmed are separate.
- An unconfirmed stop sets a persistent motion block; no task starts until `robot-app clear-motion-block` after
  checking the robot.
- Manipulation is never retried. After a failure at the table the robot stays unless
  `recovery.return_after_manipulation_failure` is on and the operator confirms travel readiness (the back-off runs
  in recovery too).
- One task at a time, across processes. The app never starts/stops Ollama or room-map and never changes ARM.

## 6. Configuration

`config/physical_adjust.yaml` is the full robot configuration. The parts that wire the pipeline together:

```yaml
tables:
  coffee_table:
    navigation_region: coffee_table          # table id == room-map region id
    adjustment_args: ["--tag-mount", "cube", "--tag-edge-offset", "0.3", "--no-orbit"]
objects:
  cup: {aliases: [cup, cups, mug, mugs], vla_task: "pick up all the cups on the table"}
navigation:
  adapter: http
  expected_execution_mode: physical
  base_handover: true
  return_match_heading: true
adjustment:
  adapter: align_to_table                    # dry_run: false
back_off:
  adapter: wheels
  distance_m: 0.15
  wheels: {speed_mps: 0.05}
vla:
  adapter: mock                              # lerobot_rollout once a checkpoint exists
verification: {cups_cleared: operator, travel_ready: operator}
safety:
  allow_real_motion: true
```

For rehearsals without the robot moving, use `config/vln_sim_handover.yaml` (simulation mode, ARM off, tracking
off, LIVE off, mock back-off).

## 7. Running the full pipeline on the robot

Before the run:

1. room-map on `feature/robot-app-integration`, started on the DGX; external tracking live; ARM on.
2. Tracking axes consistent with the robot (a mismatched up axis makes the robot rotate endlessly).
3. Tag cube on the table, centre 0.3 m in from the front edge, a face toward the approach side.
4. Clear floor around the table (alignment may search by rotating up to 360°) and about 0.15 m behind the
   aligned pose (0.25 m with `config/physical_vla.yaml`, which reverses without asking anyone).
5. Someone at the robot with the dashboard STOP and the power cutoff within reach.

```bash
cd ~/determ/robot_application
.venv/bin/robot-app --config config/physical_adjust.yaml doctor
.venv/bin/robot-app --config config/physical_adjust.yaml --confirm-real-motion -v \
    run "Pick up all cups at the coffee table"
```

Stop: Ctrl-C in the terminal first (cancels the leg or SIGTERMs the script, which stops the base), then the
dashboard STOP or power cutoff if needed.

## 8. Run record: 2026-11-24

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
| Tray would touch the coffee table when turning to leave | Turning in place at the aligned pose | `BACK_OFF` stage, 0.15 m straight back |

## 9. What is left before cups are actually cleared

| Gap | Needed | Where |
| --- | --- | --- |
| Complete run with real cup picking | Supervised run with `config/physical_vla.yaml` through `RETURN_TO_START` | supervised run |
| Gated tokenizer | Hugging Face access to `google/paligemma-3b-pt-224` and `hf auth login` in the XLeRobot environment | XLeRobot `.venv` |
| Arm calibration | `lerobot-calibrate --robot.type=xlerobot_nohead …` (interactive, arms only) | robot |
| Cameras for the policy | `robot_args` camera definitions with names matching the checkpoint | config |
| Where the cups go | Defined by the policy's training data; the app adds no placement step. At rollout end lerobot returns the arms to their start pose and turns torque off | policy |
| Cups-cleared signal | Today the operator; a perception check could replace it | future |
| Computer table | Alignment not yet run there; it needs its own taught target (`--target`) | `tables.computer_table.adjustment_args` |

Then switch `vla.adapter` to `lerobot_rollout` and run the first supervised manipulation test with the base
locked (`lock_base`, default).
