# Test report: full cup-clearing pipeline on the robot, 2026-12-17

| | |
| --- | --- |
| **Date** | 2026-12-17, 18:53–20:55 (local time) |
| **Robot** | XLeRobot, left arm (SO-101), head camera Orbbec Femto Bolt, left-wrist camera |
| **Configuration** | `config/physical_vla.yaml` |
| **Code** | `robot_application` branch `robot-application`, commit `f54dd74` |
| **Policy** | pi0.5 `coffee_run_29999`, served by openpi (JAX) on port 8001 |
| **Command** | "Pick up all cups at the coffee table" |
| **Tester** | _To fill_ |
| **Videos** | Full pipeline: _link_ · Cup picking close-up: _link_ |

## 1. Summary

The robot ran the whole task by itself three times in a row and succeeded each time: it drove to the coffee
table, lined up with the table, moved all 3 cups into its tray, checked the table was clear, backed off 25 cm and
drove back to where it started. Nobody had to answer anything during these runs.

| | Result |
| --- | --- |
| Complete runs | **3 of 3** successful (20:06, 20:37, 20:47) |
| Cups moved into the tray | **9 of 9** (3 per run) |
| Average time per run | **8 min 24 s** (7 min 46 s to 9 min 18 s) |
| Operator input during a run | None |

Two earlier attempts stopped on purpose or before moving, and one earlier run was stopped by the operator on the
way back (section 4).

## 2. What was tested

The whole pipeline, started by one spoken-style command:

| # | Stage | What it does |
| --- | --- | --- |
| 1 | Understand the command | `qwen3:8b` turns the sentence into a task |
| 2 | Pre-checks | Navigation ready; policy server, arm, cameras and cup detector ready. Nothing moves before these pass |
| 3 | Drive to the table | room-map navigation, using the room's tracking cameras; saves the start pose |
| 4 | Line up with the table | `align_to_table.py` moves the base to the taught pose, using the tag cube on the table |
| 5 | Pick the cups | pi0.5 moves the cups into the tray with the left arm until the head camera sees no cup on the table |
| 6 | Check the table is clear | Head camera, 3 looks in a row with the arm out of the way |
| 7 | Check the arm is home | Arm measured within 10° of its start position, then released |
| 8 | Back off | Base reverses 0.25 m so the tray clears the table |
| 9 | Drive back | room-map drives back to the saved start pose |

New since the previous test (2026-12-15):
- Steps 6 and 7 are automatic. Before, an operator answered both questions.
- The back-off is 0.25 m (was 0.15 m).
- The alignment finds the head camera by serial number, so device renumbering after a restart no longer matters.
- The alignment target was re-taught with the cube 0.26 m from the table's front edge, using the cube's front
  tag (2) and not its top tag (5).

## 3. Setup

| Item | Setting |
| --- | --- |
| Cups | 3 cups on the coffee table, within reach of the left arm. _To fill: cup types and positions_ |
| Tray | On the robot, empty at the start of each run |
| Tag cube | 13 cm cube, centre 0.26 m from the front edge of the round table (radius 0.3 m) |
| Start position | _To fill: where the robot started, and distance to the table_ |
| Room | Tracking cameras live, room-map in physical mode, the bridge holding the wheel port |
| Safety | _To fill: who stood by the robot, power cutoff in reach_ |

## 4. Runs

| Run | Start | Task id | Result | Total |
| --- | --- | --- | --- | --- |
| 1 | 18:53 | `task_20261217_185344_20858153` | Refused before moving: navigation not ready (services were still starting) | — |
| 2 | 18:54 | `task_20261217_185459_6b6e493c` | All stages passed up to the drive back; **stopped by the operator** 8 min 14 s into the drive back. _To fill: why_ | 12 min 12 s |
| 3 | 20:06 | `task_20261217_200628_7bb142aa` | **Success** | 9 min 18 s |
| 4 | 20:36 | `task_20261217_203640_719c1dd7` | Stopped by the operator 1 s into the drive. _To fill: why_ | — |
| 5 | 20:37 | `task_20261217_203714_b87e2a11` | **Success** | 8 min 9 s |
| 6 | 20:47 | `task_20261217_204702_879c7214` | **Success** | 7 min 46 s |

## 5. Results by stage

### 5.1 Time per stage (successful runs)

| Stage | Run 3 | Run 5 | Run 6 | Average |
| --- | --- | --- | --- | --- |
| Pre-checks | 4 s | 4 s | 4 s | 4 s |
| Drive to the table | 3 min 38 s | 2 min 44 s | 2 min 57 s | 3 min 6 s |
| Line up with the table | 47 s | 12 s | 14 s | 24 s |
| Pick the cups (including the checks) | 1 min 39 s | 2 min 24 s | 1 min 48 s | 1 min 57 s |
| Back off 0.25 m | 5 s | 6 s | 6 s | 6 s |
| Drive back | 3 min 4 s | 2 min 39 s | 2 min 38 s | 2 min 47 s |
| **Total** | **9 min 18 s** | **8 min 9 s** | **7 min 46 s** | **8 min 24 s** |

Driving takes about two thirds of the time. The robot's own work at the table (lining up, picking, checks, back-off)
takes about 2.5 minutes.

### 5.2 Lining up with the table

The errors are measured by the head camera against the taught pose.

| Run | Error on arrival (distance, sideways, heading) | Final error | Moves | Notes |
| --- | --- | --- | --- | --- |
| 2 | +7.1 cm, −2.2 cm, −0.9° | +0.6 cm, −0.7 cm, −0.8° | 17 in 15 s | |
| 3 | +10.0 cm, −0.4 cm, −0.9° | +1.9 cm, −1.9 cm, −1.1° | 36 + 6 | First attempt failed, retry succeeded (see 6.1) |
| 5 | +2.5 cm, −1.8 cm, +4.3° | +1.5 cm, −1.0 cm, +0.9° | 12 in 11 s | |
| 6 | +3.1 cm, −0.6 cm, −1.0° | +1.1 cm, −0.9 cm, −0.9° | 14 in 12 s | |

In every run the robot finished within 2 cm and about 1° of the taught pose. It never had to turn to search for the
cube: navigation always left the cube in view.

### 5.3 Picking the cups

| Run | Cups moved | Time | How it went |
| --- | --- | --- | --- |
| 2 | 3 of 3 | 1 min 35 s | One pass |
| 3 | 3 of 3 | 1 min 39 s | One pass |
| 5 | 3 of 3 | 2 min 24 s | The camera briefly thought the table was clear; the check at rest found a cup, and the arm carried on and finished |
| 6 | 3 of 3 | 1 min 48 s | One pass |

- The head camera counted all 3 cups in the tray at the end of every run. _To fill from the video: whether any
  cup was dropped, knocked over or regrasped, and any near misses or collisions_
- About 30–50 s per cup.
- The final table check (3 looks with the arm out of the way) was right in every run: it never called the table
  clear with a cup left on it.

### 5.4 Automatic checks, back-off and drive back

- **Table clear and arm home:** both passed in every run that reached them, without anyone being asked.
- **Back-off:** 0.25 m in 5 s, with the stop confirmed, in all 4 runs that reached it.
- **Drive back:** 3 of 3 successful runs arrived at the start and stopped. In run 2 the operator stopped the drive
  back after 8 min 14 s. The stop was confirmed and the base was released.

## 6. Issues and observations

### 6.1 Alignment lost the front tag once (run 3)

On its first attempt in run 3, the alignment drove close enough that the front tag (2) left the camera's view. Only
the top tag (5) was still visible, and the alignment no longer uses it. After 3 recovery attempts the alignment
stopped with the base stopped, then retried from where it was and finished in 7 s. The run was not affected
beyond 35 s of extra time.

- **Likely cause:** the robot arrived 10 cm short of the target, the largest of the four runs, so it had the
  furthest to drive. _To check in the video: where the front tag was when it was lost_
- **To consider:** using the top tag again, but only to keep tracking the cube, not to measure the final pose.
  The top tag sits too close to the image edge at the target pose for the final measurement.

### 6.2 Drive back stopped by the operator (run 2)

_To fill: what happened on the drive back in run 2 (8 min without arriving), and why the run was stopped._

### 6.3 Cup detection briefly wrong (run 5)

While the arm was working, the head camera once missed the last cup, probably because the arm was hiding it. The
check at rest caught it and the arm carried on, so the only effect was some extra time.

### 6.4 Other observations

_To fill from the videos: anything about how the arm moved, cups slipping in the gripper, how close the base came
to the table or to people, noise, and anything that looked unsafe._

## 7. Videos

| Video | What it shows | Link |
| --- | --- | --- |
| Full pipeline | _To fill: which run (2, 3, 5 or 6)_, from the command to the arrival back at the start | _link_ |
| Cup picking | _To fill: which run_, close-up of the left arm moving the 3 cups into the tray | _link_ |

Suggested timestamps to note in the full pipeline video: start of driving, arrival at the table, alignment done,
first cup in the tray, last cup in the tray, back-off, arrival back at the start.

## 8. Safety

- Nothing moved before all the pre-checks passed. Run 1 was refused at the pre-checks, before anything moved.
- Every stop by the operator was confirmed: base stopped and control released.
- No motion block (unconfirmed stop) happened during the session.
- The robot reversed 0.25 m without asking anyone. Nothing checks the space behind it, so someone kept it clear.

## 9. Conclusion and next steps

The full pipeline works on the robot without operator input: 3 of 3 runs succeeded, and all 9 cups were moved
into the tray.

Next steps:
1. More runs, to measure a success rate. Three runs show the pipeline works, not how reliable it is.
2. Different cup positions and numbers of cups, to test the policy beyond the training setup.
3. Find out what happened on the drive back in run 2.
4. Make the alignment's tag tracking more robust (6.1).
5. Shorten the drives (about 6 of the 8.4 minutes).

## Appendix: logs

| What | Where |
| --- | --- |
| Every event of a run | `logs/tasks/<task id>.jsonl` |
| Alignment output | `logs/subprocess/<task id>_adjustment.log` |
| Arm and cup detection output | `logs/subprocess/<task id>_vla.log` |
| Back-off output | `logs/subprocess/<task id>_back_off.log` |
| How to run the pipeline | `docs/OPERATING_THE_PIPELINE.md` |
