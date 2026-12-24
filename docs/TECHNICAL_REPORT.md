# Technical report: autonomous cup clearing on the XLeRobot

| | |
| --- | --- |
| **Project** | `robot_application`: the application that runs the whole task, from a spoken-style command to the robot's return |
| **Status date** | 2026-12-24 |
| **Code** | branch `robot-application`, commit `1259673` and later |
| **Latest field test** | 2026-12-17: 3 of 3 complete runs successful, 9 of 9 cups cleared, no operator input ([test report](test_reports/2026-12-17_full_pipeline.md)) |

## Abstract

The XLeRobot, a wheeled base with SO-101 arms, a head RGB-D camera and a tray, takes the command *"Pick up all cups
at the coffee table"* and carries it out alone:

1. It drives across the room to the table, using room-map navigation with external tracking.
2. It lines up with the table using a tag cube.
3. It clears the cups into its tray with a fine-tuned pi0.5 vision-language-action (VLA) policy.
4. It checks with its head camera that the table is clear and that the arm is home.
5. It backs away and drives back to where it started.

This repository owns the command interface, the orchestration and the safety rules. Navigation, alignment and the
policy stay in their own repositories, and the application talks to each through a thin adapter.

In the latest supervised test, three consecutive complete runs succeeded. They averaged 8 min 24 s, the alignment
finished within 2 cm and about 1° of the taught pose, and nobody was asked anything during a run.

## 1. Goal and scope

| In scope | Out of scope |
| --- | --- |
| Turning a natural-language command into a validated task | Training the policy (done elsewhere; checkpoint `coffee_run_29999`) |
| Sequencing navigation, alignment, manipulation, checks and return | The navigation stack itself (room-map), tracking, the bridge |
| Deciding when one stage may hand over to the next | Where the cups end up (decided by the policy's training data: the tray) |
| Stopping safely and reporting why, at every stage | Obstacle detection behind the robot |
| Measuring "table clear" and "arm home" without a human | The computer table (configured, not yet taught or run) |

Only one command form is accepted: **pick up all \<object\> at \<table\>**. "Pick up the cup" parses as quantity
one and is refused before anything moves.

## 2. System architecture

```
                         ┌──────────────────────────────────────────────┐
  "Pick up all cups ─▶   │ robot-app  (this repository, runs on the DGX)│
   at the coffee table"  │ parser · validation · orchestrator           │
                         │ interlocks · motion block · task log         │
                         └──┬─────────┬──────────┬──────────┬─────────┬─┘
                      HTTP  │   HTTP  │  subproc │  subproc │ subproc │
                            ▼         ▼          ▼          ▼         ▼
                   ┌──────────┐ ┌──────────┐ ┌─────────┐ ┌────────┐ ┌──────────────────┐
                   │ Ollama   │ │ room-map │ │ align_  │ │back_off│ │ openpi_arm_client│
                   │ qwen3:8b │ │ VLN API  │ │ to_     │ │ .py    │ │ left SO-101 arm  │
                   │ gemma4   │ │ :8000    │ │ table.py│ │        │ │ head + wrist cam │
                   └──────────┘ │ bridge,  │ │ tag cube│ │ 0.25 m │ └────────┬─────────┘
                                │ tracking │ └────┬────┘ └───┬────┘          │ websocket
                                └────┬─────┘      │          │               ▼
                                     └── wheel serial port ──┘      ┌──────────────────┐
                                        (one owner at a time)       │ serve_openpi.py  │
                                                                    │ pi0.5, JAX, :8001│
                                                                    └──────────────────┘
```

| Component | Technology | Role | Interface to the app |
| --- | --- | --- | --- |
| robot-app | Python 3.12, pydantic configs, CLI | Orchestration and safety | `robot-app run "<command>"` |
| Command parser | Ollama `qwen3:8b` | Free text to a typed command (action, object, quantity, table) | HTTP, JSON output |
| Navigation | room-map VLN API v1.1.0 plus integration branch | Drive to a region and back to a saved start pose; owns the wheels while driving | HTTP `/api/v1` |
| Table alignment | `table_alignment/align_to_table.py` and `plugins/xlerobot_table_alignment` (moved from XLeRobot 2026-12-24), AprilTag cube | Bring the base to a taught pose relative to the table | Subprocess, exit code plus JSONL summary |
| Back-off | `scripts/back_off.py` | Reverse straight back so the tray clears the table | Subprocess, exit code |
| Policy server | openpi (JAX), `scripts/serve_openpi.py` | Serves pi0.5 `coffee_run_29999` (original weights) | Websocket on port 8001; started by hand |
| Arm client | `scripts/openpi_arm_client.py`, lerobot SO-101 driver | Runs the policy on the left arm until the table is clear, returns home, measures | Subprocess, printed verdict lines |
| Cup detector | `scripts/cup_watch.py`, Ollama `gemma4:26b` | Finds cups in the head camera image; geometry decides table or tray | Called by the arm client |

The application never starts, stops or restarts Ollama, room-map, the bridge or the policy server, and never
toggles ARM. These are started by hand, and the application checks them before anything moves.

### 2.1 Code layout

| Path | Lines | Content |
| --- | --- | --- |
| `src/robot_app/orchestrator.py` | 551 | The stage machine, handover predicates, failure and recovery paths |
| `src/robot_app/navigation/` | about 1,350 | VLN contract, HTTP client, physical and mock adapters |
| `src/robot_app/adapters/` | about 930 | Alignment, back-off, VLA (lerobot-rollout and openpi), process supervision |
| `src/robot_app/config.py` | 389 | Typed configuration with cross-field validation |
| `src/robot_app/interlock.py` | 86 | One-task lock and persistent motion block |
| `src/robot_app/cameras.py` | 34 | Head camera lookup by USB serial number |
| `scripts/` | about 1,100 | Arm client, cup detector, policy server launcher, back-off, checkpoint builder |
| `table_alignment/` | about 1,800 | Alignment scripts (`align_to_table.py`, `table_perception.py` …), calibration and the taught target in `outputs/table_alignment/` |
| `plugins/` | about 2,550 in the alignment library | `xlerobot_table_alignment` (the alignment library), lerobot plugins: `xlerobot_nohead` robot type, openpi resize policy |
| `tests/`, `plugins/*/tests/` | about 5,600 | 156 tests here, plus the alignment's own 196, no hardware: fake VLN server, fake arm, simulated clocks |

## 3. The pipeline

| # | Stage | Pass condition | On failure |
| --- | --- | --- | --- |
| 1 | `PARSE`, `VALIDATE` | Typed command; action pick-up, quantity all, known object and table | Refused, nothing moves |
| 2 | `CHECK_NAVIGATION` | `/health`: ready, mode `physical`, `tracking_live`, `base_port_held`; table region exists | Refused, nothing moves |
| 3 | `CHECK_VLA` | Policy server answers; arm calibration, arm port and both cameras present; vision model loaded; head camera found by serial and named "Femto Bolt" | Refused, nothing moves |
| 4 | `NAVIGATE_TO_TABLE` | `SUCCEEDED` with `goal_reached`, `base_stopped`, `control_released` all true, for this task and operation, in the expected mode | Cancel, wait for a confirmed stop; otherwise motion block |
| 5 | `RELEASE_BASE` | `ok: true` and `base_port_held: false` | Fail |
| 6 | `ADJUST_POSE` | Exit 0 and the trial log says `BASE_READY` | Exit 1: fail. Exit 2, traceback or no exit: motion block |
| 7 | `CONFIRM_MANIPULATION_READY` | Alignment process gone, base stopped | Fail |
| 8 | `VLA_PICK` | Arm client finishes, arm released | Fail at the table; exit 3 (release unconfirmed): motion block |
| 9 | `VERIFY_CLEARED` | `TABLE CLEAR`: 3 looks in a row with no cup on the table, arm at rest | Stay at the table |
| 10 | `PREPARE_FOR_TRAVEL` | `ARM HOME`: first 5 joints within 10° of the start pose | Stay at the table |
| 11 | `BACK_OFF` | 0.25 m straight back at 0.05 m/s, stop confirmed | Exit 2: motion block |
| 12 | `ACQUIRE_BASE` | `ok: true` and `base_port_held: true` | Fail; return goal not sent |
| 13 | `RETURN_TO_START` | Same predicate as stage 4, target is the start pose saved for this task | As stage 4 |

### 3.1 Who owns the wheels

| Stages | Wheel port held by | May move the base |
| --- | --- | --- |
| 4 | room-map bridge | room-map |
| 5–7 | `align_to_table.py` | alignment |
| 8–10 | nobody | nobody (arm only) |
| 11 | `back_off.py` | back-off |
| 12–13 | room-map bridge | room-map |

Exactly one process opens the port at a time. The next starts only after the previous has exited with its stop
confirmed. The application refuses to start the alignment while any other process holds the port.

## 4. Key technical elements

### 4.1 Navigation contract

The full contract is in [NAVIGATION_CONTRACT.md](NAVIGATION_CONTRACT.md).

- One task ID per pipeline and a new operation ID per leg. A submission is retried only with the same operation ID
  and an identical body.
- The outbound goal asks room-map to capture the start reference before moving. The return goal targets that
  `SAVED_START`, never the `home` region. A reference is never reused after a service restart.
- Every goal carries `execution_mode: physical`. If ARM is off, the service is in simulation and refuses the goal
  without moving. A mode change during a leg cancels it and blocks everything after.
- A missing field is unknown, never true. A timeout or lost connection is never read as "stopped".

### 4.2 Table alignment

- The target is a 13 cm AprilTag cube on the round coffee table (radius 0.3 m). Its centre is 0.26 m in from the
  front edge, and it uses faces `front=2, left=3, right=1, back=0`. The top tag 5 is excluded: at the target pose it
  sits about 42 px from the image edge, too close for a reliable final measurement.
- The taught target is stored in `table_alignment/outputs/table_alignment/table_target.json`, together with the tag
  placement it was taught with. A mismatch between teach and run arguments is reported. Last taught 2026-12-23:
  distance 1.9 cm, lateral +5.8 cm, heading −3.25°, tag corners 170 px from the image edge.
- The alignment code came from the XLeRobot repository (branch `table-alignment`, commit `1270326`) and has lived in
  this repository since 2026-12-24, so a single clone deploys the whole application. It still runs with the XLeRobot
  Python, which provides lerobot and OpenCV.
- `--no-orbit`: the base corrects distance, heading and lateral offset in place and never circles the table.
- The camera is the head Orbbec Femto Bolt, found by **USB serial number** (`src/robot_app/cameras.py`). The lookup
  scans `/sys/class/video4linux` for the colour stream (interface 00, index 0) of the device with that serial.
  `/dev/videoN` numbers change between boots, `by-id` links can point at the infrared stream, and `by-path` changes
  with the USB socket. Before the base leaves for the table, the application checks that the camera is found and
  that its name contains "Femto Bolt".

### 4.3 Manipulation: pi0.5 through openpi

- The checkpoint `coffee_run_29999` is a pi0.5 fine-tuned for this task. It is served with its original JAX weights
  by openpi. A PyTorch/lerobot path (`lerobot_rollout`, converted checkpoint) is also implemented, but is not used
  on the robot.
- The arm client is a receding-horizon loop. Each cycle it reads the joints, the head image and the wrist image,
  and asks the server for an action chunk. It then executes the first 25 steps at 30 Hz. Each command is clipped to
  15° from the present position (`--max-step`).
- Guards:
  - The client refuses to move if the first command is far from the current pose.
  - Chunks must have the right shape and contain only finite values.
  - A joint resting more than about 5° outside its calibrated range is a fault.
  - The return home is a straight line in joint space at no more than 30°/s.
- Ctrl-C returns the arm home and releases it. A second Ctrl-C releases it at once. Neither is an emergency stop:
  for that, cut the arm's power.

### 4.4 Measured completion: "table clear" and "arm home"

Before 2026-12-16 an operator answered both questions. Now both are measured.

- **Cup detection** (`scripts/cup_watch.py`). The vision model `gemma4:26b` is asked only for bounding boxes, never
  for counts or positions: it miscounted when asked directly, while its boxes were right. Plain geometry then
  decides whether each cup's base is in the tray region, which is fixed in the image because the tray and camera
  are both on the robot. Two zoomed views of the table are added to the full picture. With the full picture alone,
  a clear cup lying next to the gripper was missed in 4 of 5 looks; with the zoomed view it was missed in 0 of 18.
- **While working,** a background watcher marks when the table first looks clear. The policy is left only at a
  safe moment: when the arm is near its rest pose, or when it has looked clear for 10 s with the gripper open wider
  than a cup.
- **Confirmation.** The arm goes home, then the camera takes 3 looks in a row. All 3 must show no cup on the table.
  A failed look counts as not clear. If a cup is found, the arm carries on. The whole session is limited to 300 s.
- **Arm home.** After the return, the first 5 joints are measured. The largest error must be within 10°; the
  gripper does not matter for driving.
- The client prints `TABLE CLEAR` / `TABLE NOT CLEAR` and `ARM HOME` / `ARM NOT HOME: <joint> is N degrees away`.
  The VLA adapter turns these into `cleared` and `arm_home`. The orchestrator uses them only when
  `verification: measured`, which the configuration accepts only with `vla.adapter: openpi_client` and
  `until_clear: true`. If there is no verdict, the run fails and the robot stays at the table.

### 4.5 Back-off

The tray overhangs the table, so turning in place at the aligned pose would drag it across the tabletop. The
robot therefore reverses straight back 0.25 m at 0.05 m/s: one open-loop motion of 5 s, followed by a verified stop.
`back_off.py` refuses more than 0.30 m or more than 0.08 m/s before touching the hardware. **Nothing checks the
space behind the robot.**

## 5. Safety design

| Mechanism | What it prevents |
| --- | --- |
| Two switches for real motion: `safety.allow_real_motion: true` in the file **and** `--confirm-real-motion` on the command line | Moving the robot from a test or default configuration |
| Pre-checks of navigation, policy server, arm, cameras and vision model before the base moves | Driving to the table and then failing on something that could have been checked at the start |
| Execution mode carried on every goal; simulated navigation plus a real alignment or VLA is refused at config load | A simulation success triggering physical motion |
| Handover predicates require explicit `true` values; unknown is never success | Acting on a partial or stale reply |
| Cancel requested and cancel confirmed are separate events | Treating a timeout as a stop |
| Persistent **motion block**, kept in a file, set whenever a stop cannot be confirmed | Starting a new task on a robot that may still be moving; cleared only by `robot-app clear-motion-block` after a person checks the robot |
| One task at a time, enforced by a file lock across processes | Two programs commanding the robot |
| Subprocesses get SIGTERM (never SIGKILL) and stop their own hardware | Leaving the base or arm powered and moving |
| Manipulation is never retried automatically; after a failure at the table the robot stays | Driving away with a cup in the gripper or the arm out |
| Every task logged as JSONL events in `logs/tasks/<task_id>.jsonl` | Unexplained outcomes |

## 6. Verification

### 6.1 Automated tests

The suite has 156 tests and runs in about 60 s (`pytest -m "not ollama"`), with no hardware. It covers:

- parsing and validation;
- the navigation contract against a fake VLN server, including retries, mode changes, malformed replies, lost
  connections and cancel paths;
- every stage's failure path and the motion block;
- configuration cross-checks;
- the VLA preflight;
- 19 checks of the arm client against a simulated arm and clock, covering return home, faults, the second Ctrl-C,
  false "looks clear" and arm not home;
- the camera lookup by serial number and the refusal of a second base bridge;
- the alignment library and scripts: their own 196 tests, run in the XLeRobot Python. Two synthetic perception
  tests fail the same way in the XLeRobot repository and are marked as expected failures until they are looked at.

One more test needs a live Ollama and is deselected by default.

### 6.2 Field tests

| Date | Configuration | Result |
| --- | --- | --- |
| 2026-11-24 | `physical_adjust.yaml` (VLA mock) | First full physical run: navigation both ways, handover, alignment `BASE_READY` in 8 steps (0.85 cm / 0.23 cm / 1.2°), back-off 0.15 m. 4 min 20 s |
| 2026-12-15 | `physical_vla.yaml`, operator checks | First real picking inside the pipeline: 3 of 3 cups moved to the tray in about 100 s; the return was stopped by the operator |
| 2026-12-17 | `physical_vla.yaml`, measured checks | **3 of 3 complete runs successful**, 9 of 9 cups, no operator input |
| 2026-12-23 | `physical_vla.yaml`, measured checks | 3 runs refused at `ADJUST_POSE` after arriving: two base bridges were running (section 7). Nothing moved after arrival |

Results of the 2026-12-17 runs (details in the [test report](test_reports/2026-12-17_full_pipeline.md)):

| Stage | Average | Range |
| --- | --- | --- |
| Drive to the table | 3 min 6 s | 2 min 44 s – 3 min 38 s |
| Line up with the table | 24 s | 12 s – 47 s |
| Pick the cups, including checks | 1 min 57 s | 1 min 39 s – 2 min 24 s |
| Back off 0.25 m | 6 s | 5 s – 6 s |
| Drive back | 2 min 47 s | 2 min 38 s – 3 min 4 s |
| **Total** | **8 min 24 s** | 7 min 46 s – 9 min 18 s |

- **Alignment:** within 2 cm and about 1° of the taught pose in every run. The robot never had to rotate to search
  for the cube.
- **Picking:** about 30–50 s per cup. The final 3-look check never called the table clear while a cup was on it.
  Once (run 5), the background watcher thought the table was clear too early; the check at rest found the
  remaining cup and the arm carried on.
- **Faults:** none needed a person to recover. In run 3 the alignment lost the front tag once; it stopped safely,
  retried from where it was and finished, 35 s later than usual. No run set the motion block.

## 7. Problems solved during development

| Problem | Cause | Solution |
| --- | --- | --- |
| Robot rotated endlessly instead of driving | External tracker's up axis inconsistent with the robot's | Tracking settings corrected |
| Robot cycled between moving and turning near the start | The final heading turn pushed the tracked point outside the arrival circle | room-map holds the turn within 0.30 m; app option `return_match_heading` |
| Tray would scrape the table when leaving | Turning in place at the aligned pose | `BACK_OFF` stage |
| Alignment searched by rotating although the cube was in view | After a restart `/dev/video0` was the wrist camera | Camera found by USB serial number, with a name check before the base moves |
| Alignment margin warning at teach time | Top tag too close to the image edge | Teach and run on the side faces only (`--cube-faces`) |
| Vision model miscounted cups | Counting is unreliable in VLMs | Ask only for boxes; decide table or tray by geometry; zoomed views |
| Leaving the policy with a cup in the gripper | Gripper position cannot tell if it holds a cup | Leave only near rest, or after 10 s clear with the gripper wide open |
| Alignment found the wheel port busy after room-map had freed it (2026-12-23) | A second base bridge had been started; room-map freed the port of one while the other kept it | The run is refused before the base moves when more than one bridge is running |
| Deployment needed a second repository on a specific branch | The alignment lived in the XLeRobot repository | Moved into this repository |

## 8. Limitations and open risks

1. **Nothing senses the space behind the robot.** The back-off is open loop, and a person must keep it clear.
2. **Supervision is still required.** Navigation has run only at low speeds (about 0.04 m/s, 14°/s). Fault
   thresholds, tracking-age limits and the bridge watchdog are still open on the navigation side.
3. **Single table, single layout.** Only the coffee table has a taught target. The computer table needs its own
   teach and test runs.
4. **The policy decides the cup placement.** The tray is where the training data put the cups, and the application
   adds no placement step or grasp check.
5. **Detection depends on a fixed tray region in the image.** Moving the tray or the head camera requires updating
   `TRAY` in `cup_watch.py`.
6. **Run time is dominated by driving** (about two thirds). Faster navigation speeds have not been tested.
7. **Small sample.** Three successful complete runs on one day are encouraging, but they say little yet about
   reliability across cup types, lighting and placements.

## 9. Next steps

| Priority | Item |
| --- | --- |
| High | Repeated runs across cup types, positions and lighting to estimate a real success rate |
| High | A rear clearance check before the back-off and the first turn |
| Medium | Teach and run the computer table |
| Medium | Keep tracking the cube with the top tag during the approach, while measuring the final pose with the side tags (fixes the one alignment retry) |
| Medium | Raise navigation speeds once room-map's fault handling is complete |
| Low | Bring README status rows and the `physical_vla.yaml` header comment up to date: they still describe the operator checks and "not yet run" |

## 10. How to run

The full procedure (services, pre-checks, stopping, recovery) is in
[OPERATING_THE_PIPELINE.md](OPERATING_THE_PIPELINE.md). In short, with room-map, the bridge, tracking, ARM and the
policy server already up:

```bash
cd ~/determ/robot_application
.venv/bin/robot-app --config config/physical_vla.yaml doctor
.venv/bin/robot-app --config config/physical_vla.yaml --confirm-real-motion -v run "Pick up all cups at the coffee table"
```

To stop, press Ctrl-C first, then use the dashboard STOP or the power cutoff if needed.

## Related documents

| Document | Content |
| --- | --- |
| [README](../README.md) | Overview, configurations, quick start |
| [CUP_CLEARING_PIPELINE.md](CUP_CLEARING_PIPELINE.md) | Stage-by-stage interfaces and pass criteria |
| [NAVIGATION_CONTRACT.md](NAVIGATION_CONTRACT.md) | Mapping onto the VLN API |
| [SETUP_AND_RUN.md](SETUP_AND_RUN.md) | Installation and the run ladder from mock to robot |
| [OPERATING_THE_PIPELINE.md](OPERATING_THE_PIPELINE.md) | Operator runbook |
| [INTEGRATION_STATUS.md](INTEGRATION_STATUS.md) | What is real, simulated or unverified |
| [test_reports/2026-12-17_full_pipeline.md](test_reports/2026-12-17_full_pipeline.md) | Latest field test |
