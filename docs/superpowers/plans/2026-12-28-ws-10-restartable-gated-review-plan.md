# WS-10 slice 1: one restartable gated review — plan

**Date:** 2026-12-28\
**Status:** Reviewed once by `kapisch-reviewer` (`gpt-6.3-astra`, high); WS10-R1 to R7 applied. No open decision blocks this slice.\
**Baseline:** `origin/main`, `c10ccb7` (PR #103)\
**Scope source:** [tracker, next recommended slice](../product-realignment-tracker.md#next-recommended-vertical-slice); [amendment, Phase 3](2026-11-05-kapisch-execution-order-amendment.md)

## 1. Entry gate

| Check | Evidence | Result |
| --- | --- | --- |
| Suites on the baseline | 1534 `tests/core`, 18 `tests/conformance`, Python 3.14.4 | pass |
| Phase 1 exit (AC2–AC4, AC6 portable) | Tracker: WS-2, WS-4, WS-5, WS-6 `DONE` (PR #86, #93, #94, #96) | accepted from tracker and green suite; no clause-by-clause audit |
| Phase 2 exit, AC5 | `tests/core/test_multi_task_review_acceptance.py` `ScenarioTests` | demonstrated with the deterministic fake reviewer |
| Phase 2 exit, AC11 | Same file, `GraphFreeTests`; review requirements and citations are optional, coordinator gates are not | thin: proves standalone validation writes nothing, not a whole standalone review |
| Phase 2 declared | Tracker: WS-3 `AWAITING REVIEW`, WS-3.1 `IN PROGRESS` | **not declared**; the owner's WS-10 start instruction is read as sequencing approval for this slice only |

## 2. Existing public contract

- **Request:** no defined shape. `core/contracts/roles/reviewer.md` says the request states `independent_context` and `read_only`, and that the adapter owns both.
- **Return:** one `review_report/1`, or a findings-only scope blocker and no report.
- **Binding:** `record_review_report` accepts an `attempt` target naming a stored result, with `revision.base` equal to the claim's `base_commit`. It checks the shape of the revision and provenance, not whether they are true or match the invocation.
- **Gap (KR102-10, KR102-11):** nothing compares a return with the request. A structurally valid report that claims independence the adapter did not observe satisfies a gate.

## 3. A return that contradicts its invocation

The tracker requires inconsistent provenance to stay blocked and limits this slice to admission. The kernel cannot detect it, and the adapter may not repair a report.

**Rule, for the current invocation:** such a return is not admitted as review evidence; the adapter asks for no other review of that result, stops and tells the human. This does not change `task-first.md`'s recording rule, which governs what must be recorded before another review.

**Open, for the failure path:** whether such a return is retained, above all a non-pass one (record it, or a durable trace of it), and how a restart learns of the refusal. Nothing durable remembers it, so after a restart status shows only `required review is missing` and nothing enforces the stop.

## 4. Design

No change under `core/kapisch_core/`. If the scenario needs one, stop and report.

**Request** (in memory, never persisted): `{lenses, target, provenance}`. `target` is the full `attempt` target: result binding from status, `base` from the claim, `head` and `working_tree_digest` from the public `review_snapshot` helper. `lenses` come from the claim-bound WorkOrder. `provenance` is the adapter's observation.

**Reviewer fake:** captures the snapshot itself before and after reviewing, returns what it observed, and returns a scope blocker instead of a report if a capture fails, the two differ, or `head` is not the requested one. The fixture is an isolated clean Git checkout with a tracked governing input.

**Return acceptance**, in the adapter before `record_review_report`: one JSON object without duplicate keys; `validate_review_report`; `target` equal to the requested one; `provenance` equal to the requested one. Anything else is not recorded.

**Lost publication response:** the adapter notes `records.reviews` (empty), records, then exits without the response. A fresh process requires exactly one new stored review, loads it through `load_review_report`, and checks its result, lens, verdict, provenance and snapshot facts. It never calls the reviewer or `record_review_report`.

**Adapter interface:** `capabilities()`, `start(invocation)`, `collect(handle)`, the amendment's minimal set, used for both worker and reviewer. Handles stay in the adapter and never enter a record.

**Graph:** read-only task `a` requiring `testing_verification`; read-only `b` depending on `a`. Each phase is a new `python -m` process that receives only the roots, the `run_ref` and the adapter configuration:

1. Approve and publish the WorkOrder.
2. Claim, run and record `a`.
3. Aggregate; an `eligible` entry without citations is refused; then publish the pending gate. `b` is not ready and its claim is refused.
4. Review `a`; lose the response.
5. Reconcile: exactly one stored review.
6. Before the gate, status says `a new review gate is required: a: testing_verification` and `b`'s claim is refused. Aggregate and gate citing the report: `b` becomes ready.
7. Claim `b`; a second claim is refused (`task already claimed`). Run and record it.
8. Aggregate, completion gate, Outcome.
9. `validate_outcome`.

**Negative cases** (each ends with `b` not ready and its claim refused; assert exact diagnostics):

| Case | Recorded | Refusal that proves it |
| --- | --- | --- |
| `fail` | yes | otherwise valid gate with the citation, on a fresh aggregation: `required review failed` |
| observed not independent, stated faithfully | yes | same: `review is not independent` |
| claims independence not observed | no | empty `records.reviews`, status `required review is missing` |
| other `working_tree_digest` than requested | no | same |
| malformed `provenance` | no | same |

Unavailable read-only enforcement alone is not a negative case.

**Parity:** both adapters run one shared approval and WorkOrder, with different workspace IDs, evidence file names and report prose. Within each Run, require nonempty expected evidence per task and check the chain result → aggregation → accepting gate → Outcome, including the cited report. Then compare approval scope, dependencies and review requirement; per task `state`, `eligibility`, `blocking_reasons`, `review_blockers`; `ready`; Outcome dispositions; evidence SHA-256 values; lens verdicts and provenance. Identifiers, refs, commits, timestamps and report bytes are excluded.

**Consumed status fields** (tracker entry item): `records.{workorders,decisions,aggregations,reviews}`, `tasks[t].{state,eligibility,blocking_reasons,review_blockers,review_evidence,attempts,in_head}`, `awaiting_gate`, `ready`, `closed`. Policy: keys may be added; removing or renaming a consumed key, or changing a review diagnostic text, is a contract change.

## 5. Files

| File | Change |
| --- | --- |
| `tooling/conformance/gated_review.py` | New: adapter protocol, return acceptance, phase entry point |
| `tooling/conformance/gated_review_adapters.py` | New: deterministic and configurable fake |
| `tests/conformance/test_gated_review.py` | New: positive, negative, parity; CI already runs this directory |
| `core/contracts/task-first.md`, `multi-task-reference.md` | Request and return rule (neither is in the CoreBundle) |
| `docs/superpowers/product-realignment-tracker.md` | Status; drop the stale "KR102-07 in progress" and baseline lines |

## 6. Verification

`tests/core`, `tests/conformance`, bundle `--check`, `ruff`, `code-gates run` with the conformance suite as test command (CRAP, Dryer, mutation; `scripts/run-code-gates.sh` covers only `tests/core`, and no core Python changes here), `git diff --check`. Negative controls, each applied temporarily and required to turn a named test red: remove the provenance comparison; remove the target comparison; make gate review enforcement a no-op in the core. Then a final independent review of the diff against this plan and the governing specs.

The final review (`gpt-6.3-astra`) returned WS10-I01 to I09. I01 (a review removed `drift.txt` from the checkout), I02 (fixture Git commands obeyed inherited `GIT_*`) and I03 to I09 are fixed; the contract assertion suggested with I03 is not added, because a test that pins wording proves no behaviour.

A review of that delta returned WS10-I10 (`finish` ran a worker before checking that the claim was open and belonged to the adapter's workspace) and I11 (a global Git ignore could hide the drift file). Both are fixed: `finish` refuses first, and drift is simulated in the second snapshot, so no review writes to the checkout.

Results on the final code:

- `tests/core` 1534 and `tests/conformance` 34 pass; `ruff`, bundle `--check` and `git diff --check` are clean.
- Thirteen negative controls turned a named test red: provenance comparison, target comparison, gate review enforcement, drift detection, one for each of I01, I02, I04, I05, I06, I07 and I08, and two for I10.
- `code-gates run --mutate-all` without a waiver, fresh coverage directory: exit 0, CRAP at most 9.0, Dryer reports no duplicates.
- Mutation: 63 of 67 killed, none survived, 4 skipped as uncovered. An earlier run left 10 survivors: the `[-1]` indexes became one-element unpacking (a fixture precondition: one attempt per task, one WorkOrder), the unneeded `sort_keys` and `exist_ok` went, and `worker_invoked` and the required CLI arguments are now asserted. The 4 skipped (`revision_seq`, the worker output path, the `review_evidence` fallback, the adapter choice) sit on continuation lines that LCOV does not list; applied one at a time to a copy, each turns a named test red.
- `python -m unittest discover -s tests` runs the 18 version-policy and marketplace tests. In a clone under `.worktrees/` with the user's global Git hook, `main` and this change fail the same 7; in a neutral clone without it, both pass 18 of 18.
- One conformance run failed once during verification and was not captured; 12 repeats passed.

## 7. Deferred, not implemented here

| Item | Gap |
| --- | --- |
| KR102-08 | Greedy dispute choice in recovery; this slice asserts no recovery advice |
| KR102-09 | Pending human question and directed re-review are not persisted; failure-path slice |
| KR102-10 | Shipping the request/return to installed hosts: WS-11, WS-8 |
| KR102-11 | Worker and workspace reconciliation: rest of WS-10. Host enforcement: WS-11/12 |
| KR102-14 | Dot-prefixed governing path segments stay unsupported (refused), except `.kapisch` as first segment; fixtures use none |
| PR #103 | Accepting an attempt already replaced by a retry; watermark floors implied only through aggregation triggers, revision succession or gate issue task IDs. No global ordering |
| Other | Full `review_evidence` decision list; re-review after a claimed dependant changed files; unsupported capability, interrupted and late-result fakes; recovery from a failed review; real adapters |
