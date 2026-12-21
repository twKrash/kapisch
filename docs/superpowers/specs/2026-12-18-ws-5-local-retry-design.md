# WS-5 design: local retry, checkpoint compatibility, carry-forward, interrupted attempts, durable recovery

**Status:** design approved by the owner on 2026-12-18, then amended the same day after an `oracle` pass, a standalone `kapisch-reviewer` pass (13 findings) and further owner decisions (decisions g to k below). A delta review of that revision (10 findings, all folded in) followed; the resulting edits have not been re-reviewed. **Runtime implementation is authorized slice by slice** by the owner (slices 1 and 2 on 2026-12-19; see the [implementation plan](../plans/2026-12-19-ws-5-implementation-plan.md)); later slices need their own go-ahead.
**Baseline:** `main` at `f1b3d2a` (WS-4 v2, PR #93). Sources are cited as of that commit.
**Inputs:** [investigation](../plans/2026-12-12-ws-5-investigation.md) (findings), [WS-4 v2 design](2026-12-03-ws-4-multi-task-design-v2.md) (**V2**), [product design](2026-10-25-kapisch-product-realignment-design.md) (**P**; AC4, section 9 delegated choices). Code is under `core/kapisch_core/`.

## 1. Goal and non-goals

A task that fails or is interrupted can be retried in the same Run under the existing approval. Earlier attempts stay as immutable evidence. The Run completes only when every claim ever published is resolved.

Not in scope: production worker stop/resume or physical workspace binding (WS-11/12); remote reconciliation or external-effect authorization (WS-6); evidence import or materialization; per-attempt worktree provisioning or reset; automatic remediation loops; a general recovery engine; a new persistence architecture; retrying a successful result; continuing failed partial work from a descendant commit.

**No backward compatibility.** No Run exists today, so WS-5 changes the expanded Run format in place: no new format marker, no dual routing, no retained WS-4 Run semantics. Existing WS-4 test fixtures are updated with the change. WS-5 Run roots need WS-5 readers and writers: an older binary must not operate on them, downgrade with live Runs is unsupported, and the unchanged marker does not detect mixed generations. New-code reconstruction enforces the new semantics unconditionally and never infers old versus new semantics from missing fields. The legacy single-task path is untouched by WS-5; whether to retire it later is a separate decision.

## 2. Decisions

| # | Decision | Owner or engineering |
| --- | --- | --- |
| a | New retryable single-task work uses a **one-node expanded Run**. The legacy single-task path is unchanged. | Delegated |
| b | **Three total attempts per logical task**, counting every published claim (including interrupted, cancelled or never-launched ones). Not reset by removing and reintroducing the task. A constant of the expanded format, kept in the contract and code, not in `run.json` or a WorkOrder. | Owner confirmed the number 2026-12-18 |
| c | `retry_of` = exact `{ref, digest}` of `results/<n-1>.json`, same Run and task, only for `n > 1`. | Engineering |
| d | A result names the attempt it closes. For a non-latest attempt the report is compared with the stored result (section 6). Nothing is accepted after Outcome. No evidence-only side stream, no reassignment. | Engineering |
| e | **Kernel** verifies checkpoint and structural facts; **coordinator** authors semantic compatibility inside a gate entry; **adapter** owns terminal and execution facts. No separate assessment record family. | Engineering |
| f | Retry only after a non-success, so a chain holds at most one success. The coordinator accepts exactly the success named by the judged report. Never "latest wins", never automatic. | Engineering |
| g | **No versioning.** The existing `format: multi_task_dag_v1` stays the only expanded-Run identifier (it separates expanded from legacy Runs); WS-5 changes its semantics in place. No creation opt-in. | Owner, 2026-12-18 |
| h | **Local-only** is a required capability, `local_execution_only`, on **every claim including attempt 1**. The kernel adds it to every claim's effective required capabilities (the frozen WorkOrder is unchanged); the adapter is its only producer and declares it `supported` with a non-blank reason, as an assertion about that attempt's execution restriction and not merely an available feature. The coordinator transports it and never manufactures it. It is only as trustworthy as the adapter's declaration; enforcement is WS-11/12. | Owner, 2026-12-18 |
| i | Only `failed` and `interrupted` attempts are retryable. `cancelled` is not, because the kernel cannot tell an operator stop from an adapter cancel. A human who wants to continue removes the task and adds a new task ID under a new approval; no new retry-after-cancel mechanism. Adapter obligation: a known operator stop or unresolved stop intent is never reported `interrupted`; the adapter reports `cancelled`, or leaves the claim open when terminal evidence is unavailable. `interrupted` is reserved for a supported interruption (crash, host loss) with no stop direction. | Owner, 2026-12-18 |
| j | **Clean checkout on every claim**, read or write: no tracked, non-ignored untracked or staged changes outside `.kapisch/` (the existing write-claim check). With a clean tree, the same commit means the same bytes. This is `git status` cleanliness as the repository's `.gitignore` rules see it (machine-global excludes are not consulted); no pull or network operation is involved. Commit equality plus cleanliness establishes the Git baseline, not an identical arbitrary filesystem view: ignored files, submodule materialization and checkout transformations are outside the guarantee, and a task that depends on such inputs is outside the retry guarantee unless the input is a bound governing input. | Owner, 2026-12-18 |
| k | **Exact baseline only.** A retry claim must have the previous claim's `base_commit`. Any other commit, including a descendant, is refused. | Owner, 2026-12-18 |
| l | **UUIDv7 attempt identities** (`uuid.uuid7()`, time-ordered; unique across the Run), so the core requires Python 3.14 or newer. The default generator is trusted; no extra uniqueness work at generation, only the Run-wide check on read. | Owner, 2026-12-19 |

Escalate to the owner only if the work grows to include: treating an unproven host capability as proof of local-only execution or granting external-effect permission; retrying an explicitly revoked task; retrying a successful-but-rejected task with claimed dependents.

## 3. Records

```
tasks/<id>/claims/<n>.json    attempt n: fresh UUIDv7 attempt_id, own output_ref; n > 1 adds retry_of
tasks/<id>/results/<n>.json   attempt n result; binds its claim (existing behavior)
```

- Slot 1 keeps the existing shape (no `retry_of: null`). Every claim's `capabilities` must contain `local_execution_only`.
- Publication stays exclusive (`_multi_task_store.py` `open_for_write`/`publish`; `storage._atomic_write_at(..., replace=False)`): one different record per slot, identical bytes are a no-op while the Run is open, nothing publishes after Outcome.
- **Chain invariants**, enforced by one focused validator used by every consumer: contiguous claims and results; exact integer `attempt_seq` equal to the slot; results only for existing claims; only the last claim may lack a result; every attempt before the last has a `failed` or `interrupted` result; no successor to a success or a cancelled attempt; attempt UUIDs unique across the whole Run (owner, 2026-12-19) and output refs derived from task and UUID; `retry_of` points to the preceding result of the same task with the correct raw-byte digest; a result binds its own claim; at most three claims; every claim carries a valid `local_execution_only` declaration (`supported`, non-blank reason); adjacent claims have the identical `base_commit` (a comparison of persisted values, no Git access); along a task's chain the bound WorkOrder revision and the bound gate slot never move backward.
- The first claim freezes the task entry (existing rule). Later revisions may remove the task but may not change it; history and budget do not reset.

## 4. Retry admission

The coordinator calls a retry request carrying the **expected predecessor** `{ref, digest}` and the expected head binding. Under the existing Run lock (no second lock protocol) the kernel checks, then publishes exactly one claim, or nothing:

1. Expected predecessor and head equal the actual current ones. Otherwise refuse; never retarget implicitly.
2. Task is in the head WorkOrder with an entry equal to the one the first claim bound.
3. The last claim has a result of `failed` or `interrupted`. An open claim with no result blocks retry; silence never means stopped. `cancelled` and `succeeded` are refused.
4. Run not closed; fewer than three claims so far.
5. Ordinary claim readiness except `ALREADY_CLAIMED`: head decision not superseded, scope, governing inputs, capabilities, dependency eligibility, issue lineage, occupancy. A failure alone never requires a new HumanDecision; reassessment applies after governing changes, and a new decision when authority no longer covers the work.
6. **Checkpoint:** the retry claim's base commit equals the previous claim's `base_commit` exactly, (also enforced on replay), and the target WorkOrder's governing-input checks are satisfied at that commit. Reassessment may authorize a change of authority or input bindings that the checkpoint can satisfy (section 5); it cannot override a governing file whose digest the checkpoint's bytes cannot satisfy. Ancestry is never used.
7. **Clean checkout** (decision j). Failed partial work is preserved and never reset or cleaned; the retry restarts the task from a clean checkout (existing or linked worktree) at the checkpoint and does not continue the partial work.
8. **Local-only** (decision h): the new claim and the predecessor claim both carry a valid `local_execution_only` declaration, validated by the same rule at first claim, retry and replay. A failed result is never evidence of no remote effect; ambiguous effect belongs to WS-6. A caller-supplied `local_only` flag is not accepted.

Claim publication is not idempotent (it generates a UUID). After a lost response the coordinator discovers the existing claim; it never issues another or relaunches the worker.

## 5. Carry-forward and compatibility

- **Normal path** (same commit, unchanged bindings): no new record. The previous claim, its result and the retry claim carry everything.
- **Changed bindings** (approval, applicability or governing inputs differ from those bound by the failed claim's WorkOrder): the coordinator adds a conditional `carry_forward` object to a gate entry: purpose (`retry_checkpoint` or `reuse_result`), source result ref and digest, target WorkOrder ref and digest, verdict and a non-blank reason. The judged report names the source result and target WorkOrder. Existing bindings are reused where they already identify these facts. It never carries a commit: the baseline is always exact. If a governing file's digest at the head differs from the one the failed claim's WorkOrder bound, the checkpoint cannot satisfy it and no assessment can make the retry admissible; the path is a new task ID under a new approval.
- The kernel validates structure: original claim/result pair, both WorkOrders and their decision/applicability bindings, frozen task equality, applicable authority.
- Missing, negative, stale, wrong-purpose or mismatched assessment blocks the reuse; omission is never positive.
- A `retry_checkpoint` assessment may sit on a gate entry that stays **ineligible**; it never accepts the failed result.
- **Reuse of existing successes** is also governed, for every Run: a dependent claim, gate eligibility and final completion each require a current `reuse_result` assessment when relevant bindings changed since the success. This closes today's bypass where an old accepted result releases a dependent after authority or inputs changed. Historical claims stay valid under the bindings they recorded.
- Currentness is prospective: an open claim finishing after a revision is assessed in a later report and gate, not at revision publication.
- Producer chain: report, then coordinator gate assessment, then kernel retry claim, dependent claim or Outcome. No circular producer, no pending record. A crash before the assessment leaves the work blocked and reconstructible.
- **Historical replay.** A retry or dependent claim that consumes an assessment binds the gate that carries it through the existing `gate_ref`/`gate_digest` claim fields. One shared validator replays every such consumption edge as it was consumed (original WorkOrder, predecessor result, judged report, assessment purpose, historical gate decision), independent of current eligibility. A later gate or revision never invalidates a legitimate historical claim; current admission and completion separately validate current authority.
- Live Git checks run at admission only. Replaying a completed Outcome validates the persisted binding, not mutable Git state.

## 6. Results, report, gate, Outcome, closure

- `record_attempt_result` takes an explicit attempt/claim binding (ref and digest) and validates it **before** collecting evidence or outputs. An ambiguous report is never resolved to the latest attempt. For a non-latest attempt the call is an acknowledgement: the report fields are compared with the stored result, a match returns it unchanged and a mismatch is refused, and evidence and outputs are never recollected (a stale call must not record attempt 2's workspace facts as attempt 1's). The latest attempt keeps today's behavior: identical replay is a no-op, changed evidence conflicts.
- Report accounts every attempt in order (status, result ref and digest, evidence); a failed attempt 1 followed by a missing attempt 2 is representable. Evidence citations may reference any attempt's result. Report lag is per attempt.
- Gate: the coordinator accepts one exact succeeded, compatible, clean result per task; all other attempts remain accountable evidence. A superseding HumanDecision and a gate withdrawal are different transitions; both are prospective and neither authorizes retrying a success.
- Outcome is computed from the selected result and is incomplete while any published claim lacks a result, withdrawn eligibility or an open issue remains. A later success cannot hide an earlier unresolved claim. Removing a task does not release an unresolved claim.

## 7. Recovery view

`multi_task_status` adds, per task and from persisted records only, `retry_eligible`, the blocker and the next action. The first matching row wins:

| Order | Persisted state | Blocker | Next action |
| --- | --- | --- | --- |
| 1 | Outcome published | closed | none |
| 2 | task has no claim | `retry_eligible: false`; not a retry | not in head: none (removed). In head: first-claim readiness as today |
| 3 | latest claim has no result (also for a removed task) | `open_claim` | adapter records a terminal result; occupancy and closure refusal persist |
| 4 | task not in head WorkOrder | removed | none |
| 5 | latest result `succeeded` | not retryable | report, gate and selection as today |
| 6 | latest result `cancelled` | `cancelled` | human: remove the task and add a new task ID under a new approval |
| 7 | three claims published | `exhausted` | human: remove via revision with a new unused approval (does not replenish the budget) |
| 8 | decision superseded, out of scope, or inputs not covered | `authority` | applicability reassessment, or a new HumanDecision when authority no longer covers the work |
| 9 | head binds a different digest than the failed claim's WorkOrder for the same governing path | `inputs_changed` | human: remove the task and add a new task ID under a new approval |
| 10 | open gate issue, or a dependency not eligible | existing readiness reason | as today |
| 11 | `assessment_required` (see below) and no current positive assessment | `assessment` | see the assessment rule below |
| 12 | none of the above | none, `retry_eligible: true` | coordinator retry request, subject to live preflight |

**Assessment rule.** `assessment_required` holds when the head's decision ref/digest, applicability ref/digest or governing-input set differ from those bound by the source claim's WorkOrder. An assessment counts only if it names the exact source result, the purpose `retry_checkpoint` (or `reuse_result` for a dependency's success) and the head WorkOrder as target. Then: no current report, or a current report whose gate slot is already occupied by a gate without the assessment, means publish a new report and then a new gate (published gates are immutable); a current report not yet gated means the coordinator publishes a gate with the assessment; a current negative assessment is a human action (remove the task and add a new task ID); a current positive assessment continues to row 12. The same distinction applies when a dependency's historical success needs `reuse_result`.

Persisted status states "eligible, subject to preflight". Live checkout cleanliness, Git object availability, the exact-commit match and adapter capability are checked at admission, not derived from persisted authority. Eligibility is evaluated for the original checkpoint only. Status reads take one consistent snapshot under the existing short Run lock.

## 8. Implementation slices (each independently reviewable; authorized slice by slice)

| # | Slice | Touches |
| --- | --- | --- |
| 1 | Contract; first-claim producer and format policy (attempt limit, `local_execution_only` on every claim, clean checkout on every claim); update existing WS-4 fixtures and tests | `core/contracts/task-first.md`, `_multi_task_execution.py`, `_multi_task_records.py`, tests |
| 2 | Attempt history and replay validation (new focused module) | `_multi_task_store.py`, `_multi_task_snapshot.py`, `_multi_task_records.py` |
| 3 | Attempt-addressed result recording | `_multi_task_execution.py` |
| 4 | Attempt-aware report, gate, Outcome, closure | `_multi_task_aggregation.py`, `_multi_task_gate.py`, `_multi_task_status.py`, `_multi_task_outcome.py` |
| 5 | Carry-forward and compatibility, including historical replay (new focused module) | gate entry schema, `_multi_task_outputs.py`, `_task_governing_inputs.py` |
| 6 | Retry transition | `_multi_task_execution.py`, `_multi_task_status.py`, `multi_task.py` |
| 7 | Recovery view and conformance matrix | `_multi_task_status.py`, `_multi_task_outcome.py`, `tests/core/test_multi_task_*` |

Order matters: the public retry transition (6) lands only after slices 2 to 5 make every consumer reject malformed histories and understand attempt-aware completion. Slices 2 to 5 test with valid and invalid fixtures built by private test helpers, and the same histories are round-tripped through the public API once slice 6 lands. The store, records and status modules are already about 314 to 333 lines (review trigger ~350); put history and compatibility validation in new focused modules instead of growing them.

## 9. Acceptance matrix

Deterministic adapters; every scenario ends with a cold-restart check that reproduces `multi_task_status` and `validate_outcome` (the success, or the exact missing-Outcome error before closure).

| # | Scenario |
| --- | --- |
| E1 | Fail then succeed: attempt 1 records and output untouched, WorkOrder and decision bytes unchanged, no new HumanDecision, explicit report and gate before a dependent releases |
| E2 | Write task partial work: naive retry in the dirty checkout refused; retry from a clean linked worktree at the same commit succeeds and restarts the task; the failed partial work stays preserved and is not continued; original tracked, untracked and staged partial work unchanged (compare work files, not `.kapisch/` or Git administrative files) |
| E3 | Three attempts failed, interrupted, succeeded: every link, UUID, output ref, report citation and selected digest valid |
| E4 | Open claim without result: refused, blocker shown; after `interrupted` only that blocker clears, all other preconditions still apply |
| E5 | Checkpoint: same commit passes; a different commit (including a clean descendant, divergent or missing object), stale staged governing input, dirty original, a removed or different-repository supplied checkout, occupancy collision all refused with stable errors and no write. A clean linked worktree of the same repository at the same commit is allowed (E2), and a removed original worktree with a surviving valid checkout is not by itself a history-validation failure. Changed claimed-task content fails at revision publication, tested separately |
| E6 | Authority: superseded decision refused; same-decision reassessment with compatible inputs; an authority-only change; a same-path, different-digest governing change that no assessment may admit (new task ID required); fresh approval; unrelated revision; out-of-scope task refused before its first claim (a claimed task's entry is frozen and the applicability producer rejects blocking verdicts, so scope cannot change afterwards). Check what the current applicability producer can persist before assuming each case |
| E7 | Exhaustion: the third claim is allowed and its failure recorded; the fourth claim request is refused. Removal through a revision with a new unused approval and a nonempty DAG unblocks the Run but does not replenish the budget (reintroducing the ID keeps exhaustion); removal does not release an unresolved claim. Separate fixtures for open tip versus resolved chain |
| E8 | Local-only: a first claim without `local_execution_only` is refused; a retry whose predecessor lacks it is refused; unknown, contradictory or non-`supported` declarations are refused; a caller-supplied flag is ignored; ordinary local retries call no reconciliation. Every case is checked at publication and at restart (predecessor and closed Outcome included), with a WorkOrder that never mentions the capability |
| E9 | Result replay and late results, four separate cases for a named old attempt while the Run is open: exact replay is a no-op; a conflicting report is refused; a report naming no attempt, or an ambiguous one, is refused; after Outcome every publication is refused. A non-latest attempt is checked against its stored result without recollection (section 6). A truly outstanding attempt 1 prevents attempt 2 |
| E10 | Supersession versus gate withdrawal tested separately; an already-claimed dependent keeps its binding, a new dependent is refused |
| E11 | Crashes: after claim before launch (open claim, adapter may report `worker_invoked: false`); lost claim response recovered not regenerated; result before report; gate before Outcome; identical republish idempotent; changed evidence conflicts; closed Run refuses |
| E12 | Two coordinators race on the same expected predecessor: one claim, one UUID, no slot 3, no duplicate launch entitlement |
| E13 | Cold restart at every boundary of E1 |
| E14 | Single-task retry via a one-node Run; the legacy single-task path and consumed `dispatch-claim.json` behave as today. Routing as today: a canonical legacy reference keeps legacy behavior even with the marker present; a revisioned reference requires the exact marker and a valid expanded envelope; no shape-based fallback |
| E15 | Malformed history: gap, boolean or mismatched sequence, orphan result, unresolved interior claim, duplicate UUID or output, wrong parent ref or digest, successor to success or to a cancelled attempt, result switched between claims, a fourth slot, a retry bound to an earlier WorkOrder revision than its predecessor, a backward gate binding, a claim with a missing, malformed, unsupported or blank-reason `local_execution_only` declaration, a different `base_commit` between adjacent claims (also with a positive assessment, a descendant-shaped fixture, a later revision and a published Outcome) |
| E16 | Revision versus retry: retry then removal; revision then stale retry refused; reintroduction keeps the first-claim freeze and exhaustion |
| E17 | Historical success after authority or applicability change: no, stale, incompatible, compatible `reuse_result` assessment, at dependent admission and at final completion |
| E18 | Retry of a failed dependent after predecessor withdrawal; direct, transitive, run-wide and unrelated issues; independent branches progress; retry of an already successful predecessor refused |
| E19 | Report lagging behind a retry; old gate plus newer ungated report; differing final attempt list; any publication after Outcome |
| E20 | Negative authority: unsupported capability, `cancelled` attempt refused, human continuation through a new task ID under a new approval, adapter classification fixtures (ordinary interruption, operator stop then disappearance never reported `interrupted`, cancellation without launch, unresolved vanished worker), scope violations kept on failed attempts, malformed assessment, no duplicate HumanDecision for ordinary retry |
| E21 | Historical gate replay: gate G1 carries the assessment, a claim binds G1, a later gate G2 supersedes; restart validates the claim against G1. A claim bound to a valid gate that lacks the required assessment is rejected, also after a later revision and after a closed Outcome |
| E22 | Clean checkout on every claim: a read claim in a dirty checkout is refused (this changes today's behavior); a clean linked worktree at the same commit passes; changed tracked or untracked read input with the same HEAD is refused; ignored-but-consumed input and submodule or checkout-transformation differences at the same HEAD are outside the guarantee and documented, not detected; clean read/read sharing and exclusive writes keep working |
| E23 | Recovery table: a fresh one-node Run and unclaimed ready or blocked tasks are never retry-eligible; removal of a task with an open initial claim and with an open retry keeps the adapter action, occupancy and closure refusal, and completes after the result, report and gate; a current report whose gate slot holds a gate without the assessment gives a new report, not a gate overwrite; a negative assessment; an unrelated later revision; an outdated assessment target; cancelled at slot three reads `cancelled`, not `exhausted` |

## 10. Not verified

No tests run; every scenario is a design expectation. Real adapters and remote state are not verified. The oracle and the reviewer did not execute races or crash injection. Exact error names and the exact `carry_forward` schema are left to implementation. The amendments in this revision (decisions g to k, section 7 table, E22) have not been reviewed.
