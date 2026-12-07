# WS-4 v2 Implementation Plan

> **For agentic workers:** execute this plan task by task. Steps use checkbox
> (`- [ ]`) syntax. **The spec is frozen.** If a task finds a gap in the spec, stop and
> escalate it. Never fix a gap by editing the spec or this plan inside a task
> (WS4D-017).

**Goal:** implement [WS-4 v2](../specs/2026-12-03-ws-4-multi-task-design-v2.md) on top
of the existing single-task kernel, using deterministic test roots only. The scope:

- multi-task DAG WorkOrders;
- one claim and one result per task;
- the derived ready set;
- the aggregation report and the coordinator gate;
- the Outcome.

**Preconditions:**
- Follow the spec's [implementation readiness and authorization](../specs/2026-12-03-ws-4-multi-task-design-v2.md#implementation-readiness-and-authorization), including the approved scope and release-action limits.
- Work happens in worktree `.worktrees/ws-4-multi-task-v2`, on branch
  `feat/ws-4-multi-task-v2`, based on `main` (`da44eec`).
- The old worktree `.worktrees/ws-4-multi-task` (branch `feat/ws-4-multi-task`) is
  reference only. Do not cherry-pick from it wholesale.

## Budgets and structure

These budgets are review triggers, not targets.

| Module | Responsibility | Budget (lines) |
| --- | --- | --- |
| `core/kapisch_core/_multi_task_store.py` | Run paths; opening an expanded Run (`_validated_roots`); per-directory slot loaders; the one publish helper (`storage._open_dir`, `_atomic_write_at`, the closed-after-Outcome check); the lock wrapper `_locked(state_root, run_id)` | ≤ 220 |
| `core/kapisch_core/_multi_task_records.py` | Envelope; WorkOrder and task schema; DAG; revision rules 1–5 | ≤ 350 |
| `core/kapisch_core/_multi_task_authority.py` | Publishing decisions and applicability; the WS-2 binding check through the extracted helper | ≤ 150 |
| `core/kapisch_core/_multi_task_status.py` | Derived task and Run state; the one readiness rule; the Outcome-precondition predicate (reused by aggregation) | ≤ 250 |
| `core/kapisch_core/_multi_task_execution.py` | `claim_task`; `record_attempt_result`: hashing evidence, the Git output diff, violations | ≤ 350 |
| `core/kapisch_core/_multi_task_aggregation.py` | Report; gate; Outcome computation, publication and validation | ≤ 350 |
| `core/kapisch_core/multi_task.py` | Public facade that re-exports the 10 entry points | ≤ 60 |

The production total is about 1.7k lines. Keep functions at about 60 lines or fewer.

**Imports.** Modules are layered and acyclic: `store` → `records` → `authority` →
`status` → `execution` / `aggregation` → `multi_task`. `task_contract` imports only
the router helpers it needs. Do not use function-level imports to break cycles.

**`completion_possible`** lives in `_multi_task_status.py` as one predicate over the
Outcome conditions. The predicate returns the **first failing condition** as
`{condition, message}`, using the canonical message for that condition.
`multi_task_status` derives the `completion_possible` boolean from it, and
`aggregation` reuses it when publishing the Outcome, so Task 4 can implement it
without importing aggregation (V2R-101/202).

**Public API.** Every entry point takes `state_root` positionally and `source_root`
as a required keyword argument:
1. `create_multi_task_run`
2. `publish_multi_task_decision`
3. `publish_multi_task_applicability`
4. `publish_workorder_revision`
5. `claim_task`
6. `record_attempt_result`
7. `record_aggregation`
8. `record_gate`
9. `publish_multi_task_outcome`
10. `multi_task_status`

`validate_run` and `validate_outcome` route expanded Runs to the new code.

**Rules for every task:**
- **One publish helper.** Publishing the same canonical bytes twice is a no-op.
  Different bytes raise `ContractError`, and so does a symlinked target.
- **Closed Runs refuse everything.** The store's closed check runs before the no-op
  check, so once `outcome.json` exists no publication succeeds, not even a
  byte-identical retry (V2R-107).
- **Fixture writes.** Where a task needs a record that a later task produces, the
  task's tests write that record to disk directly and the later task replaces the
  fixture write with the public API (V2R-020/101/201). Task 3 writes `claims/1.json`
  and `outcome.json`; Task 4 writes `aggregations/<n>.json` and `gates/<n>.json`;
  Task 5 replaces all of these. This applies to every task, and the replacing task
  lists the earlier test modules in its Files.
- **Do not change `_task_artifacts._create_exclusive`** (WS4C-007).
- **Validate once, inside the lock.** Do not repeat checks before taking the lock.
- **One root opener**, built on `_validated_roots`, used by every entry point
  (WS4C-005).
- **Reuse existing validators.** Do not write a new ID, digest or safe-path regex.
  Use `_required_id`, `_protocol_formats.is_sha256_digest` and
  `storage._safe_relative`; strip one trailing `/` before calling the last one.
- **One canonical error message per rule.** Tests assert that exact message.

## Test rules

These rules address WS4C-017, WS4C-018 and WS4C-019.

- **Public API only.** Tests import only `kapisch_core.multi_task`, the public
  functions of `kapisch_core.task_contract`, and `ContractError`. The one exception is
  a parameterized test of the store's publish and slot helpers.
- **No `unittest.mock.patch` of kernel internals.** To test a crash window, write the
  partial on-disk state directly.
- **One shared fixture module**, `tests/core/multi_task_fixtures.py`. It provides:
  - a temporary Git root whose `.gitignore` contains `.kapisch/`;
  - an optional second linked worktree;
  - builders for decisions, applicability and WorkOrders;
  - a deterministic adapter.

  Test modules do not import from each other.
- **Assert messages.** Use `assertRaisesRegex` with the canonical message, never a
  bare `assertRaises`. For identity bindings, write one `subTest` per field and change
  only that field.
- **No tests of contract prose.** The contract block is checked against
  implementation constants only.
- **Subprocess tests** set an absolute `PYTHONPATH`.
- **Budget:** about 3k test lines in total. Above that, review for duplication.

## Baseline (before Task 1)

From the v2 worktree, record `git rev-parse --short HEAD` and `git status --short`,
then run `PYTHONPATH=core python -m unittest discover -s tests/core -v`. Save the
exit code and any pre-existing failures. Do not repair unrelated baseline failures
or treat them as WS-4 regressions.

## Task 1: Contract section and block

**Files:** `core/contracts/task-first.md`, `tests/core/test_package.py`.

- [ ] Add an "Expanded multi-task format" section to `task-first.md`, under about 120
  lines. Cover:
  - routing;
  - the record table, including the per-directory slot rules;
  - the revision rules;
  - the readiness and runtime checks;
  - result, report, gate and Outcome fields;
  - the closed-after-Outcome rule;
  - locking;
  - the result trust assumption.

  Do not restate the spec's rationale. Retitle the document so it is no longer called
  "single-task" (WS4D-015). Leave the WS-2 sections unchanged.
- [ ] Add a `<!-- ws4-multi-task-contract -->` JSON block containing:
  - record paths and their producers;
  - the enums for result status, report status, gate eligibility, scope result and
    repository mode;
  - the envelope fields (with no `workorder_digest`);
  - the canonical diagnostics.

  The `test_package` assertion that compares this block with implementation constants
  is added **one key group per task**, in the task that creates those constants
  (V2R-020). This keeps every task green.
- [ ] Add a `test_ws4_multi_task_contract_block` package test for a single,
  parseable JSON block with all expected top-level key groups. Task 1 checks its
  structure; later tasks add the comparisons to implementation constants.
- [ ] Run `PYTHONPATH=core python -m unittest discover -s tests/core -p test_package.py -k ws4_multi_task_contract_block -v` and `git diff --check`.
  Verify the new test actually ran.

## Task 2: Store, envelope and router

**Files:**
- `_multi_task_store.py`
- `_multi_task_records.py` (envelope only)
- `task_contract.py` (router)
- `multi_task.py`
- `tests/core/multi_task_fixtures.py`
- `tests/core/test_multi_task_store.py`
- `tests/core/test_task_contract.py`
- `tests/core/test_import_layers.py`

Steps:

- [ ] Write the routing-matrix tests first. You may adapt them from the old branch's
  `test_task_contract.py`. Cover:
  - the exact marker plus a revisioned ref selects the expanded format;
  - the marker on a canonical `workorder.json` stays v1;
  - a revisioned ref with a missing or wrong marker fails closed;
  - WorkOrder shape alone never selects a format;
  - nothing falls back after a format is selected;
  - legacy unknown fields are preserved;
  - legacy `validate_dispatch`, `claim_dispatch` and `validate_acceptance` reject
    expanded Runs;
  - `validate_run` returns the envelope with head `None`.
- [ ] Write the store tests first, as one parameterized test:
  - publishing the same bytes is a no-op;
  - different bytes raise;
  - a symlinked target raises;
  - publishing after `outcome.json` exists raises, **including a byte-identical
    retry** (V2R-107);
  - the slot rule for each directory: contiguous; gap; duplicate; symlink;
    unexpected entry; helper scratch ignored; sparse gates (strictly increasing, and
    each must match an existing report); an empty `tasks/<id>/claims/` directory is
    ignored;
  - a non-Git root and a subdirectory root are both rejected.
- [ ] Implement:
  - `create_multi_task_run`, which calls `create_run` and then publishes the envelope;
  - the router;
  - the store, which walks directories with `storage._open_dir` and locks with
    `_locked(state_root, run_id)`.

  You may adapt the old branch's `task_contract.py:126-150` and
  `_multi_task_records._validate_expanded_envelope` after reading them.
- [ ] Write `test_import_layers.py`. Parse module-level imports from the AST and
  assert there are no import cycles among `_multi_task_*`, `multi_task` and
  `task_contract`, and no function-level imports in those modules.
- [ ] Run the tests. Then run the full legacy `test_task_contract.py` and confirm it
  passes without changing existing legacy assertions.
- [ ] Run `code-gates quick core/kapisch_core/_multi_task_store.py` and report its
  outcome before starting Task 3. Full mutation and coverage stay in Task 6.

## Task 3: Decisions, applicability and WorkOrder revisions

**Files:**
- `_multi_task_records.py`
- `_multi_task_authority.py`
- `_task_authority.py`: extract the approval-type, subject/scope-equality and
  governing-binding checks from `_validate_workorder` into one helper, without
  changing behavior (V2R-021)
- `_task_decisions.py`: extract a dict-level validator from `_read_decision_record`,
  without changing behavior (WS4C-013)
- `tests/core/test_multi_task_records.py`

Steps:

- [ ] Write the failing tests first. Write `claims/1.json`, `outcome.json`,
  `aggregations/<n>.json` and `gates/<n>.json` directly per the fixture-write rule
  above (V2R-101/201).
  - **Task schema:** one `subTest` per field and per rule in spec §4.2:
    - `_required_id`;
    - case-fold uniqueness;
    - undeclared dependency, duplicate, self-edge, cycle;
    - a dependency chain deeper than the recursion limit;
    - `read` with targets, `write` without targets;
    - an unsafe target, a target under `.kapisch/`, a trailing-`/` target;
    - invalid `scope_result`.
  - **Revision rules 1–5:**
    - a gap; a changed `workorder_id`;
    - adding a new ID under the same decision is accepted;
    - adding or removing a `depends_on` edge, or rewording `scope_reason`, on an
      unclaimed task is accepted; the same edit on a claimed task is refused
      (V2R-106);
    - any other change, a removal, or a changed subject/scope without a new approval
      is refused;
    - reusing an earlier revision's decision is refused; so is a non-approval
      decision;
    - a new unused approval with fresh applicability is accepted;
    - a claimed task changed under a new decision is refused;
    - a claimed task that is removed and then reintroduced changed is refused;
      reintroduced unchanged, it keeps its claim.
  - **Decisions:**
    - refused once `outcome.json` exists;
    - a malformed `run_id` or one from another Run is refused.
- [ ] Implement. Reuse `_validate_applicability`, `_validate_decision_eligibility`,
  `_validate_governing_inputs` and the extracted binding helper.
- [ ] Run the legacy decision and `test_task_contract.py` tests to prove the two
  extractions are behavior-preserving.

## Task 4: Status, claim and result

**Files:** `_multi_task_status.py`, `_multi_task_execution.py`,
`tests/core/test_multi_task_execution.py`.

Steps:

- [ ] Write the failing claim tests first. Give each check in spec §4.3, readiness and
  runtime, one minimal case that asserts its exact message:
  - Outcome exists;
  - task not in head;
  - task not `in_scope`;
  - decision superseded;
  - task already claimed;
  - predecessor not eligible;
  - a run-wide issue;
  - an issue affecting a transitive dependency;
  - a stale governing input;
  - an unsupported capability;
  - an invalid `workspace_id`;
  - a dirty write workspace (while `.kapisch/` changes are ignored);
  - an open write claim blocks write and read claims;
  - read claims share a workspace.

  After every refusal, assert there is no new file under `tasks/<task_id>/`.
  Also assert that the claim binds the latest gate even when the task has no
  dependencies.
- [ ] Write the failing result tests first:
  - each terminal status;
  - a result without a claim;
  - a wrong `workspace_id`;
  - `base_commit` that is not an ancestor (its own message) and a Git failure (a
    different message), each asserted separately (V2R-104);
  - a second result (the same bytes are a no-op; different bytes are refused);
  - evidence hashing, with a missing directory recorded as `[]`;
  - evidence that is a symlink, a special file, or has an invalid ref name is
    recorded as a violation;
  - `write` outputs: added, replaced, deleted, committed, untracked non-ignored, a
    **rename** (recorded as a deletion plus a file), a **non-ASCII path**, excluding
    `.kapisch/`, **index-only state producing no entry** (V2R-102), and a path matched
    by `.git/info/exclude` still being recorded (V2R-103);
  - violations: a path outside the targets, a symlink, a special file, and a
    directory target that admits files beneath it;
  - `read` tasks have no `outputs`;
  - the STUCK case: `cancelled` with `worker_invoked: false`.
- [ ] Write the failing status tests first:
  - every task state and blocking reason;
  - the Run-level fields: `awaiting_aggregation`, `awaiting_gate`, `closed`, and
    `completion_possible` before and after a Run becomes completable (V2R-202);
  - for every task in a fixture DAG, `claim_task` with valid runtime inputs succeeds
    exactly when status says the task is ready, and otherwise refuses with the
    reason status gives;
  - a `missing` task keeps its workspace occupied;
  - a fresh process gives the same answer (run it with `subprocess`).
- [ ] Implement:
  - `claim_task` and `multi_task_status` call the same readiness function, and
    `completion_possible` is the shared Outcome-precondition predicate that returns
    the first failing condition with its canonical message (V2R-202).
  - Compute the output diff with subprocess Git calls, not `_git_bytes` (its
    `check=True` hides exit codes, V2R-104):
    `diff --no-renames --name-status -z <base_commit> -- . ':(exclude).kapisch'` and
    `ls-files -z --others --exclude-per-directory=.gitignore -- . ':(exclude).kapisch'`
    (V2R-103: a machine-global exclude must not hide a write).
  - `lstat` every changed path.
  - Check `base_commit` with `merge-base --is-ancestor`, reading the exit code
    directly.
  - Give each Git failure its own diagnostic (V2R-014).

## Task 5: Aggregation report, gate and Outcome

**Files:**
- `_multi_task_aggregation.py`
- `_multi_task_status.py` (reuse of the Outcome-precondition predicate)
- `task_contract.py` (route `validate_outcome`)
- `tests/core/test_multi_task_aggregation.py`
- `tests/core/test_multi_task_records.py` and
  `tests/core/test_multi_task_execution.py` (replace their fixture writes with the
  public API, V2R-201)

Steps:

- [ ] Write the failing tests first.
  - **Report:**
    - it must cover every task ever published;
    - a missing task, an extra task, a wrong terminal status, a terminal status
      without `result_ref`, a wrong ref or digest, wrong `in_head`, or a stale head is
      each refused;
    - a lagging status is accepted (AC3-c);
    - a report can be published while results are outstanding.
  - **Gate:**
    - refused when the report is missing, or when `n` is not greater than every
      existing gate's `n`;
    - sparse gate numbering is accepted;
    - coverage is required;
    - `eligible` is refused without `succeeded` in the report, with a mismatched
      result, or with violations;
    - an issue with an empty affected set is refused;
    - a `decision_set` that does not match current decisions is refused.
  - **Outcome:** for each of spec §4.7 conditions 1–8, change exactly one
    precondition and assert the refusal, including a non-current latest report, an
    `out_of_scope` task in the head, and a removed task with an open claim
    (COMPLETE-2). For COMPLETE-APPLICABILITY, publish a newer applicability record
    without binding it in the head; assert `completion_possible` is false and no
    `outcome.json` is written. Bind it, publish a current report and gate, then
    assert publication and fresh-process validation both succeed.
  - **CLOSE:** every record type is refused after the Outcome exists, including a
    byte-identical retry; a fresh-process `validate_outcome` still matches; a
    hand-written later decision, applicability record, WorkOrder, report or gate makes
    it fail (V2R-107/109).
  - **COMPLETE-1:** a decision after the completion gate forces one more report and
    gate before the Outcome can be published (V2R-108).
  - **Races:**
    - decision first: the Outcome is refused with the stale-decision message;
    - Outcome first: the decision is refused with the closed message.
  - **`validate_outcome`:**
    - a fresh process recomputes the Outcome from its bound records and matches;
    - tampering with any bound record fails;
    - a hand-written later report or gate makes validation fail;
    - governing-input drift after the Outcome does not make it fail (V2-13).
- [ ] Implement. The kernel computes the Outcome; it never accepts Outcome content
  from a caller.

## Task 6: Acceptance scenarios, quality gates and review

**Files:** `tests/core/test_multi_task_acceptance.py`,
`tests/core/test_multi_task_continuation.py`, tracker.

Steps:

- [ ] Write the spec §10 acceptance tests end to end, through the public API, with the
  deterministic adapter: AC2-a…d, AC3-a…e, AC8 (cold restart at every boundary),
  CLOSE, COMPLETE-APPLICABILITY, RACE, STUCK, ISO and WS. For ISO, you may adapt the old branch's
  `test_multi_task_continuation.py`.
- [ ] Measure mutation and coverage:
  - Run `code-gates run` scoped to the new modules.
  - Branch coverage of the new modules must be at least 95%. List every uncovered
    branch.
  - For every surviving mutant, either add a test or run
    `code-gates accept … equivalent` with a one-line reason.
  - Report which mutation operators ran and which are missing, for example statement
    deletion.
- [ ] Run the CI-equivalent checks:
  - the full `tests/core` suite;
  - conformance;
  - `test_bundle.py`;
  - `build_bundle.py --check`;
  - Ruff on the changed files;
  - `git diff --check`.

  Report the known root-repository limitations separately (version-policy fixtures,
  and the marketplace `.worktrees` exclusion).
- [ ] Produce a size report: module and function line counts against the budgets.
  Justify each overrun, or split the module along a real responsibility boundary.
- [ ] Get an independent review from `kapisch-reviewer` in standalone, read-only mode,
  covering the full diff against the spec. Include the cold-restart and
  producer-ownership lenses. Fix confirmed defects minimally, then have only the
  changed parts re-reviewed.
- [ ] Update the WS-4 row in the tracker with verified local evidence only. It stays
  `PARTIAL / IN PROGRESS` until there is a PR, CI and owner acceptance.

## Do not carry over from `feat/ws-4-multi-task`

- `_multi_task_execution.py` (the old facade).
- The modules for reservations, claim chains, requests, manifests, observations,
  amendments, workspaces, evidence imports, resume notes, output packages, and
  revision assessments and authorizations.
- `kernel_validation`.
- The `_create_exclusive` staging rewrite.
- Formatting-only edits to unrelated modules.
- The `pyproject.toml` pyright block.
- `*Boundary*` tests and tests that rely heavily on patching.
- Prose-checking tests in `test_package.py`.

## Completion boundary

This plan covers the WS-4 portable core only. It excludes:

- retry (WS-5);
- external effects (WS-6);
- review gates (WS-3);
- conformance (WS-10);
- production adapters and physical workspace binding (WS-11/12);
- evidence import (WS-13);
- resume and integration methodology (WS-14).
