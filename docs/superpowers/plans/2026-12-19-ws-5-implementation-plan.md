# WS-5 implementation plan

**Status:** slice 1 done (commit `31d70dc`), slice 2 done (commit `f94b679`), slice 3 done (commit `324a58b`), slice 4 done (commits `573f368`, `52ebd53`), slice 5 done (`b01403c`), slice 6 done, slice 7 done (2026-12-20). All slices ship on one branch as one PR (owner, 2026-12-19). Each later slice starts only after its own owner go-ahead. No commit hash is recorded for slices 6 and 7 (owner, 2026-12-20): hashes serve no purpose here.
**Governing design:** [WS-5 design](../specs/2026-12-18-ws-5-local-retry-design.md) (decisions a to l, sections 3, 8, 9). This plan records order, scope and the engineering choices made while implementing; it does not change the design.

## Slices

| # | Slice | State |
| --- | --- | --- |
| 1 | Contract; local-only declaration and clean checkout on every claim | done |
| 2 | Attempt history and replay validation | done (`f94b679`) |
| 3 | Attempt-addressed result recording | done (`324a58b`) |
| 4 | Attempt-aware report, gate, Outcome, closure | done (`573f368`, `52ebd53`) |
| 5 | Carry-forward and compatibility, historical replay | done (`b01403c`) |
| 6 | Retry transition (first producer of claims 2 and 3) | done |
| 7 | Recovery view, conformance matrix, locked status snapshot | done |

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

## Slice 3: attempt-addressed result recording (done, `324a58b`)

`record_attempt_result` takes the exact `claim_ref` and `claim_digest` of the attempt it ends and validates them before it collects anything. The latest attempt keeps today's behavior in its own slot; an earlier attempt is only acknowledged (equal report returns the stored result, otherwise refused, never recollected). Only result recording lifts the interim boundary, through `allow_retries` on `load_history` and `load_snapshot` (default off). Two independent reviews fixed: an owned copy of the report, exact-string binding values, and persisted report fields validated by the one `valid_report` rule.

## Slice 4: attempt-aware report, gate, Outcome, closure

**Goal.** Report, gate, status and Outcome accept a history with several attempts, account every attempt, and complete only on the one succeeded tip. Design section 6; engineering decisions, no owner escalation.

**Choices:**

- **Entry shape.** A report entry keeps its fields and describes the reported attempt `k`. A new optional `earlier_attempts` lists attempts `1..k-1` as `{claim_ref, claim_digest, result_ref, result_digest, status, evidence_refs}`. It is absent when `k <= 1`, non-empty otherwise, and refused with `not_started`. A single-attempt entry is byte-identical to today's, so there is one representation.
- **Lag per attempt.** `k` is `0` for `not_started`, otherwise `len(earlier_attempts) + 1`, and never exceeds the persisted attempt count `n` (`aggregation status is ahead of persisted state`). Attempt `k` follows today's rules against the persisted attempt `k`: terminal status exact, `missing` may lag a terminal result, refs exact. Earlier items are exact (refs, digests, status). Cited evidence, in the entry and in each item, is a subset of that attempt's result evidence.
- **Current.** `report_is_current` also needs every task's `earlier_attempts` to have `n - 1` items. `k == n` follows from the tip's refs matching; the items themselves are validated on load (below).
- **One view.** New module `_multi_task_attempt_view.py` owns the report-facing attempt rules: `attempt_entry`, the `earlier_attempts` shape and its check against persisted attempts and their own evidence (`check_earlier`), and the cited-evidence subset rule. Status, aggregation and the snapshot all use it, so publication and reconstruction cannot drift.
- **Persisted reports.** The snapshot re-runs `check_earlier` for the latest report and for every report a gate or a claim binding names; a gate publication does the same for the report it judges. A bad record is `invalid aggregation report record` (or the gate and claim diagnostics that name it).
- **Owned input.** `record_aggregation` and `record_gate` validate and publish a plain-JSON copy (`owned_json`: round trip through the canonical encoder), so an equality-overriding string or a later caller mutation cannot make the published bytes differ from what was validated.
- **Exact bindings.** A binding key that the reported status does not imply (`result_ref` or `result_digest` on a `missing` or `not_started` entry) must be absent; a null is a refusal.
- **Gate and Outcome.** No new rule: the chain holds at most one success and it is the tip, so `eligible` still cites the tip's succeeded result, and the Outcome still binds the tip's claim and result. Earlier attempts are accounted through the report the Outcome binds. Condition 4 (a claim has a result) already covers every attempt, because only the last claim of a valid chain may lack a result, and a removed task still blocks.
- **Boundary.** `record_aggregation`, `record_gate`, `multi_task_status`, `publish_multi_task_outcome` and `validate_outcome` set `allow_retries`. `claim_task`, revision publication and `validate_run` keep the guard until slice 6.
- **Contract.** Report prose and the interim-boundary text are updated; no producer-map row changes.

**Out of scope.** Retry transition and its live checks, carry-forward and `carry_forward` gate entries, the recovery view, and revision publication over a multi-attempt Run (E16, slice 6 to 7).

**Verification.** `tests/core/test_multi_task_attempt_reports.py` over hand-built chains (valid shapes, one mutation per rule, lag, gate acceptance of the tip only, Outcome and closure with a cold-restart check), the updated interim-guard tests, then the full core suite and `code-gates`.

## Slice 5: carry-forward, compatibility and historical replay (done, `b01403c`)

**Goal.** A coordinator assessment on a gate entry can say that a result or a checkpoint is still usable after the authority bound to a WorkOrder changed, and every consumer refuses to reuse it without one. Design section 5 and E17, E21. Engineering decisions; the design leaves the exact schema to implementation.

**Choices:**

- **What changed means.** A consumption needs an assessment when the target WorkOrder binds different authority than the WorkOrder the source claim bound: decision ref or digest, applicability ref or digest, or the governing-input set (`authority_binding`, `_multi_task_schema.py`). An unrelated revision (tasks only) needs none, so WS-4 Runs that never change authority behave as before.
- **Entry shape.** An optional `carry_forward` on a gate task entry: `purpose` (`retry_checkpoint` or `reuse_result`), `verdict` (`compatible` or `incompatible`), `reason` (non-blank), `source_result_ref`, `source_result_digest`, `target_workorder_ref`, `target_workorder_digest`. Exact field set, no commit field.
- **Binding to the report.** The source result must be one the judged report names for that task (the entry's own result or an `earlier_attempts` item) and a persisted result of that task. The target must be the WorkOrder the judged report names, and the task must still be in it. The report is not changed: it already names both. Purpose fits status: `reuse_result` needs a `succeeded` source, `retry_checkpoint` a `failed` or `interrupted` one. An `eligible` entry may carry only a `compatible` `reuse_result` for its accepted result.
- **One module.** New `_multi_task_carry_forward.py` between the attempt view and the snapshot. It owns the entry check, the two consumption predicates (`authority_changed`, `carries`), `reuse_current` and the claim replay. It takes `History` and stored records, reads no Git and no Snapshot, so the snapshot can use it. The persisted-only rule that a retry may not move a governing path to a different digest lands in the chain validator (the cumulative `merge_governing_inputs` check in `_check_chain`), next to the baseline rule: with the same `base_commit` the bytes cannot differ, so no assessment may admit it (E6, E15).
- **Gate validity is intrinsic.** A gate entry is judged against its own report, never against the head, so a later revision or supersession cannot make a stored gate unreadable. An `eligible` entry whose accepted result needs reuse under the report's WorkOrder must carry the matching `compatible` assessment, at publication and when the latest gate loads.
- **Consumption is judged against the head.** Dependent admission (`readiness_reasons`) and the Outcome's head-eligible condition use the same `reuse_current(entry, history, head)`: unchanged authority needs nothing, changed authority needs a `compatible` `reuse_result` that names the accepted result and exactly the head. An assessment aimed at an older WorkOrder is stale and blocks. This closes today's bypass where an old accepted result releases a dependent after authority changed.
- **Historical replay.** `_check_claim_gates` also replays every edge a claim consumed with changed authority: a retry's preceding result (`retry_checkpoint`) and each dependency's success (`reuse_result`). The gate the claim binds must carry the matching `compatible` assessment aimed at the claim's own WorkOrder; a null binding cannot. A later gate or revision never invalidates the claim. Edges with unchanged authority are not replayed (WS-4 behavior); a dependency without a persisted success has no edge to replay.
- **Authority.** Each WorkOrder's decision and applicability binding is already validated when history loads, and a claimed task's entry is already frozen, so the assessment check adds only the presence of the task in the target. Supersession and live Git are consumption-time checks (readiness, completion, retry admission), never part of the stored-gate check.
- **Contract.** Prose for the entry, the rules above and the retry inputs rule; the machine-checked diagnostics gain a `carry_forward` section. No producer-map row changes.

**Out of scope.** The retry transition and its live checks (the checkpoint's governing inputs at the base commit, clean checkout), the recovery view rows 8 to 11, a coordinator helper that writes assessments, and replay of dependency eligibility for unchanged authority.

**Verification.** `tests/core/test_multi_task_carry_forward.py` (entry rules one mutation at a time, gate publication and load, dependent admission and completion against no, stale, incompatible and compatible assessments, historical replay with a later gate and revision, the retry inputs rule, cold restart), the layer and contract tests, then the full core suite and `code-gates`.

## Slice 6: retry transition (done)

**Goal.** `retry_task` publishes the second or third claim of a task in the same Run, under the existing Run lock, or publishes nothing. Every claim it publishes must be accepted by the persisted chain and gate validators after a cold restart. Design sections 3 to 6, E1 to E12 and E16 to E22. The recovery view and the scenario-style retry test stay in slice 7. Planned with an `oracle` pass on 2026-12-20; no owner question is open.

**Choices** (engineering unless marked):

- **API.** `retry_task(state_root, run_ref, task_id, *, source_root, workspace_id, capabilities, expected_result_ref, expected_result_digest, expected_workorder_ref, expected_workorder_digest) -> Stored`, exported from `multi_task.py`. The four expected values are required exact strings (no subclasses) and name the preceding result and the head WorkOrder. The caller supplies no slot, attempt identity, checkpoint, gate binding or `local_only` flag.
- **One claim path.** `claim_task` and `retry_task` stay in `_multi_task_execution.py` and share one private path (owned capability declaration, lock, snapshot, readiness, live preflight, construction, publication). Only the retry path takes an immutable expectation value and resolves a predecessor. No optional `expected_* = None` on `claim_task`. If the module passes about 350 lines, both entry points move together to `_multi_task_claims.py`, leaving `_multi_task_execution.py` for results.
- **One commit point.** Inside the lock: load one snapshot, check the request against it, resolve and verify HEAD, run the live checks, then `publish` once. `n` is the published claim count plus one. The claim is slot 1's field set plus `retry_of = {ref, digest}` (raw-byte digest of the stored preceding result), a fresh UUIDv7, its own `output_ref`, and the head and latest gate bindings.
- **Predecessor and budget.** Expectations are compared with the task's tip, never an earlier matching result. The tip must be `failed` or `interrupted` [owner, decision i]. Every claim counts against `MAX_ATTEMPTS`, including a never-launched one [owner, decision b].
- **Readiness.** `readiness_reasons` gains a keyword-only `retry=False` that omits only `ALREADY_CLAIMED`. Occupancy and workspace identity still apply.
- **Checkpoint compatibility.** When `authority_changed` between the preceding claim's WorkOrder and the head, the latest validated gate must carry a `compatible` `retry_checkpoint` assessment for the exact preceding result and head (the slice 5 `carries` rule; the entry may stay ineligible). Dependencies independently need their eligible successes and any `reuse_result` assessments in that same gate. The claim binds that gate (both null only when none exists). Never search older gates; never use an ungated newer report.
- **Governing inputs.** Before publication, apply the chain validator's cumulative governing-input rule to the claimed WorkOrders and the head, shared with `_check_chain` (not an adjacent-pair approximation). The head's governing inputs are then checked against the supplied checkout.
- **Live preflight.** `source_root` must be a surviving checkout of the same repository as `state_root`. Resolve HEAD with `rev-parse --verify HEAD^{commit}` and require exact equality with the preceding claim's `base_commit` [owner, decision k]; no ancestry. Then adapter capabilities, workspace identity, occupancy and cleanliness with the same rules as a first claim [owner, decision j]. Failed partial work is never reset or cleaned. The kernel adds `local_execution_only` to every claim's effective requirements [owner, decision h].
- **Restart and lost responses.** Live Git and adapter checks are admission-only; replay stays persisted-only, apart from the existing root validation. Publication is not idempotent: after a lost response the coordinator discovers the claim from the Run and never relaunches the worker.
- **Refusal order** (new diagnostics in bold): closed Run; head WorkOrder mismatch (**`expected WorkOrder does not match the head`**); task not in head; no claim; open tip (`claim has no result`); result mismatch (**`expected result does not match the latest attempt`**); succeeded or cancelled (`attempt is not retryable`); budget (`attempt limit exceeded`); persisted readiness; governing-input conflict (`retry changes a governing input`); missing assessment (**`retry needs a current checkpoint assessment`**); base commit (`retry changes the base commit`); head inputs; capabilities; workspace identity and occupancy; dirty checkout. The UUID is allocated only after every check.
- **Boundary and contract.** Delete `require_single_attempts`, `RETRIES_UNSUPPORTED`, every `allow_retries` switch and call-site argument. `record_attempt_result` already ends slots 2 and 3, so no new result producer. Add `claims/<n>` to `retry_task` and `results/<n>` to `record_attempt_result` for `n > 1` in the prose table and the machine-checked contract; `test_package.py` asserts the exact producer mapping, not only an allowlist.

**Out of scope.** The recovery view, the locked public status read, the full conformance matrix and the one scenario-style retry test (slice 7); a coordinator helper or worker launcher; automatic retry; workspace provisioning or reset; remote-effect reconciliation; changes to the legacy single-task path, the approval model, the format marker or the persistence protocol.

**Order** (each step leaves the full core suite green; tests first):

1. Lift the interim boundary with no producer: replace the interim guard tests with valid-chain and malformed-chain tests through claim, revision and `validate_run`; delete the guard and the `allow_retries` plumbing.
2. Extract the shared first-claim path and the `retry=False` readiness mode. First-claim behavior is unchanged for an ordinary checkout; the base-commit read now precedes the governing-input check, so on a checkout that is broken in several ways at once (for example an unborn HEAD plus a missing governing file) the diagnostic can differ.
3. Make the checkpoint predicate and the cumulative candidate-input check shared and testable on their own (`checkpoint_current`, `inputs_compatible`). The freshness helper was not changed: `_validate_current_input` still reads `HEAD:<ref>`, which is the resolved commit on a clean checkout.
4. Publish `retry_task` with its contract rows and exact-map test.
5. Ordering, contention and restart through the producer: E16 both orders, removal and reintroduction, linked worktree, competing requests, lost response, historical gate.

**Verification.** `tests/core/test_multi_task_retry.py`: one refusal at a time on an otherwise admissible history, asserting the exact diagnostic and unchanged Run bytes; both retry slots, exhaustion, stale expectations, lost responses, competing requests, checkpoint, clean primary and linked checkouts, local-only declarations, occupancy, changed authority with simultaneous dependency and retry assessments, historical gate replay. Reuse the attempt, result, report and carry-forward suites. Then the contract, diagnostic and import-layer tests, the full core suite and `scripts/run-code-gates.sh`. Mutation risks to cover: independent ref and digest comparisons, `>=` versus `>` on the budget, readiness filtered too broadly, `failed` versus `interrupted`, baseline equality versus ancestry, index-only dirt, byte-level no-write assertions.

**Result.** `retry_task` is exported and covered by `tests/core/test_multi_task_retry.py` (29 tests), including the combined dependency-reuse plus checkpoint case, a barrier-synchronized contention test, E16 budget retention, and adversarial `str` subclasses for the capability declaration and the workspace id. The producer-map key is spelled `tasks/<task_id>/claims/<n>.json (n > 1)`; `test_package.py` asserts the exact map and that every producer is exported. Review (standalone `kapisch-reviewer`, 2026-12-20): WS5-S6-007 and 008 (P1, caller-defined equality on the capability declaration and the workspace id), 009 to 011 (P2, refusal order for a bad task identity, the combined case, contention test) and 012 (P3, stale prose) were fixed; the first-claim ordering note and the module size were accepted. `_multi_task_execution.py` is 369 lines, just over the 350 trigger, and was not split: the claim logic is cohesive and no function is near 60 lines, so the `_multi_task_claims.py` split above was not done.

**Left for slice 7.** E16 with an unresolved *retry* claim on a removed task, both revision and retry orderings as a coordinated race, the complete linked-worktree write-task scenario (E2), crash injection and Git interleavings (the Run lock serializes Run writers, not independent Git operations).

## Slice 7: recovery view, conformance matrix, locked status snapshot (done)

**Investigation** (`oracle`, read-only, 2026-12-20; engineering choices, no owner question open):

- **Locked read.** `multi_task_status` takes `locked(run)` (not `open_for_write`, which refuses a closed Run) around the root check, the snapshot and everything derived from it. No internal caller holds the lock. A status read creates no file in the Run.
- **Module layout.** The public function moves to `_multi_task_view.py`, above a new `_multi_task_recovery.py`, above `_multi_task_status.py`, so the layer stack stays acyclic and `_multi_task_status.py` shrinks. `readiness_reasons` is split into `authority_reasons` and `flow_reasons` with the same order; the exact-assessment match is one `_verdict` in `_multi_task_carry_forward.py` (`carries`, `checkpoint_rejected`).
- **Fields.** Per task `retry_eligible`, `retry_blocker` and `next_action`, documented in the contract with the 12-row table. `retry_blocker` is a token, except row 10 where it is the existing readiness diagnostic. `next_action` is `null` when retry recovery adds nothing. Scope is not a reachable cause for a claimed task (its entry is frozen in scope); supersession is.
- **No new durable artifact.** The view is derived from persisted records; no producer, format or producer-map change.

**Done so far:** locked read; recovery view (`tests/core/test_multi_task_recovery.py`, every row, and every "not eligible" row also checks `retry_task` refuses and writes nothing); the one scenario-style retry test (`tests/core/test_multi_task_retry_scenario.py`: fail, retry, succeed, report, gate, close, fresh process at every boundary, dependent released, failed attempt kept byte for byte).

**Full WS-5 review** (standalone `kapisch-reviewer`, 2026-12-20, `f1b3d2a..83b5327`): findings WS5-PR-001 and 002 (P1: result publication must own a plain-JSON report before validation and acknowledgement; result `workspace_id` must be an exact built-in string), 003 (P1: admission reads governing inputs at the resolved commit, disables replacement objects and lazy fetches, and revalidates repository identity and HEAD before publication), 004 (P2: missing dependency reuse assessment gives the report/gate or replacement action independently of eligibility), 005 (P2: caller input serialization happens before the exclusive lock, with its failure raised inside in order), 006 (blocking conformance tests added), 007 (weak enum and report-currentness assertions fixed) and 008 (contract/schema wording, plan and tracker reconciled) were fixed with regression tests. The blocking tests cover E5 staged governing input, missing Git object, replaced object, checkout interleaving; E8 invalid predecessor at a closed restart; E10 supersession and gate withdrawal with a claimed dependent; E11 crash residue and lost claim response; E20 adapter terminal facts; E21/E23 outdated checkpoint target and recovery; and the new admission recheck. The bounded test-only items (E5 static removed/foreign checkout and divergent commit, E7 exhausted task removed Outcome, E14 one-node public retry, E18 issue independence, E20 cancellation then a new task ID, E23 open initial claim removal and later revision) were subsequently closed; E20 narrows to open claims without terminal evidence for unresolved stops and the portable adapter classification fixtures now match decision (i). The matrix below records coverage; production adapter classification enforcement remains WS-11/12 and extended fresh-process coverage remains WS-10.

**Review** (standalone `kapisch-reviewer`, 2026-12-20, over slice 6 fixes plus part 1): WS5-S6-007 stayed open (an unownable declaration fell through to the caller's object; now it is replaced by an empty declaration and refused at the capability check, with a duplicate-serialized-key test on claim and retry), WS5-S7-001 (a rejected dependency reuse now gives `replace_task`; `reuse_rejected`) and WS5-S7-002 (the scenario checks a fresh process after every publication, splits the final report and gate, asserts B stays blocked until the gate and that no authority file changed) were fixed. Accepted: S7-003 (status takes the Run lock, which needs writable lock storage that Run creation already establishes; documented in the contract, no new error translation), S7-004 (test-strength nits; the retry's effect is asserted by the retry suite and the scenario).

**Conformance matrix** (design section 9, E1 to E23; modules are `tests/core/test_multi_task_<name>.py`; `retry`, `recovery`, `matrix`, `scenario`, `retry_isolation` and `conformance` mean `retry`, `recovery`, `retry_matrix`, `retry_scenario`, `retry_isolation` and `conformance_gaps`). Coverage came from an `oracle` read of the suites on 2026-12-20, plus the slice 7 tests and the subsequent E13/E18/E20 gap closure:

| Case | Covered by | Not covered |
| --- | --- | --- |
| E1 | scenario (fail, retry, succeed, dependent released, authority bytes unchanged); retry | |
| E2 | matrix (a failed write in a dirty primary checkout: the retry from it is refused, the one from a clean linked checkout is admitted, and the primary's tracked, staged and untracked state is unchanged); retry | |
| E3 | retry (three claims); attempt_reports (the tip closes the Run) | |
| E4 | retry (open claim); recovery (`open_claim`) | |
| E5 | retry (moved checkpoint, index-only dirt, occupancy); recovery (`inputs_changed`); records (frozen entry); conformance (stale staged governing input, missing object, divergent commit, removed or foreign supplied checkout, removed original worktree with surviving checkout); execution (replacement object, checkout interleaving) | |
| E6 | carry_forward; retry (changed authority and digest); recovery (`authority`) | |
| E7 | retry (budget kept across removal after two attempts); recovery (`exhausted`); matrix (reintroducing an exhausted task keeps it exhausted; removal unblocks the Run and closes with the exhausted task disposed `removed`) | |
| E8 | execution and retry (local-only declaration, owned copy); attempts; conformance (missing, unsupported and blank-reason predecessor local-only declaration at a closed restart) | |
| E9 | result_attempts | |
| E10 | execution (superseded, withdrawn gate); recovery; conformance (claimed dependent kept while a new one is denied, both transitions) | |
| E11 | store; result_attempts; scenario (fresh process at every boundary from the first claim); conformance (crash residue, lost retry response) | |
| E12 | retry (barrier-synchronized contenders); matrix (revision against retry) | |
| E13 | scenario (verified: cold restart at every E1 boundary — before the first claim, after each claim, result, retry, report, gate and dependent step, and after Outcome); status_lock | extended fresh-process coverage for the other focused cases (deferred to WS-10) |
| E14 | scenario (public one-node retry, report, gate, Outcome, and legacy dispatch rejection of the one-node expanded Run); task_contract dispatch tests | |
| E15 | attempts; store; validation; carry_forward | |
| E16 | retry; records; matrix (both orders with the revision asserted, concurrent, unresolved claim on a removed task) | |
| E17 | carry_forward | |
| E18 | retry; recovery (readiness blockers); retry_isolation (direct, transitive, task-local, unrelated and run-wide issues; predecessor eligibility withdrawal; independent branch progress; successful predecessor retry refused; literal recovery views, retry admission/refusal and unchanged bytes on refusal) | |
| E19 | attempt_reports; aggregation; store | |
| E20 | retry (interrupted, cancellation wins); carry_forward; recovery (`cancelled`); conformance (adapter terminal facts and observation-driven portable adapter fixture: confirmed operator stop is `cancelled`, unresolved operator stop or vanished worker leaves the claim open with occupancy retained and retry refused, confirmed interruption without stop intent is `interrupted`, cancellation without launch is `cancelled`, cancelled attempt continues through a new task ID under new approval) | production adapter stop-classification enforcement (WS-11/12) |
| E21 | carry_forward (historical replay) | |
| E22 | execution; retry; matrix | |
| E23 | recovery (every row, every blocked row also refused by `retry_task`; stale and rejected assessments; cancelled before exhausted); matrix (removed task with an open retry claim keeps the adapter action and occupancy, refuses closure, then closes after the result, report and gate; removed task with an open initial claim and an unrelated later revision keeps occupancy and closure refusal, then closes after the result, report and gate); conformance (outdated checkpoint target) | |

**Remaining scope deferrals:** no bounded test-only conformance gap from E5, E7, E14, E20 or E23 remains open. Production adapter stop-classification enforcement is deferred to WS-11/12, and extended fresh-process coverage beyond E13's E1-boundary requirement is deferred to WS-10. The design stays frozen; the full review's blocking cases are covered above. Tracker updated to `IMPLEMENTED / AWAITING REVIEW` after the fixes; never DONE before a verified merge.

## Python 3.14

The core package now requires Python 3.14 (`core/pyproject.toml`), and the `ci` job runs on 3.14. The `kapisch-validation` plugin still declares 3.11 and keeps its Windows CI job on 3.11; its Linux steps in the `ci` job now run on 3.14 as well.
