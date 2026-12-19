# WS-5 implementation plan

**Status:** slice 1 done (commit `31d70dc`), slice 2 done (commit `f94b679`), slice 3 in progress (implemented, under review, not committed). All slices ship on one branch as one PR (owner, 2026-12-19). Each later slice starts only after its own owner go-ahead.
**Governing design:** [WS-5 design](../specs/2026-12-18-ws-5-local-retry-design.md) (decisions a to l, sections 3, 8, 9). This plan records order, scope and the engineering choices made while implementing; it does not change the design.

## Slices

| # | Slice | State |
| --- | --- | --- |
| 1 | Contract; local-only declaration and clean checkout on every claim | done |
| 2 | Attempt history and replay validation | done (`f94b679`) |
| 3 | Attempt-addressed result recording | in progress |
| 4 | Attempt-aware report, gate, Outcome, closure | planned |
| 5 | Carry-forward and compatibility, historical replay | planned |
| 6 | Retry transition (first producer of claims 2 and 3) | planned |
| 7 | Recovery view, conformance matrix, locked status snapshot | planned |

## Slice 2: attempt history and replay validation (done, `f94b679`)

**Goal.** Every reader reconstructs a task's attempts from persisted records alone and refuses a malformed chain. No producer of a second claim exists until slice 6, so chains are exercised with hand-built fixtures.

**Choices** (reviewed by an `oracle` and a standalone `kapisch-reviewer` pass on 2026-12-19; owner confirmations in brackets):

- **Representation.** `TaskRecords.attempts` is a tuple of `Attempt(claim, result | None)`. The single `claim` and `result` attributes are gone; callers pick `first_claim` (freeze rule) or `tip` (open claim, occupancy, status) explicitly. There is no "latest wins" acceptance API.
- **Validator.** New module `_multi_task_attempts.py`, between the schema and the records modules. It takes narrow persisted inputs (Run paths, tasks, revisions), reads no Git, report or gate, and runs inside `load_history`, so status, claims, results, revisions, `validate_run` and Outcome all get it. It owns claim and result shape, chain rules, the attempt-id format and `claimed_task`.
- **Loading.** `load_tasks` enumerates `claims/` and `results/` with `load_numbered` (contiguous from 1, strays refused, a result beyond the claims refused). A `claims/2.json` was refused before; it is now a valid second slot.
- **Identity.** Attempt IDs are UUIDv7 from `uuid.uuid7()` and unique across the whole Run. The core requires Python 3.14 or newer [owner]. The default generator is trusted [owner]; only the read-side Run-wide check enforces uniqueness.
- **Claim shape.** Slot 1 keeps its exact field set. Later slots add exactly `retry_of = {ref, digest}`. `attempt_seq` is an exact integer equal to the slot on claims and results (`True` and `1.0` no longer pass). The limit of three is the code constant `MAX_ATTEMPTS`.
- **Gate bindings.** History checks the shape and order of a claim's gate binding (both null, or a Run-local gate ref with a SHA-256 digest; slots never decrease, no gate counts as 0). That the bound gate exists and judges its own report stays in the status snapshot, now for every claim, not only the latest [owner: simple check in history].
- **Interim boundary.** After validation, `load_history` refuses any history with more than one attempt in a task (`multiple attempts per task are not supported yet`). The still single-attempt consumers (result recording, report, gate, Outcome) therefore never see a second attempt. Each of slices 3 to 6 removes the part of this boundary its consumers no longer need; slice 6 deletes `require_single_attempts`.
- **Contract.** The machine-checked producer map keeps `claims/1.json` and `results/1.json`. Rows for later slots are added in slice 6, when the retry transition exists to own them. Prose in `task-first.md` documents the chain rules now.

**Out of scope.** Retry publication, attempt-addressed results, attempt-aware report, gate and Outcome, carry-forward, the recovery view, live admission checks, and the unlocked status read (tracked for slice 7).

**Verification.** `tests/core/test_multi_task_attempts.py` (one mutation per rule on an otherwise valid chain, with downstream digests recomputed; the guard through status, claim, result and revision with a no-write check), store slot tests, the contract and import-layer tests, then the full core suite and `code-gates`.

## Python 3.14

The core package now requires Python 3.14 (`core/pyproject.toml`), and the `ci` job runs on 3.14. The `kapisch-validation` plugin still declares 3.11 and keeps its Windows CI job on 3.11; its Linux steps in the `ci` job now run on 3.14 as well.
