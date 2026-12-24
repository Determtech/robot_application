# Running the robot application

The application takes a command such as "Pick up all cups at table B", parses it with Qwen3 through Ollama,
validates it, and runs the pipeline: navigate, adjust to the table, run the VLA, verify, return.

**The default configuration moves nothing.** Navigation, adjustment and the VLA are all mock. Only command
parsing is real. `config/vln_sim.yaml` connects navigation to the VLN navigation service in simulation mode,
where the service drives its virtual robot only. What is real, what is simulated and what is proposed is listed in
[INTEGRATION_STATUS.md](INTEGRATION_STATUS.md).

The robot runs use the physical configs (`physical_nav`, `physical_adjust`, `physical_vla`), described in
[SETUP_AND_RUN.md](SETUP_AND_RUN.md) and, for the operator, [OPERATING_THE_PIPELINE.md](OPERATING_THE_PIPELINE.md).
`config/physical_vla.yaml` runs everything for real, cup picking included, and asks nobody anything: it cleared the
table in 3 of 3 complete runs on 2026-12-17.

## Install

```bash
cd /home/hche984/determ/robot_application
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
```

Ollama runs as an external service. The application never starts it.

```bash
systemctl is-active ollama || sudo systemctl start ollama
ollama pull qwen3:8b
ollama pull gemma4:26b        # the cup detector, only for config/physical_vla.yaml
```

## Start

```bash
.venv/bin/robot-app doctor                                   # configuration, Ollama, adapters
.venv/bin/robot-app run "Pick up all cups at table B"        # full pipeline (mock)
.venv/bin/robot-app run "Go to table A"                      # navigation only
.venv/bin/robot-app shell                                    # one command per line
.venv/bin/robot-app parse "Pick up a cup at table B"         # parse and validate, run nothing
.venv/bin/robot-app run --json '{"intent":"pick_up_all","table_id":"table_B","object":"cup"}'   # typed command, no LLM
```

Every start prints what is connected. Mock navigation is named in that banner, in the task report
(`[SIMULATED: ...]`) and in the task log (`"mock": true` on every navigation request). With the HTTP adapter the
banner shows the service URL and the expected execution mode, and `[REAL MOTION]` only for `physical`.

`run` exits 0 on success and 1 on failure. `--report-json` prints the report as JSON; `-v` logs every event.

## Commands the pipeline accepts

| Command | Example | What runs |
| --- | --- | --- |
| Navigate | "Go to table A" | Navigation to the table. No adjustment, no VLA, no return. |
| Pick up all | "Pick up all cups at table B" | The full pipeline below. |

Anything else is refused at validation and nothing moves: an unknown table, an unsupported object, "pick up
*a* cup", two tables in one command, or a table or object the language model named but the operator did not.

## The full pipeline

| # | Stage in the report | What must be confirmed before the next stage |
| --- | --- | --- |
| 1 | `PARSE_COMMAND`, `VALIDATE_COMMAND` | A typed command for a configured table and object |
| 2 | `START_TASK` | No other task running, motion not blocked |
| 2 | `CHECK_NAVIGATION` | Navigation ready, in the expected execution mode, and the table's region known |
| 2 | `CHECK_VLA` | With a real alignment or VLA, before the base moves: at most one room-map base bridge, the alignment camera found and named as configured; for the real VLA also the policy server, arm, cameras and vision model |
| 3-4 | `NAVIGATE_TO_TABLE` | Goal accepted in the expected mode with the start reference echoed, then `SUCCEEDED` + `goal_reached` + `base_stopped` + `control_released` |
| 4 | `RELEASE_BASE` | With `base_handover`: room-map stopped the wheels and closed the port (`base_port_held: false`) |
| 5 | `ADJUST_POSE` | Adjustment reached `BASE_READY` |
| 6 | `CONFIRM_MANIPULATION_READY` | Adjustment controller exited with its final base stop confirmed |
| 7 | `VLA_PICK` | The arm client or rollout ran to the end and its process exited |
| 8 | `VERIFY_CLEARED` | All cups cleared: asked of the operator, or measured by the head camera (`TABLE CLEAR`); the VLA finishing does not count |
| 9 | `PREPARE_FOR_TRAVEL` | Ready for travel: asked, or the arm measured back in its start pose (`ARM HOME`) |
| 9 | `BACK_OFF` | With `back_off` configured: the base reversed straight back and its stop was confirmed |
| 10 | `ACQUIRE_BASE` | With `base_handover`: room-map reopened the port (`base_port_held: true`) |
| 10-11 | `RETURN_TO_START` | Same arrival conditions as stage 3-4, to the saved start reference |
| 12 | report | Success only if every stage above was confirmed |

A navigation-only command runs `START_TASK`, `CHECK_NAVIGATION` and `NAVIGATE_TO_TABLE`, and nothing else.

## Failure handling

- A rejection, failure, timeout or unknown result stops the pipeline at that stage. The report names the stage
  and the reason.
- If navigation may still be moving, the application sends a cancel request. That covers no acknowledgement, a
  timeout, stop or release not reported, an unexpected execution mode, a lost connection, and a goal submission
  that got no answer. It then waits for a final result with `base_stopped: true` and `control_released: true`.
  Sending the request and getting that confirmation are logged as separate events (`nav_cancel_requested`, then
  `nav_cancel_confirmed` or `nav_cancel_unconfirmed`). `CANCELLING` is not confirmation.
- A timeout or a lost connection is never taken to mean the robot stopped.
- If a stop cannot be confirmed (navigation, adjustment or VLA), the **motion block** is set. No task starts
  while it is set, and it survives a restart. After checking the robot: `robot-app clear-motion-block`.
- After a failure at the table the robot stays there. It drives back only if
  `recovery.return_after_manipulation_failure: true` **and** travel readiness is confirmed. The task is still
  reported as failed.
- One task at a time. A second task is refused, including from another process on the same machine.
- Ctrl-C during a task sends a cancel to navigation, or SIGTERM to the adjustment, back-off or VLA process, and
  waits for it. The arm client then moves the arm back to its start pose and releases it. Child processes are never killed with SIGKILL, because that could leave motors at their last command.

## Configuration

`config/default.yaml` is used unless `--config` is given. Relative `log_dir` and `runtime_dir` are resolved
against the repository root.

| Section | What it sets |
| --- | --- |
| `ollama` | Server URL, model (`qwen3:8b`), timeout |
| `tables` | Known tables, the names operators use for them, per-table alignment arguments, `navigation_region` |
| `objects` | Supported objects, their aliases, and the instruction given to the VLA policy |
| `navigation` | `adapter: mock` or `http`, `expected_execution_mode`, timeouts, response freshness, mock scenarios, HTTP settings |
| `adjustment` | `adapter: mock` or `align_to_table`, and how to call the script (by default `table_alignment/align_to_table.py` in this repository), the camera's serial number and name |
| `back_off` | `adapter: off`, `mock` or `wheels`, distance (0.15 m by default, at most 0.30 m) and speed |
| `vla` | `adapter: mock`, `openpi_client` (pi0.5 served by openpi, the left arm until the table is clear) or `lerobot_rollout` (converted checkpoint, not used on the robot), and their settings |
| `verification` | `operator`, `measured` or `simulated` for the cups-cleared and travel-readiness checks. `measured` only with `openpi_client` and `until_clear: true`; `simulated` is refused when a stage moves the robot |
| `recovery` | Whether to return after a failure at the table |
| `safety` | `allow_real_motion`, and the bench override `allow_real_stages_without_navigation_motion` |

### Mock navigation scenarios

Set `navigation.mock.outbound` and `navigation.mock.return` to one of:

| Value | Scenario |
| --- | --- |
| `success` | Accepted, progress, reached and stopped |
| `rejected` | Goal rejected |
| `failure` | Accepted, then navigation failure |
| `no_ack` | No acknowledgement |
| `execution_timeout` | Accepted, progress, never finishes |
| `stop_unconfirmed` | Goal reached but `base_stopped` not reported |

`navigation.mock.cancel` is `confirmed` (cancellation completed) or `unconfirmed` (no response to the cancel).
"Return navigation failure" is `return: failure`. `capture_fails: true` simulates a failed start-pose capture,
`inject_stale: true` adds stale responses that must be ignored, and `ready: false` makes `CHECK_NAVIGATION` fail.

### Navigation over HTTP (the VLN service)

`navigation.adapter: http` talks to the VLN navigation service (room-map `web/nav_api.py`). The mapping and every
rule are in [NAVIGATION_CONTRACT.md](NAVIGATION_CONTRACT.md).

#### The service is managed separately

The application never starts, stops or restarts the navigation service, and never changes ARM. On the DGX the
service is started and stopped by hand:

```bash
cd ~/determ/room-map-v1.0.0
./start_roommap.sh      # dashboard and navigation API on port 8000, environment shenzhen_1023
./stop_roommap.sh
```

It keeps running after the terminal closes. `start_roommap.sh` stops a running server before it starts a new one,
and a restart discards every operation and saved start reference, so do not run it while a task is active: the
task then fails (`CONNECTION_LOST`) and its start reference is not reused.

| Where the application runs | `navigation.http.base_url` |
| --- | --- |
| On the DGX itself | `http://localhost:8000/api/v1` |
| Elsewhere on the LAN | `http://192.168.150.220:8000/api/v1` |
| In a container | A reachable DGX address. `localhost` there is the container itself |

The navigation developer's manual test console is `http://192.168.150.220:8000/static/navtest.html`. It sends
real goals, so use it only under the same supervision as a run.

Regions are read from `GET /regions` at the start of every task, never assumed. `home` is an ordinary named
region. It is not the task's starting pose: the return leg always goes to the start reference captured for that
task.

`ready: true` from the service does not mean physical: simulation is ready too. The application compares the
reported mode with `navigation.expected_execution_mode`.

#### Settings

| Key | Default | Meaning |
| --- | --- | --- |
| `navigation.expected_execution_mode` | `simulation` | `simulation` or `physical`. `physical` counts as real robot motion |
| `navigation.execution_timeout_s` | `300` | Deadline for one leg, from acceptance to final result |
| `navigation.http.base_url` | `http://localhost:8000/api/v1` | Already includes `/api/v1` |
| `navigation.http.poll_interval_s` | `0.5` | Time between polls of the running operation |
| `navigation.http.request_timeout_s` | `5` | Timeout of one HTTP request |
| `navigation.http.submit_retries` | `2` | Repeats of an unanswered POST, same operation id and identical body |
| `navigation.http.connection_loss_timeout_s` | `10` | Failed polls for this long end the leg as `CONNECTION_LOST` |
| `navigation.http.request_mode` | `expected` | `expected` sends the expected mode, so the service refuses a goal in the wrong mode. `auto` sends `"auto"` |
| `navigation.base_handover` | `false` | Release the wheel port at the table (`POST /base/release`) and take it back before returning (`POST /base/acquire`). Needs room-map `feature/robot-app-integration` |
| `tables.<id>.navigation_region` | none | Region id from `GET /regions`. Required for every table with the `http` adapter |

Configuration load refuses:

- `physical` with the mock adapter.
- A real adjustment or a real VLA stage with `simulation` navigation. The one exception is the bench override,
  which is valid with the mock adapter only.
- `physical` without an explicit `adjustment.adapter` and `vla.adapter`.
- The `http` adapter with a table that has no `navigation_region`.
- `physical` with a real adjustment or VLA stage and `navigation.base_handover: false`.

### Supervised simulation integration run

This run sends real goals to the deployed VLN service in simulation mode. The service moves its virtual robot.
Adjustment, the VLA and both checks stay mock. Nothing in the application can move the real base in this
configuration, provided the robot is disarmed.

1. In the room-map UI, confirm that the robot is **disarmed**. Keep it disarmed for the whole run. Disarmed makes
   the service's effective mode `simulation`.
2. The tables are named as in the dashboard: "coffee table" and "computer table" (ids `coffee_table` and
   `computer_table`, which are also their region ids).
3. Run the read-only check. It sends `GET /health` and `GET /regions` and nothing else.

   ```bash
   .venv/bin/robot-app --config config/vln_sim.yaml doctor
   ```

   Every line under `Navigation` must show `[ok]`: `ready: true`, `effective execution mode: simulation (expected
   simulation)`, and `found` for both tables.
4. Send one navigation-only goal and watch the virtual robot in the room-map UI.

   ```bash
   .venv/bin/robot-app --config config/vln_sim.yaml -v run "Go to the computer table"
   ```

5. Run the full command. Navigation captures the start pose, drives the virtual robot to the table, waits through
   the mock stages, then drives it back to the captured pose.

   ```bash
   .venv/bin/robot-app --config config/vln_sim.yaml -v run "Pick up all cups at the computer table"
   ```

What to watch:

- The banner says `expected execution mode simulation (virtual robot only, no real base motion)`.
- `-v` prints every `nav_response` with its `phase`, `status` and `message`, and the final result with
  `goal_reached`, `base_stopped` and `control_released`.
- The report marks every navigation stage `(simulated)`. A success here is not a real-robot success.
- `logs/tasks/<task_id>.jsonl` has every request and response.

To stop:

- Press Ctrl-C once in the application. During a navigation leg it sends a cancel and waits up to
  `cancel_timeout_s` for confirmation.
- Stop the application before you press **STOP** in the room-map UI. Read from `nav_api.py` and
  `simulator_core.py`, not observed: STOP clears the goal, and `nav_api.py` reports a cleared goal with a stopped
  base as `SUCCEEDED` with `goal_reached: true`. A running application would take that as arrival and go on to the
  next stage.
- If the motion block is set afterwards, check the robot and the room-map UI, then run
  `.venv/bin/robot-app --config config/vln_sim.yaml clear-motion-block`.

If the robot is armed, `CHECK_NAVIGATION` fails because the service reports `physical`. If it is armed after that
check, the service refuses the goal without moving (`MODE_MISMATCH`), because the goal asks for `simulation`.

### Running on the real robot

The configurations that have run on the robot are `adjust_bench`, `physical_nav`, `physical_adjust` and
`physical_vla`; see [SETUP_AND_RUN.md](SETUP_AND_RUN.md#5-running-step-by-step). This section covers the other
real-motion example.

`config/robot.example.yaml` selects the real adjustment and the `lerobot_rollout` VLA with mock navigation. **It has never
been run on the robot**, and with mock navigation the robot does not drive to the table: place it there by hand.
For that reason it sets the bench override `safety.allow_real_stages_without_navigation_motion: true`; without
it the configuration is refused.

Real motion needs both `safety.allow_real_motion: true` in the file and `--confirm-real-motion` on the command
line. Without both, the application refuses to start. Real stages also require `operator` or `measured`
verification, and the real VLA requires the real adjustment.

```bash
cp config/robot.example.yaml config/robot.yaml      # then fill in every value marked CHECK
.venv/bin/robot-app --config config/robot.yaml doctor
.venv/bin/robot-app --config config/robot.yaml --confirm-real-motion run "Pick up all cups at table B"
```

The example uses the robot type `xlerobot_nohead` (no head motors, base held still during the rollout). It lives
in `plugins/lerobot_robot_xlerobot_nohead` and is installed into the XLeRobot environment with:

```bash
uv pip install --python /home/hche984/determ/XLeRobot/.venv/bin/python --no-deps -e plugins/lerobot_robot_xlerobot_nohead
```

Before a real run with `lerobot_rollout` works, `doctor` must show no problems for the VLA. It needs the gated
tokenizer and a Hugging Face login; see [INTEGRATION_STATUS.md](INTEGRATION_STATUS.md#what-is-missing-before-a-real-run).
The `openpi_client` VLA of `config/physical_vla.yaml` does not.

To measure the alignment without moving the base, set `adjustment.align_to_table.dry_run: true` and keep the
VLA mock. The camera must be connected. The stage is then reported as simulated. A dry-run that cannot see the tag
fails the stage: it measured nothing.

`config/adjust_bench.yaml` tests the real alignment alone: mock navigation (place the robot in front of table B by
hand), real `align_to_table.py` with the coffee table's options (tag cube 0.26 m from the front edge, side tags
only), mock VLA, operator checks. Stop the bridge first: it holds the wheel port.

```bash
.venv/bin/robot-app --config config/adjust_bench.yaml doctor
.venv/bin/robot-app --config config/adjust_bench.yaml --confirm-real-motion -v run "Pick up all cups at table B"
```

The base moves in short pulses and may rotate to search for the tag. Keep a hand on the power cutoff; Ctrl-C stops
the script, which stops the base. With `--retries`, only the last attempt's result counts.

## Logs

| Path | Content |
| --- | --- |
| `logs/tasks/<task_id>.jsonl` | Every event of one task: requests, responses, ignored responses, stages, result |
| `logs/subprocess/<task_id>_adjustment.log`, `..._back_off.log`, `..._vla.log` | Output of the alignment, back-off and VLA scripts |
| `table_alignment/outputs/table_alignment/logs/` | The alignment's own trial log per run (`align_report.py` tabulates them) |
| `runtime/motion_block.json` | The motion block, when set |
| `runtime/task.lock` | The one-task-at-a-time lock |

## Tests

```bash
.venv/bin/python -m pytest -m "not ollama"   # 156 tests, about 60 s, no hardware
.venv/bin/python -m pytest                   # also the one test that calls the real Ollama server
```

The suites of the alignment library (`plugins/xlerobot_table_alignment/tests`) and of the head-less robot plugin
run inside these tests with the XLeRobot Python, when it is present, because they need lerobot and OpenCV. Two
synthetic perception tests of the alignment are marked as expected failures: they fail the same way in the XLeRobot
repository the code came from.

Full-pipeline tests use the mock adjustment and VLA. Navigation runs either on the mock, on a fake VLN service
(`tests/fake_vln.py`, a local HTTP server on 127.0.0.1), or on the real room-map `web/nav_api.py` with a stand-in
simulator (`tests/test_real_nav_api.py`, skipped if room-map or its `.venv` is missing). No test contacts the
deployed navigation service. The subprocess adapters are tested against fake scripts that reproduce the real
scripts' exit codes and output lines. The arm client is tested against a simulated arm, camera and clock.
