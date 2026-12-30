# Goal evaluation tasks

Ten Chinese tasks exercise expense reports, ticket filtering, meeting briefs, calendars and
file archives in isolated synthetic worlds. The tasks use the runtime goal evaluator and
independent observations of the resulting state and answer.

## Offline replay

CI runs `pytest -q -m "not live"`. The task tests replay recorded model responses with
network connections denied. The recording came from `deepseek-flash` on 2026-11-01.
It contains responses and reported usage, not model inputs or reasoning. A changed agent
loop can require a new recording, since the number of responses must match exactly.

## Run with your model

Configure your provider, model and key as described in [configuration](configuration.md),
then run:

```sh
NANOMUSE_LIVE=1 NANOMUSE_GOAL_EVAL_OUTPUT=./goal-eval-output \
  python -m pytest -q -m live tests/test_goal_eval_tasks.py
```

The test uses the configured model, disables retries and limits each case to 50,000 tokens
and 120 seconds. Provider charges can apply. Without the output variable, files go to
pytest's temporary directory. `report.json` contains the outcomes and available usage;
`recording.json` contains the responses. Review the recording for personal data and secrets
before replacing `tests/fixtures/goal_eval/tasks_v1_recording.json` with it. Then rerun the
offline tests and review any changed criterion outcomes.

A verified result means the fixed criteria matched the observations for that case. Partial,
unknown and contradicted results describe those criteria, not general model capability.
The rules can miss paraphrases or misunderstand text, and these ten tasks do not measure
performance on other tasks. The live test checks that the runner completes, not that the
model succeeds.

Each criterion carries a tier (`1` or `2`, default `2`). When a tier-1 outcome criterion fails
with valid evidence (`not_met`), the run verdict becomes `contradicted` rather than `partial`:
tier-1 outcome failures not in `lost` (including consecutive failures) are recorded in
`tier1_failed`, while regressions from a prior `met` state are recorded in `lost`. Missing,
expired or rejected evidence stays `unknown` and conflicting evidence stays `conflict`. In the
ten tasks, `EXP-C2`, `EXP-C4`, `TKT-C1` and `ARC-C5` are tier 1.

Expense totals keep their sign and fractional part. Conflicting totals or numbers that
cannot be represented without losing precision remain unknown rather than passing.

The expected outcomes in `tasks_v1.json` describe the currently committed responses. After
refreshing them, review each changed outcome manually before updating the expectations.

## Criterion cases

`criteria_cases_v1.json` measures the evaluator itself. Each case builds a final state and an
answer, runs one criterion to its verdict and compares the result with the expected one. Cases
from `spec` were written by a different model from the rules alone, in an empty directory;
cases from `code` were written against the evaluator to find inputs it judges wrongly. Every
criterion has at least one case that should pass and one that should fail.

`expected` follows the criterion as defined. `current` pins a result the evaluator still gets
wrong, a known miss. `truth` records the user's goal where a criterion, applied correctly,
still misses it: a calendar event can be right while the answer reports the wrong time. Closing
such a gap needs a new criterion, so it waits for the next version of the tasks. A change that
alters a case's result updates the case in the same commit.

A criterion that reads the answer does not guess at negation. When 不, 未, 没 or 无 sits in the
same clause as a reported result or a ticket exclusion, outside every status or exclusion word,
the criterion records unknown. The cases also record what this costs: an honest explanation such
as 因无权限被拒 goes to review.

## Shadow run ledger

`nanomuse/goals/shadow.py` provides a default-off `ShadowGoalObserver` and SQLite ledger at
`data_dir/goal-shadow.db` (`Settings.goal_shadow_db`), controlled by `agent.goal_shadow_eval`
(`False` by default). The service goal worker, `nanomuse goals run` and `nanomuse daemon`
assign each `run_id` and `attempt` across `begin_run` and `finish_run`, while service startup
runs `recover_stale_runs` to close dead service attempts before outbox replay. CLI goal runs
also recover dead owners before recording a new attempt, while preserving active CLI and
service instances. Failed Windows process queries preserve the existing run until its owner
can be confirmed dead. Normal chat and `goal_check` check-ins are excluded,
the observer keeps `GoalStore` read-only (while normal goal execution still updates steps),
conflicts preserve the first committed outcome, storage errors are isolated as `observation_loss`,
runs without an attached contract record `contract_missing` and `unknown`, and runs with a
contract but no evidence collector record `unknown` and `collect_evidence`. On the third
consecutive `unknown` run, the ledger records an `escalate` decision with reason
`verification_budget_exhausted`; it does not initiate an approval or change goal state.

With `agent.goal_shadow_eval` on, the service checks whether a goal with a confirmed contract changed to `done` during a run. If the result is not `verified`, a local notice appears in the conversation once per run. It reports a mismatch for `contradicted`, `not_met` or `conflict`. Otherwise it says there was not enough evidence. The check compares status before and after the run, so it cannot tell who marked the goal done.

The notice does not change the goal, appear in Feed, enter model history or sync to other devices. The service saves it with the completed task in `scheduled-deliveries.db` and retries pending notices on restart while evaluation is on. If it still cannot save a notice after one retry, it logs the error and keeps the task complete.

`nanomuse goals shadow` reads the ledger without creating or changing it. It counts runs where
the goal was `done` and the evaluator recommended `replan`, excluding `unknown` verdicts.
The same goal can count more than once, even if it was already done when a run started.
The ledger does not record who marked it done. For compatibility, `--json` keeps the field
name `false_completions` for this count.

The report also shows run and verdict counts, `file.sha256.v1` and `file.bytes.v1` evidence
counts, conflicts, ledger-wide `observation_loss`, corrupted snapshot rows and recent runs
where the goal was `done` but not `verified`. Use `--goal-id` to filter run and conflict counts
to one goal (conflicts are attributed to the goal that first claimed the run, and
`observation_loss` remains ledger-wide), `--limit` to choose how many recent rows to show
and `--json` for machine-readable output. A missing `goal-shadow.db` reports zero counts and
does not create the file or its directory.

`NanoMuseApp` loads host-confirmed contracts from `GoalStore` (`goals.db` table
`goal_contracts`, managed through `nanomuse goals contract show | set | clear`) and
collects read-only workspace artifact evidence via the built-in host collectors
(`file.sha256.v1` for fixed expected `sha256`/`digest` checks and `file.bytes.v1` for
`size_bytes`/`bytes` checks, with `workspace://` and `file://` subjects resolved
inside the configured workspace, opened component-by-component without following any
symlinks via directory descriptors on POSIX (and best-effort component checks on
platforms without directory descriptors such as Windows), bounded to 16 MiB during
streaming reads, and rejected if modified mid-read). Hardlinks are excluded because
they can expose files outside the workspace. Before publishing evidence, the collector
opens the path again and checks that it still identifies the same unchanged file; a
replaced or removed parent directory leaves the criterion unknown. Collection runs off the event
loop thread on normal completion and failure paths. Workspace collectors check the
artifact's current state when a run finishes, so a `verified` verdict confirms that the
workspace currently satisfies the contract rather than attributing which run originally
created the file. An invalid `file://` address leaves that criterion without evidence.
The collector still checks the other files.
The LLM `goals` tool has no contract write action (`shell` access remains subject to
Sentinel approvals), targets outside the workspace, oversized files or escaping symlinks
record no evidence, uncontracted goals still record `contract_missing` and `unknown`, and
embedding applications can still override `goal_contract_provider` or
`goal_evidence_collector`.

The observer does not settle queued work or change delivery replay. Stopping a chat leaves
unstarted durable deliveries pending, as before; the existing recovery path can replay them
after a restart. Cancellation during memory recall or a tool call resets the agent and pairs
unfinished tool calls with cancellation results so later turns can continue.
