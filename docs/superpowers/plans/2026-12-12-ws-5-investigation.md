# WS-5 investigation: local retry, checkpoint compatibility, carry-forward, interrupted attempts, durable recovery

**Status:** findings and open questions only. This is not a design and authorizes no runtime work. The owner approved the resulting design on 2026-12-18: see the [WS-5 design](../specs/2026-12-18-ws-5-local-retry-design.md). Runtime work still needs separate authorization.
**Baseline:** `main` at `f1b3d2a` (WS-4 v2, PR #93). Tracker row: WS-5, `TODO`, depends on WS-1 (bounded foundation merged; the tracker row remains `PARTIAL / IN PROGRESS`).
**Verification:** findings were checked by the parent and independently by an `oracle` pass (source, spec and test inspection plus read-only GitHub reads). No test suite was rerun.

References: **P** = [product design](../specs/2026-10-25-kapisch-product-realignment-design.md); **V2** = [WS-4 v2 design](../specs/2026-12-03-ws-4-multi-task-design-v2.md). Code paths are under `core/kapisch_core/`.

**Governing requirement:** AC4 (P:94, 259): in-scope retries use fresh attempt IDs and output locations, preserve failed work, reject stale checkpoints, and never reset shared work. Checkpoint identity and compatibility, bounded retry mechanics, schemas and producers are delegated engineering choices (P:285-300). Escalate only changes to product intent, approved scope, human authority, security boundaries, external-effect permissions, or a material architectural trade-off unresolved by approved requirements.

## 1. What WS-4 v2 already gives WS-5

- **Fresh identity and output location.** `claim_task` generates a UUIDv4 `attempt_id` and a distinct `output_ref` per claim (`_multi_task_execution.py:86-102`). The kernel never overwrites earlier **records** (immutable publication, `_multi_task_store.py:150-171`). Worker output bytes are not themselves immutable records: persisted-history validation does not rehash them (V2:322-325), but a repeated result call recomputes evidence and conflicts if the bytes differ (`tests/core/test_multi_task_execution.py:330-341`).
- **Reserved slot.** Claims and results live at `claims/1.json` and `results/1.json` with `attempt_seq: 1`; V2:156-158 reserves the numbered layout for later WS-5 slots.
- **Claimed-task freeze.** A claimed task may be omitted from a later revision; if present, its entry must stay canonically identical to the entry its claim binds (`_multi_task_records.py:203-216`; V2:207-210). Frozen structure alone is not checkpoint compatibility.
- **Authority re-check at claim.** `claim_task` re-validates head decision, scope, governing inputs, capabilities and dependency eligibility (`_multi_task_status.py:113-131`; `_multi_task_execution.py:71-77`). These are reusable checks, not an existing retry or checkpoint validator: nothing compares a prior attempt's checkpoint with a retry target.
- **Cold restart.** State is rebuilt from persisted records (`_multi_task_snapshot.py:241-252`; `_multi_task_outcome.py:68-83`; `tests/core/test_multi_task_acceptance.py:118-143`). The cited test follows a successful attempt, not an interrupted retry.

## 2. Gaps WS-5 must close

1. **Single slot is hard-coded** (`_multi_task_store.py:68-70,303-320`; `_multi_task_snapshot.py:72-81`; `_multi_task_status.py:124-125`). `TaskRecords` holds one claim and one result, and `ALREADY_CLAIMED` refuses any second claim.
2. **A failed task is a dead end.** The gate accepts `eligible` only for a `succeeded` result (`_multi_task_gate.py:65-81`; `_multi_task_status.py:216-222`), so a `failed`, `interrupted` or `cancelled` task blocks its dependents and the Outcome while retained in the head. Removing it needs a revision bound to a new unused approval (`_multi_task_records.py:250-276`) and does not release an unresolved claim (`_multi_task_status.py:172-181`; V2:433-440). AC4 says an in-scope retry needs no new approval *solely because an attempt failed*; reassessment after governing changes, and a new decision when existing authority no longer covers the work, still apply (P:82-83, 94, 225).
3. **Attempt-aware reports, gates and Outcome.** Numbered slots are not enough:
   - report status is a single monotonic path `not_started → missing → terminal` (`_multi_task_aggregation.py:60-61,134-161`), which does not fit failed attempt 1 followed by missing attempt 2;
   - report evidence citations are limited to the one current result (`_multi_task_aggregation.py:164-175`);
   - gate reconstruction assumes exactly one persisted result (`_multi_task_snapshot.py:223-238`);
   - Outcome computation copies one claim/result pair (`_multi_task_outcome.py:24-50`).

   Needed: explicit result selection (the coordinator selects a compatible, clean succeeded result under the applicable gate policy; all other attempts remain accountable evidence), accounting for failed, superseded and missing attempts, and closure checks over every published claim. A later success must not hide an earlier unresolved claim, withdrawn eligibility or open issue (V2:412-415, 433-440).
4. **Dirty workspace.** A write claim is refused if the source checkout has tracked or non-ignored untracked changes outside `.kapisch/`, or staged changes outside `.kapisch/`, relative to the HEAD being claimed (this does not establish compatibility with an earlier attempt's checkpoint) (`_multi_task_execution.py:80-85`; `_multi_task_outputs.py:61-121`). Refusal alone is not an AC4 retry. WS-5 must show a safe retry from a verified compatible Git checkpoint or durable handoff while preserving failed partial work. Another logical `workspace_id` alone gives neither cleanliness nor isolation. Physical provisioning stays with the harness; portable tests can use existing linked worktrees (`core/contracts/task-first.md:22`). P:90 rejects default per-attempt worktrees.
5. **Stuck and interrupted claims.** An open claim retains occupancy until a terminal result is recorded (`_multi_task_execution.py:44-55`). The kernel validates only the report shape and terminal status (`_multi_task_execution.py:105-117,120-162`; `tests/core/test_multi_task_execution.py:285-291`). That a vanished or never-launched worker is reported `interrupted` or `cancelled`, and a never-launched one with `worker_invoked: false`, is adapter responsibility (V2:293-302), not an enforced kernel correlation. Production stop proof is WS-11/12 (V2:293-303). A missing process or session result is never evidence of stop or of no effect (P:101, 237); WS-5 tests must show an unresolved claim is not relaunched on silence.
6. **No retry-recovery next-action semantics.** `multi_task_status` already reports task states, blockers, `ready`, `awaiting_aggregation`, `awaiting_gate`, completion and closure (`_multi_task_status.py:280-314`). Missing: retry eligibility, checkpoint compatibility and exhaustion, reconstructed after restart.
7. **Carry-forward belongs to WS-5 and is now listed in its tracker row.** V2:79-85 and V2-8 (V2:587; WS4D-013) defer carry-forward assessments after authority/applicability changes to WS-5. The v1 proposal's D4 required coordinator assessment of the original claim/result, structural equality, changed inputs/authority and semantic compatibility (`specs/2026-11-10-ws-4-multi-task-evidence-design-proposal.md:788-792`). The deferral requires resolving those semantics with a persisted, explicitly produced compatibility authority; it does not require restoring the old assessment-record architecture. The tracker WS-5 row now names it.
8. **Legacy single-task path.** It is deliberately one-shot (`core/contracts/task-first.md:3`; `task_contract.py:182-211` refuses consumed allocations and an existing `dispatch-claim.json`). AC4 is not restricted to multi-task Runs (P:94, 259), and V2's "legacy unchanged" rule governs WS-4, not WS-5 (V2:10-19). Cross-Run restart is not retry under the same Run-local approval (`task-first.md:27-33`).

## 3. Candidate approaches (not decided)

- **Checkpoint.** The prior claim's `base_commit`, the bound WorkOrder inputs and the frozen task entry are candidate identity ingredients, not a compatibility proof. The design must define how a retry target is tied to that checkpoint, how changed inputs and authority are assessed, and how the validated result survives cold restart. Notes: `require_ancestor` runs when recording a write result, not when admitting a retry (`_multi_task_execution.py:153-159`); ancestry alone does not prove that a different target is a compatible retry baseline; governing inputs are checked against HEAD, index and working-tree bytes (`_task_governing_inputs.py:63-79`); final outputs are path/hash facts, not a materializable handoff package (V2:325-328).
- **Records.** Use the reserved numbered layout. Each later claim binds the immediately preceding result ref and raw-byte digest (`retry_of`). Exclusive slots prevent replacement; reconstruction must separately reject gaps, orphan results, invalid parent bindings, unresolved intermediate attempts and successors to non-retryable results, and admission must reject stale predecessor requests under the Run lock. Keep new record types minimal; v1 showed that many record types create crash windows (V2 §1).
- **Selection.** The coordinator may select one exact compatible, clean succeeded result under the applicable gate. All attempts remain accountable evidence. Lag, supersession, withdrawal and the compatibility checks needed before a historical success can release new work must be defined.
- **Retry authority.** No new HumanDecision solely because an in-scope attempt failed. The kernel never retries on its own; the coordinator requests it, and the claim passes the same checks as the first claim.

## 4. Owner questions: resolved from existing specs vs. remaining

| Question | Status |
| --- | --- |
| Carry-forward in WS-5? | **Answered:** yes (V2:79-85, 587). Tracker row updated. |
| Evidence a retry after `interrupted` requires | **Phase boundary answered:** the portable model trusts the adapter's recorded result; production stopped-worker proof is WS-11/12 (V2:293-303). |
| Retry limit and its source | **Delegated engineering choice** (P:292, 300): define bounded mechanics and exhaustion behavior; no spec mandates a number or field. |
| Worktree retry in core | **Responsibilities answered:** harness provides workspaces and checkouts; physical binding is WS-11/12; portable linked-worktree retry can be demonstrated without production provisioning. |
| Legacy single-task path | **Decided in the approved design:** new retryable single-task work uses a one-node expanded Run; legacy Runs stay one-shot. Migration, host cutover or changed legacy authority still needs separate scope approval. |
| WS-6 boundary | **Behavior answered:** WS-5 covers positively identified local retry. A failed, interrupted or missing result does not show that no remote effect occurred, so the design must state the supported local-only boundary and refuse unsupported ambiguous-effect retry. WS-6 owns outcome queries and scoped authorization for ambiguous remote effects (P:115-117, 231-233, 261). |

**Former open design questions:** answered as delegated engineering choices in the [approved design](../specs/2026-12-18-ws-5-local-retry-design.md) (assessment producer, selection, crash and republication behavior, late results, three-attempt bound).

## 5. What WS-5 requires

A bounded portable retry/recovery contract that:

1. creates fresh attempts and output locations under unchanged applicable in-scope authority, without treating failure itself as grounds for reapproval;
2. verifies a compatible Git checkpoint or durable handoff, and rejects stale, missing or unverifiable compatibility;
3. preserves prior records, evidence and failed partial work, and never cleans or resets shared or user-owned work;
4. resolves carry-forward after relevant input or authority changes;
5. makes reports, gates, dependencies and Outcomes attempt-aware, with explicit result selection and complete accounting;
6. keeps unknown or open claims blocked until resolved, never inferring a stopped worker or absent effect from silence;
7. reconstructs durable retry eligibility, blockers and next action from validated persisted authority after restart, distinguishing these facts from live Git, workspace and capability preflight;
8. proves the above with focused deterministic-adapter tests, including negative, stale, concurrent and crash-boundary cases.

It does not require production stop/resume control, remote-effect reconciliation, evidence-import machinery, a general recovery engine, or a new persistence architecture.

## 6. Next step

Per the repository `AGENTS.md`, Kapisch must not be used to plan or implement Kapisch work. The design is written as plain docs: [WS-5 design](../specs/2026-12-18-ws-5-local-retry-design.md), approved by the owner on 2026-12-18. The standalone `kapisch-reviewer` may review it. Neither this note, the WS-4 merge nor the design approval authorizes runtime changes.
