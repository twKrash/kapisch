# Task-first contract

The single-task format covers one persisted Run, one authorized WorkOrder containing exactly one task, one Attempt, one aggregation report, and a coordinator-produced Outcome. It does not schedule tasks, retry work, or invoke an LLM; the expanded multi-task format is specified in its own section at the end. Files are project-relative JSON references with SHA-256 digests over exact bytes.

## Portable records and authority

The canonical layout is relative to `state_root`, the primary checkout that owns durable state:

```
.kapisch/runs/<run_id>/run.json
.kapisch/runs/<run_id>/workorder.json
.kapisch/runs/<run_id>/decisions/<decision_id>.json
.kapisch/runs/<run_id>/applicability.json
.kapisch/runs/<run_id>/dispatch-claim.json
.kapisch/runs/<run_id>/attempts/<attempt_id>.json
.kapisch/runs/<run_id>/aggregation.json
.kapisch/runs/<run_id>/outcome.json
```

Before asking any decision question, the coordinator creates the Run with `create_run(state_root)`: it generates a canonical lowercase UUIDv4 and exclusively creates the empty `.kapisch/runs/<run_id>/` directory, so an existing directory fails creation. Never type or invent a Run id. `run.json` is created exclusively later, once the WorkOrder exists. After compaction, restart, or handoff, recover the id from disk, not from conversation: open Runs are Run directories without `dispatch-claim.json`, and if more than one could belong to the task, ask the human rather than guess. A task-first decision request must carry this Run's `run_id`; missing, malformed, or misrouted ids fail closed. A pending-input adapter must not infer identity from a session or process id, and it writes only into an existing Run directory that has no `dispatch-claim.json`; otherwise it blocks the input and tells the user the request may carry a wrong Run id. The host input adapter produces the decision for an explicit pending-request answer; the coordinator produces a separate record for a direct human prompt. Neither path duplicates the other's record. A HumanDecision includes `source_kind`; optional `source_ref` and `approving_party` are absent or non-empty strings, and `external_artifact` requires a non-empty `source_ref`. Portable records contain no session or child-process identity. Pre-realignment HumanDecisions without `run_id` are rejected; there is no migration or fallback.

`state_root` is the canonical primary working tree of the repository (its `.git` is the common Git directory). Every Run artifact, including HumanDecisions, is stored only under `<state_root>/.kapisch/runs/<run_id>/`. `source_root` is the existing primary checkout or linked worktree whose HEAD, index, and working-tree bytes are checked for governing-input freshness. They may be equal, but the harness supplies both explicitly; public kernel entry points take `state_root` positionally and a required keyword-only `source_root`. One private validator accepts the pair only when both are existing Git checkout roots (`rev-parse --show-toplevel` equals each path), both share one common Git directory, and `state_root` is primary (`--git-dir` equals `--git-common-dir`, which is `<state_root>/.git`). Missing roots, bare/separate-git-dir layouts, and other invalid mappings fail with `invalid state_root/source_root mapping`; there is no kernel-side root discovery. Freshness reads use `source_root`; state reads and writes use `state_root`. No machine-specific root is persisted, so a fresh process can validate a Run after its source worktree is removed by supplying a surviving checkout.

## Run-local decisions, reassessment, and supersession

HumanDecisions and all other execution authority are Run-local. A HumanDecision has a required `run_id` equal to its owning Run. Its `decision_ref` must be exactly `.kapisch/runs/<run_id>/decisions/<decision_id>.json`; a reference to another Run fails with `decision reference is outside its Run`, and a missing, non-string, or mismatched record field fails with `decision run mismatch`. Decision IDs are unique only within that Run's `decisions/` directory. `question_id` is an opaque non-empty string; there is no global question index or same-question ambiguity rule. No global decision index or authority graph exists, and no file from another Run is read to authorize, revoke, or disambiguate this Run.

Project knowledge is shared; execution authority is not. Before asking, consult relevant tracked documentation, ADRs, approved plans and implementation artifacts, external sources exposed by the harness, and explicitly published instructions. Cite current Git evidence in `governing_inputs`; preserve external provenance with `source_kind` and `source_ref`. Those sources can inform the coordinator's semantic applicability judgment, but a decision from another Run is never reusable permission. If this Run lacks applicable authorization, or coverage is ambiguous, record the Run-local assessment and obtain a new Run-local HumanDecision. A human-approved PR merge makes the approved repository artifacts shared project knowledge; it does not promote or copy a Run-local HumanDecision.

The coordinator assesses whether the exact subject, scope, and action are covered and whether changed inputs require reassessment; semantic judgment stays outside the kernel. A WorkOrder references one decision and one task. The selected authorizing decision must be `approval` with non-empty governing Git inputs; other recognized decisions remain valid records but do not authorize it. The immutable decision and its original `governing_inputs` snapshot are never rewritten. Applicability binds the exact decision ID/reference/digest, answer digest, subject, scope, and assessed inputs. Optional `original_governing_inputs` must equal the decision snapshot exactly. When absent, assessed inputs must equal that snapshot; when present, original inputs are historical and shape/equality checked only. Both snapshots use a list (possibly empty) of exact `{ref, digest}` records with non-empty refs and lowercase SHA-256 digests; duplicate and opaque/non-Git refs are allowed historically. Current assessed inputs are checked against `source_root` HEAD, index, and working tree, and WorkOrder inputs must equal the assessed snapshot. An empty historical decision snapshot cannot authorize dispatch because selected authority and fresh WorkOrder inputs remain non-empty. The approval a WorkOrder selects must also have unique refs of the portable Git form in its snapshot, although that snapshot is not checked for freshness. Decision, applicability, and WorkOrder subject and scope must be byte-for-byte equal; reassessment cannot widen or change subject, scope, or action. Only `applicable` with a non-empty reason permits dispatch; `not_applicable`, `ambiguous`, and `reassessment_required` block with distinct errors. Unknown/malformed result values are invalid, and `superseded` is never a persisted result. When this Run's authorization no longer covers the work, the coordinator records `not_applicable` or `ambiguous` and obtains a fresh Run-local HumanDecision. Per-task authorization bindings and in-scope/out-of-scope DAG rules are WS-4.

Only the human-input boundary may add `supersedes` when producing a new immutable decision. Supersession is prospective, transitive, and dispatch-only. `validate_dispatch` and `claim_dispatch` enumerate and validate only `<state_root>/.kapisch/runs/<run_id>/decisions/*.json` for the owning Run; malformed files fail dispatch closed. A supersedes target in another Run fails with `supersedes target is outside its Run`. Acceptance, claimed Attempts, and completed Outcomes are not re-judged or mutated. Older validators ignore this authority-bearing field; Host producers do not emit it until WS-11.

The supported concurrency model is exactly one active coordinator/authority writer per Run. Independent Runs share no authority graph or cross-Run race. `claim_dispatch` re-reads this Run's decisions after it creates the claim and marks the Run `claimed`; if the selected decision is superseded by then, it fails before the host starts and leaves the claimed Run for operator reconciliation. Because decision files are published atomically, a superseder that a second writer publishes before the claim is always seen, and one published after it is prospective. No lock or distributed synchronization is added. Exclusive claim creation still guarantees one claim per Run.

### Retention of Run history

Retain Run history under `state_root`. Every selected decision and its supersedes chain must remain byte-for-byte unchanged while the Run is validated; superseding decisions must also be retained because deleting one can make an older decision eligible again. Removing a Run directory breaks cold-restart validation and fails closed with the relevant missing-reference error. Retention policy, archival, and garbage collection are owner-decided and out of scope. A source worktree may be removed without deleting Run history.

### Machine-checkable decision contract

The stable block label and field names below are contract metadata, not prose assertions. Diagnostics list kernel-owned stable errors; the `superseded` diagnostic is the prefix before the decision ID. `ContractError` is the existing public error class, not a new exception type.

<!-- ws2-decision-contract -->
```json
{
  "run_identity": {
    "format": "canonical lowercase UUIDv4",
    "producer": "coordinator",
    "creation": "exclusive Run directory via create_run"
  },
  "roots": {
    "state_root": "primary checkout",
    "source_root": "Git checkout"
  },
  "human_decision": {
    "run_id_required": true
  },
  "applicability": {
    "results": [
      "ambiguous",
      "applicable",
      "not_applicable",
      "reassessment_required"
    ],
    "binding_fields": [
      "decision_id",
      "decision_ref",
      "decision_digest",
      "answer_digest",
      "subject",
      "scope",
      "governing_inputs"
    ],
    "optional_fields": [
      "original_governing_inputs"
    ],
    "required_fields": [
      "result",
      "reason"
    ]
  },
  "supersedes": {
    "entry_fields": [
      "decision_digest",
      "decision_id",
      "decision_ref"
    ]
  },
  "error_classes": [
    "ContractError"
  ],
  "diagnostics": {
    "invalid_result": "invalid decision applicability result",
    "ambiguous": "decision applicability result is ambiguous",
    "not_applicable": "decision applicability result is not_applicable",
    "reassessment_required": "decision applicability result is reassessment_required",
    "missing_target": "supersedes target is missing",
    "superseded": "decision is superseded",
    "missing_decision": "missing referenced decision",
    "invalid_run_identity": "invalid Run identity",
    "decision_outside_run": "decision reference is outside its Run",
    "supersedes_outside_run": "supersedes target is outside its Run",
    "decision_run_mismatch": "decision run mismatch",
    "invalid_root_mapping": "invalid state_root/source_root mapping"
  }
}
```
<!-- /ws2-decision-contract -->

## Required record fields

Keys are literal. Missing, mistyped, or contradictory keys fail closed, and
unknown extra keys are ignored except where noted. The dispatch claim and the
Outcome are compared for exact equality, so they must contain exactly the
listed keys.

- **Run:** `run_id`, `workorder_ref`, `workorder_digest`, `dispatch_state`
  (`ready` before dispatch, `claimed` once consumed), `attempt_allocation`
  (`attempt_id`, `output_ref`); optional `advisory_review`; after collection `attempt_ref`,
  `attempt_digest`, `aggregation_ref`, `aggregation_digest`; after publication
  `outcome_ref`, `outcome_digest`.
- **HumanDecision:** `decision_id`, required owning `run_id`, `question_id`,
  `question`, `answer`, `subject`, `scope`, `decision_type`, `source_kind`, `governing_inputs`;
  `source_ref` is required for `external_artifact`; optional `supersedes` follows
  the exact edge schema above.
- **Applicability:** `decision_id`, `decision_ref`, `decision_digest`,
  `answer_digest`, `subject`, `scope`, `governing_inputs`, `result`, `reason`;
  optional `original_governing_inputs` carries the historical snapshot,
  plus `host_native_fallback_authorized` and `fallback_authorization_reason`
  for the host-native fallback. `answer_digest` is SHA-256 over the UTF-8 bytes
  of the `answer` string itself, not over a file.
- **WorkOrder:** `workorder_id`, `decision_id`, `decision_ref`,
  `decision_digest`, `applicability_ref`, `applicability_digest`, `subject`,
  `scope`, `task` (`task_id`), `acceptance_criteria`, `governing_inputs`,
  `required_capabilities`, `worker_route`, `worker_role`,
  `canonical_implementer_available`. An extra `tasks` key is rejected
  outright; the one task lives under `task`.
- **Dispatch claim:** `status`, `run_id`, `run_ref`, `workorder_ref`,
  `workorder_digest`, `decision_id`, `decision_digest`, `attempt_id`,
  `output_ref`.
- **Attempt:** `attempt_id`, `task_id`, `workorder_id`, `workorder_ref`,
  `workorder_digest`, `decision_id`, `decision_digest`, `status`,
  `output_ref`, `output_digest`.
- **Aggregation report:** `coverage`, `acceptance_criteria`, `result`,
  `attempt_ref`, `attempt_digest`, `attempt_id`, `task_id`, `workorder_ref`,
  `workorder_id`, `workorder_digest`, `decision_id`, `decision_digest`,
  `output_ref`, `output_digest`, `failures`, `conflicts`,
  `missing_references`, `unresolved_issues`.
- **Advisory review status:** an optional coordinator-owned Run field. Omission
  means `{"status":"not_run"}`. A performed review records exactly
  `status=performed`, `workorder_ref`, `workorder_digest`, `attempt_ref`,
  `attempt_id`, and `attempt_digest`, each matching the accepted WorkOrder and
  Attempt. Malformed or rebound metadata fails closed. This records status, not
  approval, reviewer authority, or a prerequisite.
- **Outcome:** the coordinator persists exactly the object returned by
  `validate_acceptance`, including normalized `advisory_review` status, so
  hand-authored or partial Outcomes never match; a worker or aggregator never
  writes one.

## Validation and restart

Every public kernel entry receives an explicit `state_root` and keyword-only `source_root`; one root validator checks both once and fails with `invalid state_root/source_root mapping` unless they are checkout roots in the same repository and `state_root` is primary. The core validates canonical Run IDs, exact bytes/digests, confinement under `state_root`, same-Run references, decision identity uniqueness only within the owning Run's decisions directory, required HumanDecision `run_id`, authorization scope, applicability, one-task shape, Attempt/WorkOrder/Decision bindings, dispatch-claim/Run/WorkOrder/Decision bindings, report/Attempt digest and output-reference/digest bindings, output evidence, and complete coverage. Governing Git inputs must be tracked and match the stored digest in HEAD, the index, and the working tree of `source_root`; any change requires reassessment. Missing, malformed, duplicate, failed, stale, unsupported, or mismatched artifacts fail closed. The uniqueness check assumes complete enumeration of intact local artifact directories; it is not a security boundary against arbitrary local filesystem corruption or a subject able to modify authoritative artifacts. An unreadable directory omitted by a filesystem API can hide a duplicate Decision ID, so uniqueness is guaranteed only over artifacts visible to the validator.

After writing `outcome.json`, record its reference and digest in Run. A fresh process calls `validate_outcome`, which reloads Run, WorkOrder, HumanDecision, Applicability, Attempt, report, and evidence from portable refs, recomputes acceptance, and compares it with the persisted Outcome. Do not recover authority from process memory, conversation history, or a host session, and never recreate missing records silently. Harness-specific session history may help locate work product for human-assisted recovery, but must not be required, parsed by the portable core, or treated as proof that an unrecorded effect did not occur.

## Portable review report

`review_report/1` is evidence from one review: the reviewed target, one verdict per evaluated lens, the findings, the recommendation and the reviewer's provenance. It is never human approval or side-effect authority, needs no Run, plan or Git checkout for a document collection, and does not change any legacy review format. Only the reviewer produces a report, copying the `provenance` values the host adapter states in the invocation; the reviewer contract and review policy own its fields and the eight lenses. `kapisch_core.review_report.validate_review_report` checks the whole value without I/O and refuses missing or unknown fields; `review_report_bytes` returns its canonical bytes. The validator proves the shape and internal consistency, not that the review was thorough, independent or read-only.

A report about Git work binds `head` and `working_tree_digest` from `python -P -m kapisch_core.review_snapshot --repo <root>`, which digests HEAD, the index, the worktree and nonignored untracked files except `.kapisch/`, and writes nothing. The digest is evidence only: validation never recomputes it. The helper fails on submodules, sparse checkout, skip-worktree and intent-to-add entries, untracked symlinks and nested repositories, and needs `/proc/self/fd` (Linux); there no report for Git work can be produced. It honours global and `.git/info/exclude` rules, so an ignored file is not in the digest. An untracked file's executable bit is not in it either.

## Expanded multi-task format

An expanded Run holds a multi-task WorkOrder DAG, up to three attempts (a claim and its result each) per task, an aggregation report, a coordinator gate and a kernel-computed Outcome. `retry_task` publishes later attempts. An attempt can report an uncertain remote effect, which blocks until it is released; performing remote effects, evidence import and production adapters belong to other workstreams. Entry points that read or write a Run live in `kapisch_core.multi_task` and take `state_root` positionally and a required keyword `source_root`; `review_decision_request` is pure and takes neither, and `validate_run` and `validate_outcome` are in `kapisch_core.task_contract`. Exact signatures, record shapes and the order of calls are in the [multi-task reference](multi-task-reference.md).

### Routing

`run.json` is immutable and holds exactly `run_id`, `format` (`multi_task_dag_v1`) and `workorder_ref` (`.kapisch/runs/<run_id>/workorders/1.json`). The Run decides the format before any WorkOrder is read: the marker plus a revisioned `workorder_ref` selects expanded validation; a canonical legacy `workorder.json` stays single-task even when the marker is present; a revisioned reference with a missing or wrong marker fails closed. The format is never inferred from WorkOrder shape and never falls back. `validate_dispatch`, `claim_dispatch` and `validate_acceptance` reject expanded Runs; `validate_run` returns the envelope and the head WorkOrder (`None` before revision 1), and reads the Run history under the Run lock (see Records); `validate_outcome` routes expanded Runs to the Outcome rules below. A Run is continued only through an explicit Run reference; the kernel never scans for or allocates a Run. Expanded Runs belong in isolated deterministic or test roots.

### Records

Every record is immutable and published by one helper under the Run lock (`.kapisch/v3/locks/run-<run_id>.lock`). The closed check runs first: once `outcome.json` exists every publication is refused, including a byte-identical retry. While the Run is open, the same canonical bytes are a no-op and different bytes fail. Scratch files `.<name>.<hex>.tmp` are ignored; any other unexpected entry, any symlink and any malformed record fails closed. Validation runs once, inside the lock.

`multi_task_status` and, for an expanded Run, `validate_run` also take the Run lock, so each reads one consistent generation while a producer publishes; a closed Run is still readable. They write no Run record, but they create the lock directory and files when missing, so the state root must be writable: a lock that cannot be opened raises the operating system error, not a `ContractError`, and says nothing about the Run. Taking the Run lock first takes the lock of the whole state root (`repository.lock`), and neither is reentrant: a caller that holds either one, or the lock of any other Run in the same state root, must not call them, or it blocks forever. `validate_outcome` needs no lock, because nothing publishes once `outcome.json` exists. Validating a single-task Run takes no lock.

| Path under the Run | Producer call | Slot rule |
| --- | --- | --- |
| `run.json` | `create_multi_task_run` | one |
| `decisions/<decision_id>.json` | `publish_multi_task_decision` | keyed by ID |
| `applicability/<n>.json` | `publish_multi_task_applicability` | contiguous from 1 |
| `workorders/<n>.json` | `publish_workorder_revision` | contiguous from 1 |
| `tasks/<task_id>/claims/1.json` | `claim_task` | first attempt |
| `tasks/<task_id>/claims/<n>.json` (n > 1) | `retry_task` | contiguous from 2, at most `MAX_ATTEMPTS` |
| `tasks/<task_id>/results/<n>.json` | `record_attempt_result` | the named attempt's own slot |
| `tasks/<task_id>/observations/<n>/<k>.json` | `record_effect_observation` | attempt `n`, 1-based effect position `k` in its result; sparse |
| `reviews/<n>.json` | `record_review_report` | contiguous from 1; the `review_report/1` itself |
| `aggregations/<n>.json` | `record_aggregation` | contiguous from 1 |
| `gates/<n>.json` | `record_gate` | sparse, increasing; judges `aggregations/<n>.json` |
| `outcome.json` | `publish_multi_task_outcome` | one |

`tasks/<task_id>/outputs/<attempt_id>/` is written by the adapter and is not a record. Empty directories left by a crash are ignored.

### WorkOrder revisions

A revision carries `run_id`, `workorder_id`, `revision_seq` (equal to `n`), the decision and applicability bindings, `subject`, `scope`, `governing_inputs` and non-empty `tasks[]`. Each task has `task_id`, `scope`, `acceptance_criteria`, `required_capabilities`, `depends_on` (declared IDs only, acyclic), `repository_access` (`{mode: read|write}`), `write_targets` (empty for `read`, non-empty for `write`, never under `.kapisch/`; a trailing `/` means a directory), optional reference-only `evidence_inputs`, `scope_result` and `scope_reason`. History is linear and a claimed task is frozen: it either reappears unchanged from the WorkOrder its claim binds or is absent. A new task ID needs no new decision. Removing a task, reintroducing a changed one, changing any field other than `depends_on` or `scope_reason`, or changing `subject` or `scope` needs a new approval decision that no earlier revision binds, with fresh applicability. No task is ever forgotten. Dropping a dependency edge is free unless a task carrying `review` in the previous revision thereby leaves another task's transitive dependencies; that also needs a new approval decision.

A task may carry `review`: exactly `lenses` (non-empty, unique `review_report/1` lens identifiers) and `exceptions` (`none` or `blocking_p2`). Absence means no review requirement and nothing is written for it. A report for Git work needs the snapshot helper, so in a repository it cannot capture (submodules, sparse checkout, skip-worktree or intent-to-add entries, untracked symlinks, nested repositories, or a host without `/proc/self/fd`) a required lens can never be satisfied; run the helper before proposing `review`. The kernel does not check that the reviewed tree is the result, so the coordinator leaves the workspace of a reviewed write task unchanged from `record_attempt_result` until no further review of that result is needed. The review request states `independent_context` and `read_only` as the host adapter observed them; a value it does not state is written as `false` or `unavailable`. `record_review_report` accepts only an `attempt` target that binds a stored result of this Run, with `revision.base` equal to that claim's `base_commit`; resubmitting the report that is still current on every lens it names writes nothing, and any other call is a new report. Before publishing, note the stored reports (`records.reviews`). After a lost response, read them again (`load_review_report`): a matching report published since then is recorded. Otherwise resubmit only if no report published since then covers an overlapping lens of that result; earlier ones do not prevent it. If one does, or the noted inventory is lost, do not resubmit: an old return could become the newest evidence. A single-task WorkOrder refuses `review`.

Reconstruction replays identity, frozen-task and approval rules on every stored transition, with the same checks as publication, so a history that publication would refuse does not load. It does not re-check governing-input freshness.

### Claim and result

`claim_task` checks, from persisted state: no Outcome, the task is in the head with `scope_result` `in_scope`, the head decision is not superseded, no claim exists, every direct dependency is `eligible` with an accepted result usable at the head (see Carry-forward) in the latest gate and has no unreleased uncertain effect, and the latest gate lists no issue affecting the task or its transitive dependencies. It then checks fresh governing inputs, capabilities, a valid `workspace_id` and occupancy (a write claim is exclusive; read claims share), and a clean workspace for every claim, read or write (no tracked, non-ignored untracked or staged change outside `.kapisch/`), so that the commit stands for the Git baseline only: tracked and non-ignored files under the repository `.gitignore` rules. Ignored files, submodule contents, checkout transformations of tracked files and other task-readable inputs are not covered unless bound as governing inputs. Every claim must also carry `local_execution_only` in `capabilities`, declared `supported` with a non-blank reason by the adapter: the kernel adds it to the task's `required_capabilities`; a WorkOrder does not need to name it (it is added independently, and naming it is redundant), and a stored claim without it is invalid on restart. It is an adapter assertion about that attempt's execution restriction; WS-5 does not enforce it. The claim holds `run_id`, `task_id`, `attempt_seq`, `attempt_id`, `output_ref`, `mode`, `workorder_ref`, `workorder_digest`, `gate_ref`, `gate_digest` (a non-null binding must still name a persisted gate that judges its own report), `workspace_id`, `base_commit` and `capabilities`. Publishing it is the single commit point; a claim without a result keeps the workspace occupied.

`retry_task` publishes the next slot of a task whose newest attempt `failed` or was `interrupted`, or nothing. The caller names the result it follows (`expected_result_ref`, `expected_result_digest`) and the head WorkOrder (`expected_workorder_ref`, `expected_workorder_digest`) as exact strings; it supplies no slot, attempt identity, checkpoint, gate binding or local-only flag. Under the Run lock it refuses, in this order: a closed Run; a head other than the expected one; a task not in the head; a task with no claim; an open claim; a result other than the newest attempt's; a result with an unreleased uncertain remote effect (see Uncertain remote effects); a `succeeded` result (unless `review_remediation` is given, see Review gate) or a `cancelled` result; a task that already has `MAX_ATTEMPTS` claims; the readiness checks of `claim_task` except `task already claimed`; a governing path that returns with a different digest than an earlier attempt bound; changed authority without a `compatible` `retry_checkpoint` assessment in the latest gate for exactly that result and the head (the entry may stay ineligible); a checkout whose commit is not exactly the preceding claim's `base_commit` (never an ancestor or descendant); then the fresh governing inputs, capabilities, workspace and cleanliness checks of `claim_task`. The new claim adds exactly `retry_of`, the ref and digest of the preceding result, and, only when that result reports uncertain effects, `effect_releases`, binds the head and the latest gate, and gets a fresh `attempt_id` and its own `output_ref`. Failed partial work is never reset or cleaned. Publication is not idempotent: after a lost response, read the Run for the claim; do not ask again and never relaunch the worker for it.

`record_attempt_result` takes the adapter's `{status, worker_invoked, reason}`, with an optional `uncertain_effects`, and the exact `claim_ref` and `claim_digest` of the attempt it ends, and adds `evidence` (hashed once), `outputs` (write tasks: files and deletions relative to `base_commit`, `.kapisch/` excluded) and `scope_violations`; violations are recorded, never rejected. A persisted result has exactly the report and kernel fields: `evidence` entries are `{ref, sha256}` with a portable `ref` under the claim's own `output_ref`, `scope_violations` entries are `{path, reason}`, write results carry `outputs` entries (`{path, kind: deletion}` or `{path, kind: file}` with optional `sha256`), at most one per path, and record the outside-target violation for every out-of-target output, and read results omit `outputs`. The binding and the claimed `workspace_id` are checked before anything is collected; a binding that names no attempt of the task is refused, and a report is never resolved to the latest attempt. For the latest attempt an identical replay is a no-op and changed evidence conflicts. For an earlier attempt the call only acknowledges: the report fields, including the presence or absence of `uncertain_effects`, must equal the stored result, which is returned unchanged, otherwise the call is refused; evidence and outputs are never recollected. The kernel trusts the adapter to pass the checkout bound to the claimed `workspace_id`.

### Attempt chains

A task has at most three attempts (`MAX_ATTEMPTS`, counting every published claim, never reset by removing and reintroducing the task). `claims/<n>.json` and `results/<n>.json` are contiguous from 1, a result needs its claim and only the last claim may lack a result. `claim_task` publishes slot 1, `retry_task` publishes slots 2 and 3, and `record_attempt_result` ends the named attempt in its own slot.

Every read of the Run history (status, claims, results, revisions, `validate_run`, Outcome) validates every attempt from persisted records alone. Per attempt, in order:

1. **Claim:** the exact field set (slot 1 has no `retry_of`; later slots add exactly `retry_of`, an object with `ref` and `digest`, and `effect_releases` exactly when the preceding result reports uncertain effects); `attempt_seq` an exact integer equal to the slot; `attempt_id` a UUIDv7 that is unique across the whole Run; `output_ref` derived from the task and `attempt_id`; a valid `local_execution_only` declaration; a valid `workspace_id` identifier under the admission rules; every task-required capability supported; `mode` equal to and `scope_result` `in_scope` in the task entry in the WorkOrder the claim binds by ref and digest; a well-formed gate binding (both fields null, or a Run-local gate reference with its digest).
2. **Successor:** the preceding result is `failed` or `interrupted` (never `cancelled` or missing; `succeeded` only when the claim carries `review_remediation`, see Review gate); `retry_of` names that result's ref and the SHA-256 of its stored bytes; `base_commit` is identical; the bound WorkOrder revision slot and gate slot (no gate counts as 0) never decrease. A governing path present in both WorkOrders cannot change digest at the same checkpoint, even with a compatible assessment.
3. **Result:** own task, attempt, sequence and the exact ref and digest of its claim, with the exact mode-specific field set and shapes above, plus an optional valid `uncertain_effects`.

The first claim freezes the task entry. That a bound gate exists and judges its own report needs the persisted gates and reports, so the status snapshot checks it, for every claim and not only the latest; history reads that never open gates (revision publication, `validate_run`) check only the binding's shape and order. Every reader accepts a structurally valid history with several attempts: result recording names its attempt, and the report, gate, status and Outcome readers account every attempt.

### Report, gate and Outcome

A report (`aggregations/<n>.json`) covers every task ID ever published, may lag persisted status but never run ahead of it, and is evidence, not acceptance. A gate judges report `n`, covers its tasks, marks each `eligible`, `ineligible` or `pending`, lists open `issues[]` and may carry `completion`. `eligible` needs a `succeeded` report entry, the persisted result, no scope violations and no unreleased uncertain effect. Admission uses the latest gate; an existing claim keeps the gate it bound. An aggregation `trigger` ref must be spelled inside the Run and resolve inside it, with no symlink out; a persisted trigger binding requires portable reference syntax and a SHA-256 digest. Persisted reports, gates, gate issues and completions are validated with the same static shape rules as publication, including sorted unique decision IDs and valid decision digests in a completion; replay does not re-read mutable trigger files. Historical claims replay the bound gate's issue lineage, dependency eligibility/reuse and changed-authority assessments against the original WorkOrder and bound gate.

A report entry describes one attempt `k` of its task: `not_started` is `k = 0`, otherwise `k` is one more than the length of its optional `earlier_attempts`, and never exceeds the persisted attempt count. Attempt `k` follows the lag rules above against persisted attempt `k`. `earlier_attempts` is absent for `k <= 1`, otherwise a non-empty list of `{claim_ref, claim_digest, result_ref, result_digest, status, evidence_refs}`, one per attempt `1..k-1`, each exact against the persisted attempt and citing only its own result evidence. A report is current only when `k` is the newest attempt and it lists every earlier attempt; a persisted report whose earlier items no longer match the persisted attempts, or cite evidence of another result, is `invalid aggregation report record`. A reference or digest key the reported status does not imply is absent, never null. Reports and gates are validated and published as plain-JSON copies. Without a review remediation a task has at most one `succeeded` attempt and it is the newest; after one, the newest success replaces the rejected one, so a gate accepts the newest result and the Outcome binds it; earlier attempts are accounted by the bound report.

`publish_multi_task_outcome` takes no coordinator content. It requires: (1) the latest gate is complete, (2) it judges the latest report, (3) that report is current, (4) every claim has a result and no task's newest attempt, removed tasks included, has an unreleased uncertain effect, (5) every head task is eligible with an accepted result usable at the head and no review blocker (see Review gate), (6) no issues, (7) the gate's `decision_set` equals current decisions and the head decision is not superseded, (8) no applicability record newer than the head's. `validate_outcome` recomputes the Outcome from its bound records, re-evaluates conditions 1-8 against current state, rejects later records and does not re-check governing-input freshness.

`multi_task_status` is read-only and never authority. It uses the claim readiness checks and returns per-task state, eligibility, blocking reasons and `unresolved_effects`, plus `ready`, `awaiting_aggregation`, `awaiting_gate`, `completion_possible` and `closed`. It also returns the `{ref, digest}` of every stored record a later call can name, so a restarted coordinator computes no record digest itself. `records` holds `run` (the Run envelope) and the lists `decisions` (ordered by `decision_id`, which each entry also carries), `applicability`, `workorders`, `aggregations`, `gates` and `reviews` (oldest first, so the last WorkOrder is the head). Each claimed task adds `attempts`, in order, each `{claim, result, observations}` with `result` absent while the claim is open and `observations` absent until one exists. It reads under the Run lock (see Records); the lock files are synchronization, not authority, and Run creation already establishes them. Cold restart needs no action.

### Recovery view

Each task in `multi_task_status` also carries `retry_eligible`, `retry_blocker` and `next_action`, derived from persisted records only; the first matching row wins. `retry_eligible` means "eligible, subject to preflight": live Git, adapter capability, workspace occupancy and checkout cleanliness are checked only at admission. A task without a claim is not a retry (`false`, `null`, `null`). `next_action` is `null` when retry recovery adds nothing beyond the existing readiness fields.

| Row | Persisted state | `retry_blocker` | `next_action` |
| --- | --- | --- | --- |
| 1 | Outcome published | `closed` | `null` |
| 2 | no claim | `null` | `null` |
| 3 | latest claim has no result, also when removed | `open_claim` | `adapter_result` |
| 4 | latest result has an unreleased uncertain effect, also when removed, succeeded, cancelled or exhausted | `uncertain_effect` | `resolve_effect` |
| 5 | task not in the head WorkOrder | `removed` | `null` |
| 6 | latest result `succeeded`; a required review can decide first (see Review gate) | `not_retryable` | `null` |
| 7 | latest result `cancelled` | `cancelled` | `replace_task` |
| 8 | three claims published | `exhausted` | `remove_task` |
| 9 | decision superseded (a claimed task's scope is frozen, so out of scope is defensive only) | `authority` | `reassess_or_decide` |
| 10 | head binds a different digest for a governing path an attempt bound | `inputs_changed` | `replace_task` |
| 11 | open gate issue, or a dependency not eligible, not reusable at the head or with an unreleased uncertain effect | the existing readiness diagnostic | `null`; `replace_task` for a current incompatible dependency `reuse_result` assessment of the exact edge; for a missing dependency reuse assessment, as in row 12 |
| 12 | authority changed and no current compatible `retry_checkpoint` assessment in the latest gate | `assessment` | `replace_task` for a current incompatible assessment of the exact edge; `publish_gate` when the latest report is current and not yet gated; otherwise `publish_report_and_gate` |
| 13 | none of the above | `null` | `retry_task` |

`replace_task` means: remove the task and add a new task ID under a new approval. `remove_task` means: remove it with a revision under a new unused approval; that does not replenish the budget. Published gates are immutable, so an existing gate without the assessment is never amended.

### Carry-forward

When the source claim's WorkOrder and a target WorkOrder differ in decision binding, applicability binding or the set of governing path/digest pairs, reuse of the result requires a compatible assessment. A task-only revision does not change those bindings.

The coordinator may add `carry_forward` to a gate task entry. It has exactly `purpose` (`reuse_result` or `retry_checkpoint`), `verdict` (`compatible` or `incompatible`), a non-blank `reason`, `source_result_ref`, `source_result_digest`, `target_workorder_ref` and `target_workorder_digest`. The source is a persisted result of that task named by the judged report, in the main entry or `earlier_attempts`; the target is the report's WorkOrder and must contain the task. Reuse cites a success; checkpoint compatibility cites a failure or interruption, or a success that a required review rejects, and does not accept that result. An eligible entry can carry only a compatible reuse assessment for its accepted result. A gate judges eligibility against its report's WorkOrder, not the current head.

A dependent claim or an Outcome consuming a success across changed bindings needs a compatible reuse assessment in the latest gate, naming the exact accepted result and current head. Missing, negative, wrong-purpose or stale assessments do not authorize reuse. Snapshot loads replay a claim's changed-binding retry and dependency edges against its bound gate, judged report, source result and own WorkOrder, not a later revision or gate. Replay uses no live Git checks.

### Uncertain remote effects

An attempt can report that a remote operation (push, merge, deployment, non-idempotent API write) may have happened. Retry, acceptance, dependents and closure then wait until each effect is released. This is incident handling, not permission: every claim stays `local_execution_only`, and no release lets any attempt perform or repeat a remote operation.

**Report.** A result of any status may carry `uncertain_effects`: a non-empty list of distinct `{operation, target}` objects with non-blank strings. Absence means "none reported", never "none occurred". The adapter must report every remote operation whose result it does not know, and `operation` must identify the exact request (commit, request ID, deployment ID), because the current state of a target does not show which request produced it. A retry that reports the same effect again creates a new effect that needs its own release.

**Observation** (`tasks/<task_id>/observations/<n>/<k>.json`). Exactly `run_id`, `result_ref`, `result_digest`, `operation`, `target`, `outcome` (`occurred` or `not_occurred`), a non-blank `source` (the authority queried and what identifies the operation there) and `capabilities` with only `authoritative_effect_query`, declared `supported` with a non-blank reason. The content comes from the adapter; the coordinator transports it and never authors it. Without the capability, the effect waits for a human. "Still unknown" cannot be recorded. The kernel derives the slot, so an effect has at most one observation: an identical one writes nothing and a different one is refused. So is a first observation of an attempt that was already retried. Refusals come in this order: a closed Run; invalid fields or types; a result or effect that was not reported; a missing capability; an attempt already retried; different bytes.

**Authorization.** A decision of type `external_effect_authorization` releases one effect of one result only when its `answer` is exactly `authorize`, its `subject` is `uncertain effect in <result_ref> sha256:<result_digest>`, its `scope` is the `{"operation": ..., "target": ...}` object with sorted keys as Python's `json.dumps` prints it by default, and no decision supersedes it. It needs no applicability record. The coordinator:

- copies `subject` and `scope` from `unresolved_effects` in `multi_task_status`, which lists `{operation, target, subject, scope}` for the newest attempt;
- states the operation, the target and the uncertainty in the question, and that only the reply `authorize` releases it. Any other reply releases nothing, even when it is a valid decision; asking again needs a new `question_id`;
- never adds a task that repeats an unsettled operation. The kernel does not detect one.

**Binding.** Both outcomes and an authorization release equally. The kernel binds the observation if there is one, otherwise the usable authorization with the lowest `decision_id`. `effect_releases` in the retry claim, and in the Outcome entry of a task whose final result reports effects, holds one `{ref, digest}` per effect in the result's order. Superseding an authorization withdraws it only while unused: a published retry stays valid, but a dependent claim and the Outcome need a current release of the accepted result. An authorization is a decision, so a completion gate lists it in `decision_set`.

**Replay.** Every history read validates observations and the stored release bindings; it never compares a binding with the release the kernel would choose now. Reads that open gates also refuse a claim whose approval or bound authorization was superseded by a decision that precedes it in that relation, or whose dependency has an effect with no other usable release left. A history whose bindings place a gate, claim or aggregation before itself is refused. A stored `eligible` entry needs a release for every effect; under a completion only the decisions in its `decision_set` count, and that set contains every authorization bound by a claim its report accounts for. Records carry no publication order of their own. Replay derives it only from slot order and the immutable bindings between records, applied transitively: what a gate, claim, aggregation, decision or applicability record names; an aggregation trigger naming a stored record by ref and digest; review watermarks; the head revision a claim or aggregation required; the revision introducing a task a gate issue names; the newest result a gate accepted; the decisions a completion omits; dependencies frozen under a remediation; and the decisions a gate or claim needed current. Another task's claim, another gate or a completion counts only where such a chain places it before the record being judged. Unrelated claims at one revision prove nothing. A later gate or completion never proves that a decision it names existed earlier, but a later completion can prove that a decision it omits did not. Publication enforces the rest under the Run lock. Replay does not check that the releases of several effects needed at once are mutually compatible. This is an accepted limitation, not a checked invariant: replay can accept an edited history that holds such releases, which no producer can publish.

**Limits.** An adapter that stays silent about an effect is not detected. The same operation under a new task ID is not detected. An observation is as trustworthy as the adapter that supplies it. The behavior is shown with deterministic adapters only; no production adapter declares `authoritative_effect_query` today, so a real effect waits for a human.

### Review gate

A task with `review` releases its dependants and completion only when the latest gate accepts its current result on every required lens. A stored `succeeded` result stays `succeeded`; review never rewrites a result or a report. A task's own requirement does not block its first execution.

**Watermark.** `review_seq` is the number of review files published when a gate or claim is published under the Run lock, and only the kernel writes it. It is omitted while there are none (historical value zero); once one exists, every new gate and claim carries `review_seq` >= 1. Replay judges each record through its own prefix and refuses an out-of-range, missing or backward watermark. It proves order between Run records only, not real-world time.

**Gate citations.** `record_gate` takes on each `eligible` entry of a reviewed task `reviews`: one `{lens, report: {ref, digest}}` per required lens, in the requirement's order, optionally with `exception`, `override` (a `{ref, digest}` each) or `disputes` (a non-empty list, ordered by ref). Other entries carry no `reviews`. The cited report is the highest numbered one within `review_seq` that targets exactly the accepted result and evaluates the lens; it must be independent.

**Dispositions.** A pass with no earlier failure needs none. A pass after a `fail` of the same result and lens needs `review_override`, in every gate that selects it. An `inconclusive` or missing review cannot be excepted, disputed or overridden. A `fail` needs `review_dispute` for reviewer errors and, for the blockers left, one `review_exception` covering exactly them: each P2, `restriction: none`, and the task declaring `exceptions: blocking_p2`. P0 and restricted findings can be neither excepted nor disputed, and P1 only disputed.

**Decisions.** The four types (`review_remediation`, `review_exception`, `review_override`, `review_dispute`) are human decisions published with `publish_multi_task_decision`. Build `subject`, `scope` and `answer` with `kapisch_core.multi_task.review_decision_request`; publication compares the exact text and the stored reports. `answer` is `authorize`. For an override, `subject` is the later pass and `failed_report` the latest earlier `fail`. A refusal authorizes nothing: record it as an ordinary `answer` decision.

`subject` is `review report <ref> sha256:<digest>`. `scope` holds exactly `task_id`, `result` (`ref`, `digest`), `lens`, plus `finding_ids` (sorted; exception and dispute), `failed_report` (`ref`, `digest`; override) and `reason` (override and dispute). It is written as `json.dumps(scope, sort_keys=True, separators=(",", ":"))`, with no spaces and no trailing newline:

<!-- review-scope-example -->
```json
{"lens":"testing_verification","result":{"digest":"0000000000000000000000000000000000000000000000000000000000000000","ref":".kapisch/runs/6f1c2b9e-8a43-4d0e-9c51-2f7b6a1d4e08/tasks/A/results/1.json"},"task_id":"A"}
```

Unlike other decision types, these four refuse unknown keys. Beyond the listed `scope` fields, a decision holds `decision_id`, `run_id`, `question_id`, `question`, `answer`, `subject`, `scope`, `decision_type`, `source_kind` and `governing_inputs`, and may hold `source_ref`, `approving_party` and `supersedes`.

**Later reports.** A newer `fail` or `inconclusive` on a required lens of an accepted result blocks new claims of every descendant and completion until a new gate judges it; an intervening pass does not clear it. A superseded consumed decision does the same. Claims already published stay valid and can record results.

**Recording reports.** Record every report a reviewer returns, `fail` and `inconclusive` included, before asking for another review of the same result. The override rule, the later-report block and remediation see only recorded reports. After a `fail`, only a human may ask for another review of that result and lens, even after a later `inconclusive`.

**Remediation.** `retry_task` takes `review_remediation`: exactly `lens`, `report` and `decision` (bindings). A `succeeded` result is retried only with it: a required lens, a non-pass report of that result (not necessarily the latest), the current exact `review_remediation` decision, no claim of a task depending on this one (removed tasks count; a claimed transitive dependant implies a claimed direct one), and the three-attempt cap. The other retry checks apply unchanged, including the original `base_commit` as the checkout HEAD; no work is reset. The claim stores the binding. A failed or interrupted fix is retried the ordinary way, without it.

**Status and recovery.** A reviewed succeeded task adds `review_blockers` (diagnostics in lens order; empty means accepted); descendants list them in `blocking_reasons`. It also adds `review_evidence`, one entry per required lens in order: `lens`; `report`, the `{ref, digest}` of the latest report, and `failed_report`, the newest failure before it, each present only when it exists; and `decisions`, every current review decision on that result and lens as `{decision_type, ref, digest, report, scope}`, where `report` is the binding it was made on and `scope` its parsed scope. A coordinator builds gate citations and `retry_task` requests from these and the record bindings above after a restart, and passes a binding to `kapisch_core.multi_task.load_review_report` to get the report `review_decision_request` takes. Recovery rows for such a tip, after rows 1 to 5:

A rejected lens is one whose latest report is an independent `fail` that no current exception or dispute settles. An independent `inconclusive` counts too when an earlier report on the same result and lens failed, or when the result has scope violations, because no gate accepts that result.

| Condition | `retry_blocker` | `next_action` |
| --- | --- | --- |
| Rejected lens, dependant already claimed | `review_dependent_claimed` | `reassess_or_decide` |
| Rejected lens, attempt cap reached | `exhausted` | `remove_task` |
| Rejected lens, no current remediation direction | `review_remediation_required` | `reassess_or_decide` |
| Direction and the other retry rows pass | `null` (eligible) | `retry_task` |
| Missing, non-independent or inconclusive review | `review_missing` | `record_review_report` |
| Latest pass has an unconfirmed earlier failure | `review_override_required` | `reassess_or_decide` |
| Evidence needs an accepting or replacing gate | `review_gate_required` | `publish_gate` or `publish_report_and_gate` |

`review_dependent_claimed` leaves three ways forward. While the latest report on the lens is a `fail`, a finding that may be excepted or disputed is released through that decision and a new gate. A human may ask for another review: a pass is released through `review_override` and a new gate. Otherwise the way out is a revision under a new approval that removes the rejected task and its claimed dependants, adding the work again under new task IDs if it is still wanted.

**Producers.**

| Durable fact | Sole producer |
| --- | --- |
| Task `review` | the approved WorkOrder revision; frozen by the first claim |
| Report judgment | reviewer |
| Report `provenance` | host adapter; the reviewer copies it from the invocation |
| Review slot, bytes and digest | `record_review_report` |
| Direction, exception, override, dispute | a human, through `publish_multi_task_decision` |
| Gate `reviews` | coordinator, through `record_gate` |
| Gate and claim `review_seq`, claim `review_remediation` and `retry_of` | kernel |
| `review_blockers` and recovery fields | status derivation, never authority |

A Run with no review requirement and no reports writes none of these fields and keeps its earlier record bytes.

**Limits.** The kernel cannot detect a report that was never recorded, a false `provenance` value, a reviewed tree that differs from the result, or a separate task that does the same work without depending on the reviewed one.

### Machine-checkable multi-task contract

<!-- ws4-multi-task-contract -->
```json
{
  "envelope": {
    "fields": [
      "format",
      "run_id",
      "workorder_ref"
    ],
    "format": "multi_task_dag_v1"
  },
  "records": {
    "run.json": "create_multi_task_run",
    "decisions/<decision_id>.json": "publish_multi_task_decision",
    "applicability/<n>.json": "publish_multi_task_applicability",
    "workorders/<n>.json": "publish_workorder_revision",
    "tasks/<task_id>/claims/1.json": "claim_task",
    "tasks/<task_id>/claims/<n>.json (n > 1)": "retry_task",
    "tasks/<task_id>/results/<n>.json": "record_attempt_result",
    "tasks/<task_id>/observations/<n>/<k>.json": "record_effect_observation",
    "aggregations/<n>.json": "record_aggregation",
    "gates/<n>.json": "record_gate",
    "reviews/<n>.json": "record_review_report",
    "outcome.json": "publish_multi_task_outcome"
  },
  "enums": {
    "result_status": [
      "cancelled",
      "failed",
      "interrupted",
      "succeeded"
    ],
    "report_status": [
      "cancelled",
      "failed",
      "interrupted",
      "missing",
      "not_started",
      "succeeded"
    ],
    "gate_eligibility": [
      "eligible",
      "ineligible",
      "pending"
    ],
    "scope_result": [
      "ambiguous",
      "in_scope",
      "out_of_scope"
    ],
    "repository_mode": [
      "read",
      "write"
    ]
  },
  "diagnostics": {
    "review_slots": {
      "review_result_mismatch": "review does not bind a stored attempt result",
      "review_revision_mismatch": "review revision does not match the claimed baseline",
      "invalid_review_sequence": "invalid review sequence"
    },
    "review_report": {
      "invalid_review_report": "invalid review report",
      "unsupported_review_version": "unsupported review report version",
      "invalid_review_target": "invalid review target",
      "invalid_review_lens": "invalid review lens",
      "invalid_review_finding": "invalid review finding",
      "inconsistent_review_verdict": "inconsistent review verdict",
      "invalid_review_provenance": "invalid review provenance"
    },
    "review_gate": {
      "invalid_review_decision": "invalid review decision",
      "invalid_review_bindings": "invalid gate review bindings",
      "review_not_independent": "review is not independent",
      "review_failed": "required review failed",
      "review_inconclusive": "required review is inconclusive",
      "review_override_required": "review override is required",
      "review_decision_stale": "review decision is not current",
      "review_exception_prohibited": "review exception is prohibited",
      "review_dispute_prohibited": "review dispute is prohibited",
      "review_missing": "required review is missing",
      "review_stale": "review is not current"
    },
    "review_flow": {
      "review_decision_stale": "review decision is not current",
      "review_failed": "required review failed",
      "review_inconclusive": "required review is inconclusive",
      "review_missing": "required review is missing",
      "review_not_independent": "review is not independent",
      "review_override_required": "review override is required",
      "review_gate_required": "a new review gate is required",
      "review_remediation_required": "review remediation direction is required",
      "review_dependent_claimed": "a dependent of the rejected result is already claimed"
    },
    "review_decisions": {
      "invalid_review_decision": "invalid review decision"
    },
    "authority": {
      "single_task_review": "review requirements require an expanded Run"
    },
    "attempts": {
      "invalid_claim": "invalid claim record",
      "invalid_result": "invalid result record",
      "unknown_claim_workorder": "claim binds an unknown WorkOrder",
      "attempt_limit": "attempt limit exceeded",
      "not_retryable": "attempt is not retryable",
      "broken_retry_link": "retry does not link the preceding result",
      "baseline_changed": "retry changes the base commit",
      "inputs_changed": "retry changes a governing input",
      "binding_moved_back": "retry binds an earlier WorkOrder or gate",
      "duplicate_attempt": "attempt identity is not unique in the Run",
      "workspace_occupied": "workspace is occupied by an open claim"
    },
    "carry_forward": {
      "invalid_carry_forward": "invalid carry-forward assessment",
      "carry_forward_unbound": "carry-forward assessment does not bind the report",
      "carry_forward_purpose": "carry-forward purpose does not match the result status",
      "eligible_assessment": "carry-forward assessment cannot support gate eligibility",
      "reuse_unassessed": "result needs a current reuse assessment",
      "checkpoint_unassessed": "retry needs a current checkpoint assessment"
    },
    "effects": {
      "invalid_observation": "invalid effect observation record",
      "unknown_effect": "observation does not name a reported uncertain effect",
      "query_unsupported": "adapter does not declare authoritative_effect_query",
      "already_retried": "observation names an attempt that was already retried",
      "unresolved_effect": "attempt has an unresolved remote effect",
      "invalid_release": "retry does not bind the releases of its predecessor's effects"
    },
    "execution": {
      "workspace_occupied": "workspace is occupied by an open claim",
      "dirty_workspace": "workspace has uncommitted changes",
      "no_claim": "task has no claim",
      "expected_workorder": "expected WorkOrder does not match the head",
      "expected_result": "expected result does not match the latest attempt",
      "workspace_mismatch": "workspace_id does not match the claim",
      "admission_changed": "workspace changed during admission",
      "invalid_attempt_report": "invalid attempt report",
      "unknown_attempt": "claim binding does not name an attempt of the task",
      "result_conflict": "report conflicts with the recorded result",
      "review_dependent_claimed": "a dependent of the rejected result is already claimed",
      "invalid_review_decision": "invalid review decision"
    },
    "outputs": {
      "ancestor_failed": "base_commit is not an ancestor of the workspace HEAD",
      "git_ancestor_failed": "Git failed while checking the base commit",
      "git_diff_failed": "Git failed while reading tracked changes",
      "git_untracked_failed": "Git failed while listing untracked files",
      "invalid_output_path": "workspace path is not valid UTF-8",
      "unreadable_file": "cannot read a regular file for hashing",
      "output_symlink": "output is a symlink",
      "output_special": "output is a special file",
      "evidence_symlink": "evidence is a symlink",
      "evidence_special": "evidence is a special file",
      "evidence_ref": "evidence ref is not portable"
    },
    "records": {
      "duplicate_task": "duplicate task identity",
      "invalid_run_identity": "invalid Run identity",
      "run_ref_mismatch": "Run identity and portable reference mismatch",
      "invalid_format": "invalid expanded Run format",
      "invalid_envelope": "invalid expanded Run envelope",
      "invalid_initial_workorder": "invalid initial WorkOrder reference",
      "expanded_rejected": "expanded Runs require the multi-task API",
      "workorder_identity_changed": "WorkOrder identity changed between revisions",
      "decision_reference_mismatch": "decision reference mismatch",
      "applicability_missing": "decision applicability is missing, stale, or not applicable",
      "claimed_task_frozen": "claimed task is frozen",
      "new_approval_required": "revision requires a new approval decision",
      "decision_already_bound": "decision is already bound by an earlier revision"
    },
    "schema": {
      "invalid_workorder_fields": "invalid WorkOrder fields",
      "workorder_run_mismatch": "WorkOrder run mismatch",
      "workorder_slot_mismatch": "WorkOrder revision does not match its slot",
      "invalid_tasks": "invalid WorkOrder tasks",
      "invalid_task_fields": "invalid task fields",
      "duplicate_task": "duplicate task identity",
      "duplicate_dependency": "duplicate task dependency",
      "self_dependency": "task depends on itself",
      "undeclared_dependency": "undeclared task dependency",
      "dependency_cycle": "task dependency cycle",
      "invalid_access": "invalid task repository access",
      "invalid_targets": "invalid task write targets",
      "read_with_targets": "read task cannot have write targets",
      "write_without_targets": "write task requires write targets",
      "unsafe_target": "invalid task write target",
      "kapisch_target": "write target is under .kapisch",
      "invalid_evidence_input": "invalid task evidence input",
      "invalid_scope_result": "invalid task scope result",
      "outside_targets": "output is outside the write targets",
      "invalid_review_requirement": "invalid task review requirement"
    },
    "snapshot": {
      "invalid_claim": "invalid claim record",
      "invalid_gate": "invalid gate record",
      "invalid_report": "invalid aggregation report record"
    },
    "status": {
      "closed": "Run is closed by an Outcome",
      "not_in_head": "task is not in the head WorkOrder",
      "not_in_scope": "task is not in scope",
      "already_claimed": "task already claimed",
      "predecessor_not_eligible": "predecessor is not eligible",
      "predecessor_unresolved": "predecessor has an unresolved remote effect",
      "reuse_not_assessed": "predecessor result needs a current reuse assessment",
      "run_wide_issue": "latest gate lists a run-wide issue",
      "issue_affects": "latest gate lists an issue affecting",
      "no_completion": "latest gate does not declare completion",
      "gate_not_latest_report": "latest gate does not judge the latest report",
      "report_not_current": "latest report is not current",
      "claim_without_result": "claim has no result",
      "claim_for_unpublished_task": "claim belongs to a task that was never published",
      "head_task_not_eligible": "head task is not eligible",
      "gate_has_issues": "latest gate lists open issues",
      "decision_set_stale": "gate decision set differs from the current decisions",
      "newer_applicability": "an applicability record is newer than the head WorkOrder's"
    },
    "store": {
      "closed": "Run is closed by an Outcome",
      "different_bytes": "record already exists with different bytes",
      "missing_run": "Run directory is missing",
      "unexpected_entry": "unexpected entry in Run directory",
      "slot_gap": "record slots are not contiguous from 1",
      "gate_without_report": "gate has no matching aggregation report",
      "unreadable_target": "record target is unreadable or not a regular file",
      "persist_failed": "could not persist record",
      "serialize_failed": "could not serialize record",
      "not_an_object": "record must be a JSON object",
      "result_without_claim": "result exists without a claim"
    }
  }
}
```
<!-- /ws4-multi-task-contract -->
