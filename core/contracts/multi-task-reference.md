# Expanded multi-task reference

What a coordinator or host adapter supplies to, and reads back from, an expanded Run. The rules, refusal order and meaning of each record are in [task-first.md](task-first.md#expanded-multi-task-format); this file does not repeat them. `tests/core/test_contract_reference.py` compares the signatures and tables here with the code.

## Entry points

Import from `kapisch_core.multi_task` unless a module is named. `state_root` and `source_root` are a `str` or `pathlib.Path` (see "Validation and restart"). `run_ref` is the string `create_multi_task_run` returns, `.kapisch/runs/<run_id>/run.json`. Every refusal is a `kapisch_core.task_contract.ContractError` (a `ValueError`); a lock that cannot be opened raises `OSError`.

```python
create_multi_task_run(state_root, *, source_root) -> str
publish_multi_task_decision(state_root, run_ref, decision, *, source_root) -> Stored
publish_multi_task_applicability(state_root, run_ref, applicability, *, source_root) -> Stored
publish_workorder_revision(state_root, run_ref, workorder, *, source_root) -> Stored
claim_task(state_root, run_ref, task_id, *, source_root, workspace_id, capabilities) -> Stored
retry_task(state_root, run_ref, task_id, *, source_root, workspace_id, capabilities,
           expected_result_ref, expected_result_digest,
           expected_workorder_ref, expected_workorder_digest,
           review_remediation=None) -> Stored
record_attempt_result(state_root, run_ref, task_id, report, *, source_root,
                      workspace_id, claim_ref, claim_digest) -> Stored
record_effect_observation(state_root, run_ref, observation, *, source_root) -> Stored
record_review_report(state_root, run_ref, report, *, source_root) -> Stored
load_review_report(state_root, run_ref, report, *, source_root) -> Stored   # report: {ref, digest}
review_decision_request(decision_type, report, lens, *, finding_ids=None,
                        failed_report=None, reason=None) -> dict[str, str]   # {subject, scope, answer}; report, failed_report: Stored
record_aggregation(state_root, run_ref, report, *, source_root) -> Stored
record_gate(state_root, run_ref, gate, *, source_root) -> Stored
publish_multi_task_outcome(state_root, run_ref, *, source_root) -> Stored
multi_task_status(state_root, run_ref, *, source_root) -> dict[str, Any]
```

From `kapisch_core.task_contract`:

```python
validate_run(state_root, run_ref, run_digest=None, *, source_root) -> dict[str, Any]   # {"run": envelope, "workorder": head record or None}
validate_outcome(state_root, run_ref, *, source_root, capabilities) -> dict[str, Any]  # the Outcome record
```

`capabilities` is required by `validate_outcome`'s signature; an expanded Run does not read it, so pass `{}`.

`Stored` has three attributes: `ref` (portable path relative to `state_root`), `digest` (lowercase SHA-256 of the stored file bytes) and `record` (the parsed object, including anything the kernel added).

## Common value rules

- **text:** a string that is not blank.
- **ID** (`decision_id`, `workorder_id`, `task_id`, `workspace_id`, `finding_id`): `[A-Za-z0-9][A-Za-z0-9_-]*`.
- **digest:** 64 lowercase hex characters.
- **binding:** exactly `{ref, digest}`.
- Records are plain JSON objects. A non-object or a value that is not JSON is refused.

## `capabilities`

An object from capability name to `{"status": "supported", "reason": <text>}`:

```json
{"local_execution_only": {"status": "supported", "reason": "no remote credentials"},
 "read": {"status": "supported", "reason": "adapter reads the checkout"}}
```

A claim needs `local_execution_only` plus every name in the task's `required_capabilities`. Any other `status`, or a missing or blank `reason`, counts as unsupported. Extra names are allowed and the whole declaration is stored in the claim.

## HumanDecision

`publish_multi_task_decision(..., decision, ...)`. Written to `decisions/<decision_id>.json`.

| Field | Required | Value |
| --- | --- | --- |
| `decision_id` | yes | ID, unique in the Run |
| `run_id` | yes | this Run's id |
| `question_id`, `question`, `answer`, `subject`, `scope` | yes | text |
| `decision_type` | yes | `answer`, `correction`, `approval`, `risk_acceptance`, `external_effect_authorization`, `review_remediation`, `review_exception`, `review_override`, `review_dispute` |
| `source_kind` | yes | `direct_operator`, `operator_reported_external`, `external_artifact` |
| `governing_inputs` | yes | list, may be empty, of exactly `{ref: <text>, digest: <digest>}` |
| `source_ref` | with `external_artifact` | text |
| `approving_party` | no | text |
| `supersedes` | no | non-empty list of exactly `{decision_id, decision_ref, decision_digest}`, distinct targets, each an existing decision of this Run, no cycle |

Validation does not interpret other keys, but they are stored, so they count in the digest and in the identical-bytes comparison. The four `review_*` types refuse them.

- Only an `approval` with non-empty `governing_inputs` authorizes a WorkOrder, whose `subject` and `scope` must equal the decision's exactly.
- **Governing inputs are checked in three steps.** A `ref` of the *portable form* has segments `[A-Za-z0-9][A-Za-z0-9._-]*`, except that the first may be `.kapisch`; spaces, `..` and other dot-names such as `.gitignore` or `.github/` are not.
  1. Publishing the decision checks shape only: any non-blank `ref`, duplicates allowed, possibly empty.
  2. Publishing a WorkOrder also requires the approval's own list to be non-empty, with unique portable refs, even when the applicability carries `original_governing_inputs`. That list is not checked for freshness.
  3. The assessed list (applicability and WorkOrder `governing_inputs`) follows the same rules, and on a new revision each `ref`, relative to `source_root`, is tracked and HEAD, the index and the working tree all hash to `digest`. It may differ from the approval's list only with `original_governing_inputs`.
- A revision whose `decision_id` differs from the head's must use an approval no earlier revision bound, even if its task edits would not need a new approval. There is no switching back.
- For `review_*` types see "Review gate" and build `subject`, `scope`, `answer` with `review_decision_request`. For `external_effect_authorization` see "Uncertain remote effects".

## Applicability

`publish_multi_task_applicability(..., applicability, ...)`. Written to `applicability/<n>.json`; identical content returns the existing slot.

| Field | Required | Value |
| --- | --- | --- |
| `decision_id` | yes | the decision's |
| `decision_ref`, `decision_digest` | yes | `ref`, `digest` of the published decision |
| `answer_digest` | yes | SHA-256 of the UTF-8 bytes of the decision's `answer` string |
| `subject`, `scope` | yes | equal to the decision's |
| `governing_inputs` | yes | non-empty list of bindings, unique portable refs; checked for shape here, for freshness by the WorkOrder |
| `result` | yes | `applicable`, `not_applicable`, `ambiguous`, `reassessment_required`; only `applicable` is published |
| `reason` | yes | text |
| `original_governing_inputs` | no | must equal the decision's `governing_inputs`; without it, `governing_inputs` must equal them |

Validation does not interpret other keys, but they are stored, so they count in the digest and in the identical-bytes comparison.

## WorkOrder

`publish_workorder_revision(..., workorder, ...)`. Written to `workorders/<revision_seq>.json`. Exactly these keys:

| Field | Value |
| --- | --- |
| `run_id` | this Run's id |
| `workorder_id` | ID; the same in every revision |
| `revision_seq` | integer: the next slot, 1 first |
| `decision_id`, `decision_ref`, `decision_digest` | the approval |
| `applicability_ref`, `applicability_digest` | from the published applicability |
| `subject`, `scope` | text, equal to the decision's |
| `governing_inputs` | equal to the applicability's; fresh in `source_root` |
| `tasks` | non-empty list of task entries |

Task entry:

| Field | Required | Value |
| --- | --- | --- |
| `task_id` | yes | ID, unique ignoring case; keeps its case across revisions |
| `scope`, `scope_reason` | yes | text |
| `scope_result` | yes | `in_scope`, `out_of_scope`, `ambiguous`; only `in_scope` can be claimed |
| `acceptance_criteria`, `required_capabilities` | yes | non-empty lists of text |
| `depends_on` | yes | list of declared task IDs, no duplicate, no self, no cycle |
| `repository_access` | yes | exactly `{"mode": "read"}` or `{"mode": "write"}` |
| `write_targets` | yes | `[]` for `read`, non-empty for `write`. Relative paths without `\`, empty, `.` or `..` segments, not under `.kapisch/`; a trailing `/` covers a directory |
| `evidence_inputs` | no | list of `{input_id, source_ref, source_version}` (non-empty strings) with optional `sha256` (digest) |
| `review` | no | exactly `{lenses, exceptions}`: `lenses` non-empty and unique from the eight in `kapisch_core.review_report.REVIEW_LENSES`; `exceptions` `none` or `blocking_p2` |

Rules for later revisions are in "WorkOrder revisions".

## Claim

`claim_task` and `retry_task` take no record. `workspace_id` is an ID the adapter gives the checkout it passes as `source_root`. Read back `record`: `attempt_id`, `output_ref` (a directory under `state_root`, for the adapter's evidence files), `mode`, `base_commit`; the other fields are in "Claim and result". `retry_task` takes the `expected_result_*` pair from `tasks[t].attempts[-1].result` and the `expected_workorder_*` pair from `records.workorders[-1]`.

`review_remediation` is exactly `{lens, report: binding, decision: binding}`.

## Attempt result report

`record_attempt_result(..., task_id, report, ...)`. Exactly:

| Field | Required | Value |
| --- | --- | --- |
| `status` | yes | `succeeded`, `failed`, `interrupted`, `cancelled` |
| `worker_invoked` | yes | boolean |
| `reason` | yes | text |
| `uncertain_effects` | no | non-empty list of distinct `{operation, target}` (text) |

`claim_ref` and `claim_digest` are the claim's `ref` and `digest`. The adapter writes evidence files under `state_root/<output_ref>` before the call; a missing directory means no evidence. Evidence is a regular file, at any depth, whose every path segment below `output_ref` matches `[A-Za-z0-9][A-Za-z0-9._-]*`. A symlink, special file or other name (a space, a leading dot) is recorded as a permanent scope violation, which bars `eligible`. For the latest attempt of a write task the claim's `base_commit` must be HEAD of `source_root` or an ancestor of it, otherwise the call is refused; this is looser than a retry, which needs HEAD equal to `base_commit`. The returned `record` adds `evidence` (`[{ref, sha256}]`), `scope_violations` (`[{path, reason}]`) and, for write tasks, `outputs`.

## Effect observation

`record_effect_observation(..., observation, ...)`. Exactly:

| Field | Value |
| --- | --- |
| `run_id` | this Run's id |
| `result_ref`, `result_digest` | the result that reported the effect |
| `operation`, `target` | equal to the reported effect |
| `outcome` | `occurred`, `not_occurred` |
| `source` | text |
| `capabilities` | `{"authoritative_effect_query": {"status": "supported", "reason": <text>}}`; no other name |

## Review report

`record_review_report` takes a `review_report/1`. Its fields and lenses are defined in [roles/reviewer.md](roles/reviewer.md); `kapisch_core.review_report.validate_review_report` checks it. An expanded Run additionally needs an `attempt` target: see "WorkOrder revisions". Review decisions are defined in [Review gate](task-first.md#review-gate).

`review_decision_request` takes, per type, exactly these optional arguments:

| `decision_type` | Arguments |
| --- | --- |
| `review_remediation` | none |
| `review_exception` | `finding_ids` |
| `review_override` | `failed_report` (`Stored`), `reason` |
| `review_dispute` | `finding_ids`, `reason` |

`finding_ids` is a non-empty list of distinct IDs; `reason` is text.

Resubmitting the report that is still current writes nothing. Before publishing, note the stored reports (`records.reviews`). After a lost response, read them again (`load_review_report`): a matching report published since then is recorded. Otherwise resubmit only if no report published since then covers an overlapping lens of that result; earlier ones do not prevent it. If one does, or the noted inventory is lost, do not resubmit: an old return could become the newest evidence.

## Aggregation report

`record_aggregation(..., report, ...)`. Written to `aggregations/<sequence>.json`. Exactly:

| Field | Value |
| --- | --- |
| `run_id` | this Run's id |
| `sequence` | integer: `len(records.aggregations) + 1` |
| `workorder_ref`, `workorder_digest` | `records.workorders[-1]` (the head) |
| `trigger` | `{text}` or `{text, ref, digest}`: `ref` is a portable reference under `.kapisch/runs/<run_id>/` to an existing file holding one JSON object (no duplicate keys, `NaN` or infinity), with no symlink leaving the Run; `digest` is the SHA-256 of its stored bytes. Use an existing record or a file under an attempt's `output_ref`; any other new entry in the Run directory makes the Run fail closed |
| `contradictions`, `unresolved_questions` | lists of strings, may be empty |
| `tasks` | one entry for every task ID ever published |

Task entry:

| Field | Required | Value |
| --- | --- | --- |
| `task_id` | yes | |
| `in_head` | yes | boolean: the task is in the head WorkOrder |
| `status` | yes | `not_started`, `missing` (claimed, no result), `succeeded`, `failed`, `interrupted`, `cancelled` |
| `findings` | yes | string, may be empty |
| `evidence_refs` | yes | list of `{ref, sha256}` copied from the described result's `evidence`; `[]` without a result |
| `claim_ref`, `claim_digest` | unless `not_started` | the described attempt's claim |
| `result_ref`, `result_digest` | for the four result statuses, otherwise absent | its result |
| `earlier_attempts` | for attempt 2 or 3, otherwise absent | one item per earlier attempt, in order, each exactly `{claim_ref, claim_digest, result_ref, result_digest, status, evidence_refs}` |

A `not_started` entry describes attempt 0; otherwise the described attempt is number `len(earlier_attempts) + 1`, an absent list counting as empty. A report is current only when it describes each task's newest attempt at its persisted status. Read result `evidence` from `state_root/<result ref>`.

## Gate

`record_gate(..., gate, ...)`. Written to `gates/<n>.json`, `n` being the judged report's sequence. Exactly:

| Field | Required | Value |
| --- | --- | --- |
| `report_ref`, `report_digest` | yes | the judged report, usually `records.aggregations[-1]` |
| `tasks` | yes | one entry per task in that report |
| `issues` | yes | list, may be empty, of `{description, affected_task_ids}` (non-empty list of published task IDs) or `{description, run_wide: true}`, `description` text |
| `completion` | no | exactly `{complete: true, reason, decision_set}`, `reason` text |

`review_seq` is written by the kernel; supplying it is refused. `decision_set` is every decision of the Run as `{decision_id, decision_digest}` sorted by `decision_id`: map each `records.decisions` entry's `digest` to `decision_digest`.

Task entry:

| Field | Required | Value |
| --- | --- | --- |
| `task_id` | yes | |
| `eligibility` | yes | `eligible`, `ineligible`, `pending` |
| `reason` | yes | text |
| `accepted_result_ref`, `accepted_result_digest` | exactly when `eligible` | the result the report describes, which must be the newest and `succeeded` |
| `reviews` | exactly when `eligible` and the task has `review` | one citation per required lens, in the requirement's order |
| `carry_forward` | no | see below |

A review citation:

| Field | Required | Value |
| --- | --- | --- |
| `lens` | yes | the required lens |
| `report` | yes | binding from `tasks[t].review_evidence` |
| `exception`, `override` | no | binding of that decision |
| `disputes` | no | non-empty list of decision bindings, unique and ordered by `ref` |

Disputes must name disjoint findings, each blocking, not `P0` and with `restriction` `none`; publishing a dispute does not check this. An `exception` names exactly the blockers left. See "Review gate".

`carry_forward`, see "Carry-forward":

| Field | Value |
| --- | --- |
| `purpose` | `reuse_result`, `retry_checkpoint` |
| `verdict` | `compatible`, `incompatible` |
| `reason`, `source_result_ref`, `source_result_digest`, `target_workorder_ref`, `target_workorder_digest` | text |

## Outcome

`publish_multi_task_outcome` takes no record. The stored object is `run_id`, `workorder_ref`, `workorder_digest`, `report_ref`, `report_digest`, `gate_ref`, `gate_digest`, `decision_set` and `tasks`, each `{task_id, disposition: accepted|removed}` with the final attempt's `claim_*` and `result_*` pairs where they exist and `effect_releases` when its result reported effects.

## Reading status

`multi_task_status` returns:

| Key | Value |
| --- | --- |
| `records` | `run` (binding); `decisions` (`{decision_id, ref, digest}`, by ID); `applicability`, `workorders`, `aggregations`, `gates`, `reviews` (bindings, oldest first) |
| `tasks` | by `task_id`, see below |
| `ready` | head task IDs that pass persisted claim readiness |
| `awaiting_aggregation`, `awaiting_gate`, `completion_possible`, `closed` | booleans |

Each task has `in_head`, `scope_result` (null when removed), `state` (`not_started`, `ready`, `blocked`, or once claimed `missing` or the newest result status), `eligibility` (from the latest gate, or null), `blocking_reasons`, `retry_eligible`, `retry_blocker`, `next_action` (see "Recovery view") and `unresolved_effects` (`{operation, target, subject, scope}`). `attempts` (`{claim, result?, observations?}`, bindings) is present once claimed; `review_blockers` and `review_evidence` only for a reviewed task (see "Review gate"). Status carries bindings, not record bodies; read a body from `state_root/<ref>`.

## Order of calls for one Run

1. `create_multi_task_run` → `run_ref`; `run_id` is its third path segment.
2. `publish_multi_task_decision` (an `approval`) → decision `ref`, `digest`.
3. `publish_multi_task_applicability` → applicability `ref`, `digest`.
4. `publish_workorder_revision` → the head.
5. For each task in `ready`: `claim_task`, run the worker, `record_attempt_result`.
6. For a reviewed task: `record_review_report` for every report returned, except one that contradicts its request (`task-first.md`, "Request and return").
7. `record_aggregation`, then `record_gate` on it. A dependent task becomes `ready` only when the latest gate marks its predecessors `eligible`, so repeat 5–7 per wave.
8. The last gate carries `completion`. When `completion_possible` is true, `publish_multi_task_outcome`.
9. `validate_outcome` from a fresh process if wanted.

Check `closed` before step 8. `completion_possible` can stay true on a closed Run, which refuses every publication: after a lost response, read the Outcome with `validate_outcome` instead.

A claim needs a checkout with no uncommitted change outside `.kapisch/`, so after a write task either commit its accepted output or claim the next task with a different checkout as `source_root`; a retry needs the original `base_commit` as HEAD. Committing needs its own authorization. While a reviewed write task may still need review, leave its workspace unchanged and use another checkout, one that holds the inputs the next task needs.

After a restart, `run_ref` is the only Run identifier needed: take every binding from `records` and `tasks[t].attempts`. The host must still supply `state_root`, `source_root` and the adapter's `workspace_id`-to-checkout mapping, none of which the Run stores, and reading a result body needs its files.

| Binding a call needs | Source |
| --- | --- |
| decision | `records.decisions` |
| applicability of the head | the `applicability_ref` and `applicability_digest` in the head WorkOrder body |
| applicability for a new revision | `records.applicability[-1]` when its body has the intended `decision_ref` and `governing_inputs`; otherwise publish a new assessment and bind what that call returns. Completion needs the head to bind the newest record, and identical content returns its older slot, so give the new assessment its own `reason` |
| head WorkOrder | `records.workorders[-1]` |
| claim, result | `tasks[t].attempts[-1].claim`, `.result` |
| report to gate | `records.aggregations[-1]` |
| review report | `tasks[t].review_evidence` |
