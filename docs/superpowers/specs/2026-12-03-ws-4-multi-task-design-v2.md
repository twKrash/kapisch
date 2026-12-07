# WS-4 Multi-task WorkOrders — Simplified Design (v2)

Date: 2026-12-03 (revision 6: replays revision rules on stored history; binds claim gates and trigger refs)

This document supersedes the [2026-11-10 WS-4 design](2026-11-10-ws-4-multi-task-evidence-design-proposal.md)
from PR #87 for the v2 worktree.

## Implementation readiness and authorization

**Owner-approved on 2026-12-03:** the v2 spec and plan. V2-1 and V2-2 are explicit
product decisions; V2-3 through V2-13 are accepted engineering defaults (§9).
Escalate a required change instead of editing the frozen spec or plan mid-task.

This section and its §9 decision table are the source of truth for approval and
implementation permissions. The plan and handoff link here instead of restating them.
Implementation starts in the fresh session launched by the owner. Commits, pushes,
PRs and merges require separate owner authorization. Do not change legacy single-task
behavior, Pi/plugin sources, generated files, the V3 package validator, or the old
worktree (reference only).

For final implementation-readiness review, provide the **spec, plan and handoff**
from the same revision or explicitly identified worktree snapshot. The reviewer lists
what it actually read and any missing inputs, and checks that permissions, scope and
required verification agree. If any document is missing, report only the narrower
review that was completed, not that the bundle is ready for implementation. See
[reviewer follow-up #92](https://github.com/twKrash/kapisch/issues/92).

## 1. Why a v2

The local implementation of the approved design (branch `feat/ws-4-multi-task`, not
committed) added 30 production modules (12.5k lines) and 18k test lines. The
single-task kernel it sits on is about 1.7k lines. Two independent standalone reviews
on 2026-12-03 (design WS4D-001…018, code WS4C-001…020) agreed on four problems:

- **Too many records.** The design defines about 28 record types; the WS-4
  requirements need about 9. Most of the extra machinery belongs to other
  workstreams:
  - retry and carry-forward: WS-5;
  - steering and workspace identity: WS-11;
  - evidence import: WS-13;
  - harness content security: adapters.
- **The extra records create crash windows.**
  - A crash between the claim decision and the claim record blocks the task
    permanently (WS4D-002).
  - A reservation becomes a refusal only if the harness calls a restart function
    (WS4D-003).
  - A crash between a WorkOrder and its assessment blocks admission (WS4D-011).
- **Requirements the design does not cover** (WS4D-007/008/009):
  - the content of the AC3 aggregation report;
  - a `cancelled` status;
  - any way to compute which tasks are ready.
- **Code quality** (WS4C-001…019, WS4D-017):
  - one import cycle spanning 19 modules;
  - four separate immutable-publish primitives;
  - about ten copies of history loading;
  - tests that mostly exercise private helpers;
  - in-lock race branches that no test executes;
  - the design was changed while it was being implemented.

v2 keeps what both reviews called sound (§8) and cuts the rest down to the governing
requirements.

## 2. Governing requirements (unchanged)

- **Tracker WS-4 row:** WorkOrder DAG with dependencies; parallel-ready scheduling;
  task and attempt identity; the aggregation barrier (AC3); AC2 task-level bindings
  (in-scope DAG tasks proceed without per-task approval, out-of-scope work blocks).
- **Product spec:** §5.1.5–6, §5.2, §5.7 (cold restart, one owner per authority
  field, no producer chains, no extra authority protocols, no recovery framework),
  §6.2, §6.6, AC2, AC3, AC8.
- **WS-2:** decision, applicability and supersession semantics stay normative and
  unchanged.
- **Phase 1:** deterministic or test adapters only; no host identity in core records.

Out of scope, with the owning workstream:

| Concern | Owner |
| --- | --- |
| Retry, fresh attempts after failure, checkpoint compatibility, carry-forward | WS-5 |
| Remote side effects | WS-6 |
| Review-lens gates and exceptions | WS-3 |
| Reusable conformance | WS-10 |
| Production adapters, steering live workers, binding a physical workspace to a claim, proof that a worker stopped | WS-11/12 |
| Evidence import, keeping copies of bytes in the Run | WS-13 |
| Resume notes, integration methodology | WS-14 |

## 3. Format routing (kept from PR #87)

**Envelope.** An expanded Run has a `run.json` containing exactly
`{run_id, format: "multi_task_dag_v1", workorder_ref: ".kapisch/runs/<run_id>/workorders/1.json"}`.
It is immutable and carries no digest and no mutable state.

**Routing rules.** The Run decides the format first:
- The exact format marker plus a revisioned `workorder_ref` selects expanded
  validation.
- A canonical legacy `workorder.json` stays v1 even when the marker is present
  (D6(A)).
- A revisioned ref whose marker is missing or wrong fails closed.
- The format is never inferred from the WorkOrder's shape. A failed expanded
  validation never falls back to v1.

**Entry points.**
- `validate_dispatch`, `claim_dispatch` and `validate_acceptance` reject expanded
  Runs.
- `validate_run` returns the validated envelope and the structurally validated head
  WorkOrder. The head is `None` until revision 1 exists.
- `validate_outcome` routes expanded Runs to §4.7.

**Location and isolation.**
- Runs stay at `<state_root>/.kapisch/runs/<run_id>/`.
- Expanded Runs live only in isolated deterministic/test roots (D7(A)). Sharing state
  with legacy Pi discovery needs a WS-11 guard first.
- To continue a Run, the harness persists an explicit Run reference. The kernel never
  scans for a Run and never allocates a replacement.

## 4. Records

Every record is immutable. One store helper publishes all of them:

- It walks directories with `storage._open_dir` and writes with
  `storage._atomic_write_at(replace=False)` (fsync, then link without replacing).
- It runs under the Run lock (§6).
- Check order (V2R-107): the closed check runs first. Once `outcome.json` exists
  **every** publication is refused, including a byte-identical retry. Publishing the
  same canonical bytes is a no-op only while the Run is open; publishing different
  bytes fails.
- Refs are relative to `state_root` and confined to `.kapisch/runs/<run_id>/`.
- Digests are SHA-256 over raw bytes (`_load_with_digest`).
- Helper scratch files named `.<name>.<hex>.tmp` are ignored.
- Any other unexpected entry, any symlink, and any malformed record fails closed.

How each directory is read:

| Directory | Slot rule |
| --- | --- |
| `decisions/` | Keyed by ID (WS-2 rules). |
| `applicability/`, `workorders/`, `aggregations/` | Numbered and contiguous from `1`. A gap fails. |
| `gates/` | **Sparse.** `gates/<n>.json` judges `aggregations/<n>.json`, which must exist. The latest gate is the highest `n`. A new gate's `n` must be higher than every existing gate's. |
| `tasks/<task_id>/` | May contain only `claims/1.json`, `results/1.json` and `outputs/`. Empty directories left by a crash are ignored. |

Records, producers and consumers:

| Path under the Run | Producer → publishing call | Consumers |
| --- | --- | --- |
| `run.json` | Kernel → `create_multi_task_run` | Everything |
| `decisions/<decision_id>.json` | Human-input boundary → `publish_multi_task_decision` (WS-2 shape) | Applicability, WorkOrder, claim, gate, Outcome |
| `applicability/<n>.json` | Coordinator → `publish_multi_task_applicability` (WS-2 shape) | WorkOrder |
| `workorders/<n>.json` | Coordinator → `publish_workorder_revision` | Claim, report, gate, status, Outcome |
| `tasks/<task_id>/claims/1.json` | Kernel → `claim_task` (the single commit point) | Result, report, status, Outcome |
| `tasks/<task_id>/results/1.json` | Adapter reports, kernel computes outputs → `record_attempt_result` | Report, gate, Outcome |
| `tasks/<task_id>/outputs/<attempt_id>/` | The adapter or worker creates it and writes evidence files. It is not a record. | Result (the kernel hashes it once) |
| `aggregations/<n>.json` | Aggregator (LLM) → `record_aggregation` | Gate, Outcome |
| `gates/<n>.json` | Coordinator → `record_gate` | Claim, status, Outcome |
| `outcome.json` | Kernel computes it → `publish_multi_task_outcome` | `validate_outcome` |

**One attempt per task.** The slot `1` in `claims/1.json` and `results/1.json` is the
attempt sequence. WS-4 allows exactly one attempt per task. WS-5 adds later slots
without changing the layout.

**Records that no longer exist:** request, reservation, claim chain, context manifest,
observation, assessment, capture request, package, staging, import, final validation
and resume note.

### 4.1 Decisions and applicability

**Decisions** use the WS-2 HumanDecision shape and validators unchanged.
`publish_multi_task_decision` therefore races against Outcome publication under the
same lock; whichever publishes first wins.

**Applicability** uses the WS-2 shape. It is numbered independently of WorkOrders and
validated with `_validate_applicability` against its decision.

### 4.2 WorkOrder revision `workorders/<n>.json`

**Top-level fields:**
- `run_id`
- `workorder_id` (the same in every revision)
- `revision_seq` (equal to `n`)
- the WS-2 bindings: `decision_id`, `decision_ref`, `decision_digest`,
  `applicability_ref`, `applicability_digest`, `subject`, `scope`, `governing_inputs`
- `tasks[]` (non-empty)

The WS-2 binding checks currently live inline in `_validate_workorder`: the decision
is an `approval`, decision/applicability/WorkOrder `subject` and `scope` are equal,
and the original governing-input binding holds. Extract them into one shared helper
that does not change their behavior, and call that helper from both formats.

**Each task:**

| Field | Rule |
| --- | --- |
| `task_id` | `_required_id`. Unique, including when compared case-insensitively. |
| `scope` | Non-blank. |
| `acceptance_criteria` | Non-empty list of strings. |
| `required_capabilities` | Non-empty list of strings. |
| `depends_on` | Only declared task IDs. No duplicates, no self-edge, no cycle (iterative topological sort). |
| `repository_access` | `{"mode": "read" \| "write"}` |
| `write_targets` | Each path is checked with `storage._safe_relative` after removing one trailing `/` (a trailing `/` means a directory and everything under it). Must be empty for `read` and non-empty for `write`. A target under `.kapisch/` is refused. |
| `evidence_inputs` | Optional and reference-only: `{input_id, source_ref, source_version, sha256?}`. |
| `scope_result` | Coordinator's judgment: `in_scope`, `out_of_scope` or `ambiguous`. |
| `scope_reason` | Coordinator's reason. Non-blank. |

**Revision rules.** The kernel checks these against persisted history:

1. **Linear history.** Revision `n > 1` keeps the same `run_id` and `workorder_id`,
   and revision `n-1` must exist. There is no `parent_digest`: contiguous exclusive
   slots already define one history.
2. **Claimed tasks are frozen.** A claimed task either appears byte-for-byte equal (in
   canonical JSON) to its entry in **the WorkOrder its claim binds**
   (`claim.workorder_ref`), or does not appear at all (V2R-006). A changed intent
   needs a new `task_id`.
3. **New task IDs need no new decision** (AC2). A task ID that never appeared in an
   earlier revision can be added under the current decision. It can be claimed only
   when its `scope_result` is `in_scope`.
4. **Other changes need a new approval** (V2R-005, V2R-018). The following require
   the revision to bind a **new approval decision**:
   - removing a task;
   - reintroducing a task ID with an entry that differs from its last appearance;
   - any change to an existing task, except changes to its `depends_on` edges or its
     `scope_reason` text (V2R-106: the exception is symmetric, so a free edit can be
     undone for free);
   - any change to the top-level `subject` or `scope`.

   A new approval decision must:
   - have `decision_type == "approval"`;
   - not be bound by any earlier revision;
   - have fresh applicability;
   - pass the WS-2 subject/scope equality check against this revision.

   The kernel computes the change set itself and accepts no classification from the
   caller. A changed governing-input digest alone uses ordinary WS-2 reassessment: a
   new applicability record, not a new decision.

   **Rule 2 wins over rule 4's exception** (V2R-106). The exception never authorizes a
   change to a claimed task: a claimed task's `depends_on` and `scope_reason` are part
   of its frozen entry.
5. **No task is ever forgotten.** Every task ID that appeared in any revision stays in
   final accounting. Reintroducing an ID does not reset its claim or result.

**Stored history.** Reconstruction applies rules 1, 2 and 4 again to every stored
transition, with the same checks publication uses, so a history that publication would
refuse does not load (status, claim, result, gate and Outcome all refuse it). Rule 2 is
judged against each claim's own bound WorkOrder: in later revisions the claimed task is
byte-equal to that entry or absent. Reconstruction does not re-check governing-input
freshness and adds no `parent_digest`. The replay is one pass over the stored entries
and writes nothing.

### 4.3 Claim `tasks/<task_id>/claims/1.json`

`claim_task(state_root, run_ref, task_id, *, source_root, workspace_id, capabilities)`
runs once under the Run lock. If any check fails it raises `ContractError` with a
specific message and persists nothing.

**Readiness.** These checks use persisted authority only. They are shared with
`multi_task_status` (§5):

- No `outcome.json` exists.
- The task is in the head WorkOrder, with `scope_result == "in_scope"`.
- The head decision is not superseded (`_validate_decision_eligibility`).
- `claims/1.json` does not exist.
- Every direct `depends_on` task is `eligible`, with an accepted result, in the
  **latest gate**.
- The latest gate lists no issue that is run-wide, or that affects this task or any
  of its transitive dependencies.

**Runtime checks.** These run only in `claim_task`:

- Governing inputs are fresh in `source_root` (`_validate_governing_inputs`).
- `capabilities` covers `required_capabilities` (`_validate_capabilities`).
- `workspace_id` passes `_required_id`. It is a logical name; it must not be a host
  path.
- Workspace occupancy (a claim is open while it has no result):
  - a `write` claim needs no open claim of any mode on the same `workspace_id`;
  - a `read` claim needs no open `write` claim on it;
  - read claims may share (product §5.2.3).
- For `write` tasks, `source_root` must be clean: no tracked changes and no
  untracked, non-ignored files outside `.kapisch/` (V2R-008).

**Claim fields:**
- `run_id`, `task_id`
- `attempt_seq: 1`
- `attempt_id`: a kernel UUIDv4
- `output_ref`: `.kapisch/runs/<run_id>/tasks/<task_id>/outputs/<attempt_id>/`
- `mode`
- `workorder_ref`, `workorder_digest`
- `gate_ref`, `gate_digest`: the latest gate, or `null` only if no gate exists yet
  (V2R-015). A non-null binding must keep naming a persisted gate, byte for byte, that
  still judges its own report; otherwise the claim is invalid.
- `workspace_id`
- `base_commit`: HEAD of `source_root`
- `capabilities`

**Commit point and stuck claims.** Publishing the claim is the commit point. It marks
the task started and holds the workspace until a result exists. A claim with no
result stays open: under D8(A), unknown activity keeps the workspace occupied, and
WS-4 never relaunches the task or assumes it stopped.

The only way out of a stuck claim is for the adapter to record a result. For a worker
that crashed or vanished, that means `cancelled` or `interrupted`; when the worker
was never launched it also sets `worker_invoked: false`. The adapter is the only
producer of that report. Proving that the worker actually stopped belongs to
WS-11/12 (V2R-019).

### 4.4 Result `tasks/<task_id>/results/1.json`

`record_attempt_result(state_root, run_ref, task_id, report, *, source_root, workspace_id)`
takes the adapter's report:

```
{status ∈ succeeded|failed|interrupted|cancelled, worker_invoked: bool, reason}
```

**Checks before recording:**
- A claim exists.
- `workspace_id` equals the claim's.
- For `write` tasks, `base_commit` is an ancestor of `source_root`'s HEAD. The check
  reads the Git exit code directly (V2R-104): `0` means an ancestor, `1` means
  "`base_commit` is not an ancestor of the workspace HEAD" and any other code is a Git
  failure. `_git_bytes` uses `check=True`, so this check must not go through it.

**Fields the kernel adds:**
- **`evidence`:** `[{ref, sha256}]` for each regular file under `output_ref` whose
  ref is a valid portable ref. A missing directory means `[]`. The kernel hashes
  evidence only once, here; it is never re-hashed later.
- **`outputs`** (only for `write` tasks): every path in `source_root` that differs
  from `base_commit`, as `{path, kind: file|deletion, sha256?}`. This covers commits,
  the working tree, and untracked files that repository-tracked `.gitignore` rules do
  not exclude; `.kapisch/` is always excluded.
  - **Index-only state is not tracked** (V2R-102). Staging a change and then restoring
    the working-tree copy produces no entry, which matches the existing rule that
    reverted writes are not detected.
  - **Ignored files** (V2R-103/206). "Ignored" means rules in the `*.gitignore`
    files present in the workspace at result time. The kernel must not consult
    `core.excludesFile` or `.git/info/exclude`, so a machine-global ignore cannot hide
    an out-of-scope write. A `.gitignore` that a worker edits inside its
    `write_targets` can still hide sibling writes until WS-11/13; the workaround is to
    keep `.gitignore` files out of `write_targets` where it matters.
- **`scope_violations`:** each entry is `{path, reason}`. It is recorded, never
  rejected. A violation is any of:
  - an output outside `write_targets`;
  - a symlink or special file among the outputs;
  - an evidence entry that is a symlink, a special file, or has an invalid ref name.

A result with violations stays terminal and accountable (§4.6).

**Trust assumption (V2R-007).** The kernel trusts the adapter to pass the checkout
that is bound to the claimed `workspace_id`. The ancestor and `workspace_id` checks
catch honest mistakes, not dishonest callers. Binding a physical workspace to a claim
is WS-11/12.

**Supported changes:** regular-file bytes and explicit deletions only. Mode bits,
timestamps and empty directories are ignored. Writes that were made and then reverted
are not detected.

### 4.5 Aggregation report `aggregations/<n>.json`

The aggregator may publish a report at any time and never waits for outstanding
results (AC3).

**Report fields:**
- `run_id`
- `sequence: n`
- `workorder_ref`, `workorder_digest`: the head at publication
- `trigger`: free text, plus an optional `{ref, digest}`. The `ref` is spelled inside
  this Run and resolves inside it; a symlink out of the Run is refused.
- `tasks[]`: one entry for **every task ID that appeared in any revision**
- `contradictions[]`, `unresolved_questions[]`: lists of strings

**Each task entry:**
- `task_id`
- `status`: one of `not_started`, `missing`, `succeeded`, `failed`, `interrupted`,
  `cancelled`. `missing` means the task is claimed but has no result: the worker may
  be running, may have disappeared or timed out, and still holds the workspace.
- `in_head`: boolean
- `claim_ref`, `result_ref`, each with its digest, when present
- `evidence_refs[]`
- `findings`: free text

**Kernel checks at publication:**
- Coverage is exact: one entry per task ID ever published.
- `workorder_ref` is the head. `in_head` is exact.
- Every ref and digest the report gives matches persisted bytes.
- `status` may lag persisted state (V2R-003). Status only moves forward:
  `not_started` → `missing` → terminal. The report may give the persisted status or
  any earlier status on that path. A terminal status must be exact, and terminal
  statuses need `result_ref`.

**Meaning.** A report that shows failure or missing work is valid evidence. It is not
acceptance.

### 4.6 Coordinator gate `gates/<n>.json`

`record_gate` publishes a gate that judges report `n`.

**Gate fields:**
- `report_ref`, `report_digest`
- `tasks[]`: one entry per task, with:
  - `task_id`
  - `eligibility`: `eligible`, `ineligible` or `pending`
  - `reason`
  - `accepted_result_ref` and `accepted_result_digest`, when eligible
- `issues[]`: `{description, affected_task_ids[] | run_wide: true}`. An empty
  affected set is invalid. Every issue listed is open; the coordinator removes an
  issue by omitting it from a later gate (V2R-016).
- Optional `completion: {complete: true, reason, decision_set}`. `decision_set` is the
  sorted list of `{decision_id, decision_digest}`. The kernel checks that it equals
  the Run's current decisions when the gate is published.

**Kernel checks:**
- Report `n` exists, and `n` is higher than every existing gate's.
- The gate covers every task in report `n`.
- `eligible` requires all three of:
  - report `n` gives the status `succeeded`;
  - the accepted result equals the task's persisted result;
  - that result's `scope_violations` is empty.

The coordinator alone decides eligibility. The kernel checks only shape, identity,
coverage and digests.

**Which gate counts.** Admission uses the **latest gate**, even when newer reports
have no gate yet, so unrelated progress never blocks admission. A later gate may
withdraw eligibility. That blocks new claims on the dependent task; claims that
already exist keep the gate they bound (D3(A)).

### 4.7 Outcome `outcome.json`

`publish_multi_task_outcome(state_root, run_ref, *, source_root)` takes no content
from the coordinator. Under the lock it requires all of:

1. The latest gate carries `completion.complete`.
2. That gate judges the latest report.
3. The latest report is **current** (V2R-004):
   - its `workorder_ref` is the head;
   - every task's status, `claim_ref` and `result_ref` equals persisted state exactly,
     with no lag.
4. **Every claim has a result** (V2R-105), including claims for tasks that a later
   revision removed. The enumerated claim set is every claim belonging to a task that
   appeared in some revision's `tasks[]`. A claim under a directory for a task ID that
   never appeared in any revision is out-of-band corruption and fails closed.
   Before the Outcome is published, recording a result for a removed task's claim is
   the only **task-scoped** publication allowed for a task absent from the head; §4.4
   deliberately does not check head membership (V2R-205).
5. Every task in the head WorkOrder is `eligible` in that gate. A task that is
   `out_of_scope` or `ambiguous` in the head therefore blocks completion until a
   revision with a new decision removes it.
6. The gate lists no issues.
7. The Run's current decisions equal the gate's `decision_set`, and the head decision
   is not superseded.
8. No applicability record is newer than the one the head WorkOrder binds. If one
   exists, refuse before writing `outcome.json`; the coordinator must resolve the
   applicability and make the report and gate current before retrying.

**Outcome fields:**
- `run_id`
- the head WorkOrder, report and gate, each as ref plus digest
- `decision_set`
- `tasks[]`: one entry per task ID that appeared in any revision:
  `{task_id, disposition: accepted|removed, claim_ref?, result_ref?, digests}`.
  `disposition` is `accepted` when the task is in the head WorkOrder and `eligible`
  in the final gate, and `removed` otherwise.

**`validate_outcome`:**
- It recomputes the Outcome from the records the Outcome binds, **re-evaluating
  conditions 1–8 against current on-disk state** (V2R-109). Re-evaluation is closure
  validation of frozen facts, not re-judging (V2-13). It therefore catches a
  hand-written later WorkOrder, report or gate, in addition to the store's own closed
  check.
- It confirms that no `applicability/`, `workorders/`, `aggregations/` or `gates/`
  record exists after the ones the Outcome binds:
  - the report and gate are named by the Outcome;
  - the WorkOrder is the bound head;
  - **applicability** is the one named by that head WorkOrder's `applicability_ref`
    (the Outcome binds no applicability record itself). Use the same check as
     publication condition 8 (V2R-204).
- A later *decision* is caught by re-evaluating condition 7, not by the closure
  enumeration, because decisions are keyed by ID rather than ordered.
- It compares the result with `outcome.json` for exact equality.
- **V2-13 default:** it does not re-check governing-input freshness. A completed
  Outcome is not re-judged (WS-2), and write tasks may legitimately change governing
  inputs.

After the Outcome exists, every publication is refused (§4, V2R-107).

## 5. Derived status and the next valid action

`multi_task_status(state_root, run_ref, *, source_root)` is read-only and never
authority. `source_root` is used only to validate the root. Status uses the
readiness checks of §4.3 and none of the runtime checks.

**For each task it returns:**
- `in_head`
- `scope_result`
- state: `not_started`, `ready`, `blocked`, `missing`, or a terminal result status
- eligibility in the latest gate
- `blocking_reasons`

**For the Run it returns:**
- `ready`: task IDs
- `awaiting_aggregation`: whether persisted state differs from the latest report
- `awaiting_gate`: whether the latest report has no gate
- `completion_possible`: whether Outcome conditions 1–8 hold
- `closed`: whether an Outcome exists

**Relation to `claim_task`.** For every ready task, `claim_task` succeeds whenever the
runtime inputs are valid. For every task that is not ready, `claim_task` refuses with
the same reason.

**Cold restart** needs no action: state is enumerated from the records.

## 6. Locking and crash behavior

- **One lock.** A single short lock, `_locking._locked(state_root, run_id)` (lock file
  `.kapisch/v3/locks/run-<run_id>.lock`), covers every authority publication. No lock
  is held while setup or a worker runs.
- **Validation runs once, inside the lock.** No check is repeated before taking the
  lock, so ordinary sequential tests exercise every recheck.
- **Completion needs a fresh report after a decision changes the Run** (V2R-108).
  Because a gate is keyed by the report it judges and must carry a `decision_set`
  equal to current decisions, a removal or scope change requires one further
  aggregation report and gate before the Outcome can be published. This is intended:
  the aggregator confirms the changed shape. The coordinator orders it accordingly
  and does not expect completion without a final report. **If a removed task's claim
  is still open, record its result before that post-decision report** (V2R-203);
  otherwise a second report and gate are needed after the late result.
- **One transition, one record.** A crash leaves either no record or one complete
  record, plus ignorable helper scratch or an empty directory. No intermediate state
  can block the Run.
- **Unreferenced records (V2R-017/204).** An applicability record or decision that no
  WorkOrder references is inert, with three intended exceptions:
  - a decision's `supersedes` takes effect (WS-2);
  - any new decision makes a pending completion gate stale;
  - an applicability record published after the bound head WorkOrder's
    `applicability_ref` blocks Outcome publication and fails closure validation if
    introduced out of band after publication (§4.7).
- **Existing limitation.** The power-loss and storage-rollback limitation is
  unchanged.

## 7. Dependencies are evidence only (V2-1, approved)

A dependent task's claim binds the latest gate. That gate shows its predecessors as
eligible and binds their accepted results, together with the results' evidence and
output digests. The kernel never copies or materializes predecessor bytes.

When a dependent needs a predecessor's repository changes, the coordinator or harness
brings them into the dependent's workspace before the claim, for example by basing a
worktree on the predecessor's branch or commit. The clean-workspace check and
`base_commit` then record exactly what the dependent started from. If that
integration changes a governing input, the freshness check fails and reassessment is
required, which is the intended WS-2 behavior. The kernel does not check that the
integration happened.

## 8. Kept from PR #87 and the reviews

- Run-first routing; D6(A); D7(A); the explicit Run reference; the existing
  `state_root/.kapisch/runs` layout; D11.
- Immutable numbered revisions. Nothing is selected by "newest" or by mtime. A
  malformed slot is refused, never skipped.
- A claimed task is frozen. A changed intent gets a new task ID. Removed tasks stay in
  accounting.
- The coordinator judges semantics and the kernel checks structure. The report is
  evidence. Only the coordinator's gate releases dependents.
- Publishing the claim is the single commit point. A refusal creates nothing. No lock
  is held during execution.
- Unknown activity keeps the workspace occupied and is never relaunched (D8(A)).
- An independent branch stays eligible while a sibling task's state is unknown.
- `write_targets` plus final-state output validation (D1): regular files and deletion
  tombstones only.
- Decision and Outcome publication are serialized under one lock.
- `evidence_inputs` are references only.
- Existing helpers are reused: `_serialize_json`, `_load_with_digest`,
  `_validated_roots`, `_locked`, `storage._open_dir`, `storage._atomic_write_at`,
  `storage._safe_relative`, `_protocol_formats.is_sha256_digest`, `_required_id`, the
  WS-2 decision, applicability and supersession validators, and
  `_validate_capabilities`.

## 9. Changes to owner-approved PR #87 decisions

| ID | Change | Reason | Reviews | Approval |
| --- | --- | --- | --- | --- |
| V2-1 | **Drop** repository-state handoffs, destination preflight, materialization, content-addressed output packages and publication staging (the byte-retention parts of D1 and D10). Dependencies are evidence only (§7). | Not in the WS-4 row or AC3. Product §5.7.4 references evidence instead of copying it. Integration is WS-14 methodology. | WS4D #19/20 | **Approved 2026-12-03** |
| V2-2 | **Drop** harness content-security assessments, output-capture requests, `human_review` and `capture_exception` from core records (D10). The harness enforces its own policy before handing anything to the kernel. | The kernel cannot verify who produced an assessment, so it would be trusting the caller. | WS4D-006, WS4C-020 | **Approved 2026-12-03** |
| V2-3 | **Defer** the `resume.md` kernel API (D9) to WS-14, as a plain coordinator note with no kernel role. | The note is non-authoritative and needs no kernel guarantee. | WS4D #16 | Accepted default 2026-12-03 |
| V2-4 | **Defer** evidence imports, retained snapshots, `git_artifact` and verified prior Outcome (D5) to WS-13. Keep reference-only `evidence_inputs`. | WS-13 is the consumer. | WS4D #21 | Accepted default 2026-12-03 |
| V2-5 | **Defer** context amendments, including their transport and acknowledgement, to WS-11. | Steering a live worker is host behavior. | WS4D #15 | Accepted default 2026-12-03 |
| V2-6 | **Drop** claim requests, attempt reservations, claim chains, claim decisions, context manifests and workspace observations. Replace them with one claim record. | Removes the crash windows, the reliance on caller honesty and the full-history staleness checks. | WS4D-002/003/014, WS4C-008/009 | Accepted default 2026-12-03 |
| V2-7 | **Drop** `parent_digest` from WorkOrders and reports (D2(A) lineage). Use contiguous exclusive slots instead. | §5.7.5 forbids producer chains, and the state root is trusted. | WS4D #2a/#23a | Accepted default 2026-12-03 |
| V2-8 | **Defer** carry-forward assessments (D4) to WS-5. Claimed tasks are frozen in WS-4, so their results stay valid. | Carry-forward is checkpoint compatibility. | WS4D-013 | Accepted default 2026-12-03 |
| V2-9 | **Replace** `operation_authorizations[]` and `scope_change_classification` with §4.2 rule 4. **Default (V2R-018/106):** changes to `depends_on` edges and to `scope_reason` text are allowed without a new approval on an unclaimed task; rule 2 still freezes every claimed task. | Removes a new authority protocol and its binding to the digest of a WorkOrder that does not exist yet. | WS4D-011/012, V2R-005/018/106 | Accepted default 2026-12-03 |
| V2-10 | **Replace** the mandatory fresh, exclusive workspace per task with sharing: read claims share a logical `workspace_id`, and a write claim is exclusive. Drop `workspace_root_digest` and the baseline workspace binding. Use the WS-2 per-call `source_root`, under the trust assumption in §4.4. | Matches product §5.2.3 and keeps host identity out of core. | WS4D-004/005/018, V2R-007/022 | Accepted default 2026-12-03 |
| V2-11 | **Add** the AC3 report content, a `cancelled` status, a lag-tolerant report status rule that never admits a stale gate entry, and `multi_task_status`. A decision that changes the Run after the completion gate requires one further report and gate before completion; an open claim on a removed task must be resulted before that report, or a second cycle follows. | These are requirement gaps. | WS4D-007/008/009, V2R-003/108/203 | Accepted default 2026-12-03 |
| V2-12 | **New.** After an Outcome exists, every publication is refused, including a byte-identical retry. `validate_outcome` recomputes the Outcome from its bound records, re-evaluating all Outcome conditions against current state. Every claim needs a result, including claims of removed tasks, so completion never follows an open claim. | Keeps the Outcome valid after a cold restart, and keeps completion honest about workers that are still out there. | V2R-001/105/107/109 | Accepted default 2026-12-03 |
| V2-13 | **New default.** The Outcome checks decision-set staleness and that the head decision is not superseded. It does not re-check governing-input freshness, either at publication or in `validate_outcome`. | WS-2 does not re-judge completed Outcomes, and write tasks may legitimately change governing inputs. | V2R-011 | Accepted default 2026-12-03 |

## 10. Acceptance (tests run through the public API only)

| ID | Scenario | Expected |
| --- | --- | --- |
| AC2-a | Revision 2 adds an `in_scope` task under the same decision. | It can be claimed without a new decision. |
| AC2-b | A task is `out_of_scope` or `ambiguous`. | `claim_task` refuses it. Completion stays blocked until a revision with a new decision removes it. |
| AC2-c | A task is removed or changed without a new approval. | The revision is refused. With a new, unused approval and fresh applicability it is accepted, and the removed task stays in the report and the Outcome. Reusing an older decision is refused. Adding or removing a `depends_on` edge on an unclaimed task needs no new decision; the same edit on a claimed task is refused. |
| AC2-d | A claimed task is changed under a new decision, or removed and then reintroduced changed. | Refused. Reintroducing it unchanged keeps its claim. |
| AC3-a | DAG: A and B are independent, C depends on A. A succeeds and is gated eligible. B fails, or is `missing`. | A report is accepted without waiting for B. C is ready. B's dependents are blocked. Completion is blocked. The report records B's status. |
| AC3-b | A report omits a task, gives a wrong terminal status, gives a wrong ref, or names a stale head. | Refused. |
| AC3-c | A result is recorded between the moment the aggregator reads state and the moment it publishes. | The report is accepted with the lagging status. The task cannot be gated eligible from that report. The Outcome needs a current report. |
| AC3-d | A later gate withdraws A. | New claims for C are refused. An existing claim for C keeps the gate it bound. |
| AC3-e | A result has scope violations, including a bad evidence entry. | The result is recorded and is terminal, but cannot be gated eligible. |
| AC8 | A fresh process runs `multi_task_status` and `validate_outcome` at every boundary. | Same answer as before the restart. Helper scratch and empty directories are ignored. |
| CLOSE | Any publication after the Outcome, including a byte-identical retry of one that already succeeded. | Refused. `validate_outcome` still matches, and a hand-written later decision, applicability, WorkOrder, report or gate makes it fail. |
| COMPLETE-APPLICABILITY | An otherwise completable Run has a newer applicability record not bound by the head WorkOrder. | `completion_possible` is false and publication refuses without creating `outcome.json`. With that record bound by the head and a current report and gate, publication and fresh-process validation succeed. |
| COMPLETE-1 | A decision changes the Run after the completion gate. | Completion is refused until a fresh report and gate exist, then the Outcome succeeds. |
| COMPLETE-2 | A task is removed under a new decision while its claim has no result. | The Outcome is refused. Recording that claim's result is still allowed; then one report, gate and Outcome succeed. If the result arrives after that report, a second report and gate are needed. |
| V2-13 | Governing inputs drift after the Outcome. | `validate_outcome` still matches, because a completed Outcome is not re-judged for freshness. |
| RACE | A decision is published before the Outcome. | The Outcome is refused because the decision set is stale. |
| RACE | The Outcome is published before a decision. | The decision is refused. |
| STUCK | A claim with no worker. | The adapter records `cancelled` with `worker_invoked: false`. The task is terminal and the workspace is released. |
| LEGACY | The full Run-format × WorkOrder-shape routing matrix. | Legacy behavior is unchanged, including unknown fields and the marker collision. |
| ISO | Only an explicit Run reference is given. | Nothing is scanned. A missing reference never selects an existing Run. Roots are isolated. |
| WS | Workspace occupancy and cleanliness. | Two open write claims on one `workspace_id` are refused. A read claim while a write claim is open is refused. Read claims share. A dirty write workspace is refused, but `.kapisch/` is ignored. A result with a different `workspace_id` is refused. |
