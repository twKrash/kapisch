# Portable ReviewReport and optional review gate — implementation specification

**Date:** 2026-12-23\
**Workstreams:** WS-3.1 remainder and WS-3\
**Status:** Implementation specification for the owner-approved design\
**Delivery:** PR 1 — portable report and reviewer contract; PR 2 — expanded-Run review gate\
**Source baseline:** `origin/main`, `fed6178`

## 1. Authority and scope

Implement [the approved design](2026-12-23-review-report-and-gate-design.md), [product specification §§5.4 and 5.14, AC5 and AC11](2026-10-25-kapisch-product-realignment-design.md), and [execution-order amendment, Phase 2](../plans/2026-11-05-kapisch-execution-order-amendment.md).

The design selects approach A: the coordinator's existing gate is the only producer of task eligibility. Review reports supply immutable evidence. HumanDecisions supply narrowly scoped human authority. Neither a report nor a HumanDecision independently changes eligibility.

This specification pins the wire formats, validation boundaries, transition rules and tests left to the builder. Source references describe the baseline, not the proposed implementation. Unless otherwise qualified, Python file references below are relative to `core/kapisch_core/`.

### 1.1 Constraints

- Portable Python 3.14 or later; standard library only (`core/pyproject.toml:5–10`).
- No new storage mechanism, Run format, scheduler, lens engine, approval subsystem, automatic review/fix loop or host invocation.
- No host, conversation, agent-instance or session identifiers in portable records.
- No change to Stage 6.5 records or their interpretation. `review.py:217–315` defines the existing `ReviewInvocation`, `ReviewerReturn`, `HostProvenanceAttestation` and `ReviewResult` family. The new contract is separate.
- A portable report can be produced and validated without creating or opening a Run.
- `workflow=advisory` and standalone `workflow=review` remain graph-free and findings-only. Neither requires implementation authority, an execution DAG, a review gate or a persisted report.
- Review gates exist only on expanded Runs, and only for tasks declaring a requirement.
- A human remains the only source of review exception, override, dispute and remediation authority. A coordinator can record a decision, not invent one.
- Preserve the existing clean-checkout, governing-input, capability, workspace, attempt-limit, external-effect, carry-forward and supersession safeguards.
- Reconstruct every durable decision from validated persisted records after restart. Never use live Git state to reinterpret a historical review.
- Keep one producer per generated field and one implementation of each validation rule. Do not repair malformed authority while reading it.

## 2. Baseline integration findings

| Concern | Existing behavior and consequence |
|---|---|
| Encoding | `_task_artifacts.py:79–88,107–135` serializes sorted compact JSON with a final LF, rejects duplicate keys when reading and hashes raw bytes. `_multi_task_store.py:103–129,202–223` owns caller input and publishes immutable records. Reuse these semantics, not bundle serialization. |
| HumanDecision | `_task_decisions.py:88–111,137–161` closes the **decision-type enumeration**, checks common fields and treats `subject` and `scope` as text. It does **not** close the top-level key set. `core/contracts/task-first.md:111–126` likewise permits unspecified extra keys except where noted. Extend the enumeration and close the four new variants explicitly; do not tighten old variants. |
| Decision publication | `_multi_task_authority.py:47–74` owns the input, validates the record and staged supersession graph, then publishes `decisions/<id>.json`. `_multi_task_records.py:133–141` validates all decision records on reload. `_task_supersession.py:16–52,107–116` owns exact supersession edges. Use that producer and graph. |
| Existing exact authorization | `_multi_task_effects.py:62–88` matches an exact textual subject, serialized scope, type and answer. Review decisions use the same style of exact matching, not prose search or a generic risk acceptance. |
| WorkOrder | `_multi_task_schema.py:53–66,116–136` closes task fields with `evidence_inputs` as the existing optional field. `_task_authority.py:155–173` checks the single-task shape without closing every key; it needs an explicit review-field rejection. |
| Freezing | `_multi_task_records.py:62–63,219–233,263–289,292–320` compares entire claimed task entries canonically and excludes only `depends_on` and `scope_reason` from the ordinary approval-relevant comparison. Adding `review` to the schema is sufficient to include it in both comparisons. Do not add a separate freeze mechanism. `depends_on` is a free edit, so §4 adds the one approval rule the schema does not give. |
| Git identity | `_multi_task_execution.py:134–182,196–223,249–265` records the claim's starting commit. `_multi_task_attempts.py:50–86,218–249,263–295` does not require the result's final HEAD or a complete tree digest; file SHA-256 is optional and deletion entries have no content digest. `_multi_task_outputs.py:146–164` calculates output entries, not a complete reviewed revision. A result digest is **not** a sufficient Git-content identity. |
| Claims and retries | `_multi_task_attempts.py:31–36,50–67,150–168,367–385` closes claim fields and permits only failed/interrupted predecessors. `_multi_task_execution.py:101–131,185–224,283–310` admits and produces retries. Both admission and replay need the new, narrow succeeded-result case. |
| Gate | `_multi_task_gate.py:45–85,107–155` validates accepted results and publishes one gate per judged aggregation slot. `_multi_task_snapshot.py:46–50,248–335` separately validates persisted gate structure and eligibility. Both paths must consume the same review rules. |
| Historical replay | `_multi_task_snapshot.py:80–132,337–400` checks claim bindings, completion history and historical gates. `_multi_task_carry_forward.py:157–209,253–308` currently resolves eligible dependencies through the current task tip. This is safe only while success cannot be retried. Historical gate validation needs an aggregation-relative result lookup before remediation is enabled. |
| Supersession | `_multi_task_supersession.py:57–147` reconstructs known decision lineage at a claim and uses a completion's decision set at a gate. A non-completion gate does not currently have a full decision-set snapshot. Add explicit review bindings to historical knowledge; do not treat every subsequently published decision as prior to every gate. |
| Inventory | `_multi_task_store.py:39–43,287–300,331–340,361–392` admits a closed set of Run directories, supports contiguous numbered record loading, and inventories task records. Add `reviews` to the Run directories, not task subdirectories. |
| Validation boundaries | `_multi_task_records.py:144–180` loads history and validates expanded Runs; `_multi_task_snapshot.py:371–400` adds aggregation/gate/claim replay. `_multi_task_view.py:47–59` and `_multi_task_outcome.py:63–95` use the snapshot. Ensure the expanded validation boundary also rejects malformed review authority, not merely malformed task history. |
| Readiness and Outcome | `_multi_task_status.py:86–162,205–306` checks direct dependencies and eight completion conditions. `_multi_task_schema.py:232–242` already computes transitive lineage. `_multi_task_outcome.py:40–58` binds the gate and decision set. Extend readiness and condition 5; do not add an Outcome field. |
| Recovery | `_multi_task_recovery.py:53–130` derives retry eligibility, blocker and next action from persisted state; live checkout checks are admission-only. `_multi_task_view.py:62–93` exposes the result. Preserve this distinction. |

## 3. PR 1 — `review_report/1`

### 3.1 Public surface and ownership

Create `core/kapisch_core/review_report.py` beside `review.py`.

Public surface:

```python
REVIEW_REPORT_VERSION: str = "review_report/1"
REVIEW_LENSES: frozenset[str]

def validate_review_report(report: dict[str, Any]) -> None: ...
def review_report_bytes(report: dict[str, Any]) -> bytes: ...
```

`validate_review_report` validates the complete plain-JSON value without I/O, Run context or Git access. `review_report_bytes` validates and returns the canonical task-first bytes of an owned value. Both raise `ContractError`, never an accidental `KeyError`, `TypeError`, encoding exception or JSON exception.

The caller supplies the report as a JSON object; validation does not insert defaults, strip text, reorder arrays, normalize identifiers or mutate the caller's object. The stored immutable bytes are the durable report, not a mutable object returned to the caller. A standalone caller need not persist them.

Use the existing task-first serializer and duplicate-key rejection. Factor the plain-JSON ownership operation into a shared lower-level helper if necessary to avoid making the portable validator depend on expanded-Run orchestration. Do not create a second canonical serializer.

### 3.2 Common notation

All object shapes in this specification are **closed**. Listed fields are mandatory unless explicitly marked optional. JSON `null` is legal only where stated. No unknown fields, aliases or alternate spellings.

- `text`: a built-in JSON string, valid UTF-8, containing at least one non-whitespace character. Check without modifying the value.
- `id`: `text` matching `[A-Za-z0-9][A-Za-z0-9_-]*` in full, matching `_task_artifacts.py:221–225`.
- `digest`: exactly 64 lowercase hexadecimal characters, SHA-256, with no `sha256:` prefix.
- `commit`: exactly 40 or 64 lowercase hexadecimal characters, matching `_multi_task_attempts.py:97–99`.
- `bool`: a JSON Boolean, not `0` or `1`.
- `integer`: a built-in JSON integer, not a Boolean or floating-point value.
- `texts`: an array of `text`, possibly empty.
- `nonempty texts`: an array of at least one `text`.
- `binding`: exactly `{"ref": <text>, "digest": <digest>}`. A Run-local binding must resolve to the specified validated record in the same Run, with exactly those raw bytes. A ref alone is never sufficient.
- A list of identifiers described as unique is checked for exact duplicates. Sets are not accepted as wire values.

Reject duplicate JSON object keys, non-finite numbers, invalid UTF-8 text and non-JSON values. Do not use Python's equality between `True` and `1` as protocol validation.

### 3.3 Report root

The root has exactly these fields:

| Field | Type |
|---|---|
| `version` | literal `"review_report/1"` |
| `target` | one target from §3.4 |
| `lenses` | nonempty array of lens evaluations |
| `findings` | array of findings, possibly empty |
| `unresolved_issues` | `texts` |
| `recommendation` | `text` |
| `escalation` | `texts` |
| `verification_done` | `texts` |
| `verification_omitted` | `texts` |
| `limitations` | `texts` |
| `provenance` | provenance object from §3.7 |

No overall `approved`, `ready`, effective verdict, decision, report sequence, Run identifier, timestamp, reviewer session or mutable disposition field.

### 3.4 Targets

Discriminate on `target.kind`.

**Attempt**

```json
{
  "kind": "attempt",
  "task_id": "implement",
  "result_ref": ".kapisch/runs/<run_id>/tasks/implement/results/1.json",
  "result_digest": "<digest>",
  "revision": {
    "base": "<commit>",
    "head": "<commit>",
    "working_tree_digest": "<digest>"
  }
}
```

Exact fields: `kind`, `task_id: id`, `result_ref: text`, `result_digest: digest`, `revision: revision identity | null`.

The result ref must have the canonical expanded-Run result path, with a canonical lowercase UUIDv4 Run ID, the same task ID and a positive decimal slot without leading zeroes. Do not dereference it in the standalone validator.

A revision identity is exactly `base: commit`, `head: commit`, `working_tree_digest: digest`. Base and head use the same Git object-ID width. `revision` must be present for Git work. Portable non-Git attempt evidence may use explicit `null`; PR 2 requires a revision identity for a repository-backed expanded attempt.

**Revision**

Exactly:

```json
{
  "kind": "revision",
  "base": "<commit>",
  "head": "<commit>",
  "working_tree_digest": "<digest>"
}
```

Apply the same revision identity validation. No Run or result is required.

**Artifacts**

Exactly:

```json
{
  "kind": "artifacts",
  "artifacts": [
    {"ref": "docs/plan.md", "version": "3", "digest": "<digest>"}
  ],
  "governing_sources": [
    {"ref": "docs/spec.md", "version": "7", "digest": "<digest>"}
  ]
}
```

Each item is exactly `ref: text`, `version: text`, `digest: digest`. `artifacts` is nonempty. `governing_sources` may be empty; if sources were needed but unavailable, record that limitation and do not claim verified coverage. Reject duplicate `(ref, version)` identities within each list and inconsistent digests for the same identity across lists.

Artifact refs are stable resource identifiers, not instructions to open files. The portable validator never fetches a URL or resolves a host path. No Git revision, branch or checkout is required.

**Revision evidence ownership.** The reviewer supplies the reviewed base, head and working-tree digest as evidence. The report must describe the actual reviewed snapshot, including uncommitted changes when present; `working_tree_digest` is the SHA-256 of the repository state fingerprint printed by the helper below, not the result JSON digest, a Git commit ID or a claim that the checkout was clean. The reviewer never constructs or hashes a manifest by hand. If the helper is unavailable or fails, no report for Git work is produced; the reviewer returns a findings-only scope blocker that names the failure.

**Snapshot helper.** PR 1 adds `core/kapisch_core/review_snapshot.py`, run as `python -P -m kapisch_core.review_snapshot --repo <root>`. It prints one JSON object, `{"head": <commit>, "working_tree_digest": <digest>}`, and exits 0; on any capture failure it prints the error to stderr and exits 1 with no stdout. The digest is `sha256(capture_repository_state(root, untracked).canonical_bytes())`, where `untracked` is every nonignored untracked path from `capture_untracked` except those under `.kapisch/`. Before encoding, drop the entries the capture marks as not included (`dataclasses.replace(state, untracked=tuple(e for e in state.untracked if e.included))`): the capture otherwise records every untracked path, so `.kapisch/` records would change the digest. It reuses the existing capture (`_repository_fingerprint.py`): HEAD, index, worktree and untracked content, with its concurrent-change checks, and no new manifest format. An untracked path outside `.kapisch/` that the capture did not include appeared after listing, so the helper fails. It writes nothing. The helper does not report `base`; the reviewer takes it from the review request or claim. The digest is evidence only: the validator and replay never recompute it, so a later change to the fingerprint encoding does not invalidate stored reports.

### 3.5 Lens evaluations

An evaluation is exactly:

```json
{
  "lens": "testing_verification",
  "verdict": "pass",
  "criteria": ["The regression is exercised at the public boundary."],
  "evidence": ["tests/test_example.py:42; focused suite passed."]
}
```

- `lens`: one of the eight identifiers below, unique in the report.
- `verdict`: exactly `pass`, `fail` or `inconclusive`.
- `criteria`: nonempty texts.
- `evidence`: texts. A `pass` or `fail` requires at least one evidence item. An `inconclusive` evaluation may have no evidence if the report identifies the missing verification or limitation.

A report may cover more lenses than a task requires. A finding must name an evaluated lens. Preserve the original verdict even where a later human decision permits continuation.

A `pass` is incompatible with a blocking finding on that lens. A `fail` is not automatically a pass when no findings are recorded: it remains a failure and is not exceptable or disputable without an actual covered blocker. `inconclusive` never satisfies a gate.

### 3.6 Findings

Exactly these fields:

| Field | Type and rules |
|---|---|
| `finding_id` | `id`, unique across the report |
| `lens` | one of the report's evaluated lens identifiers |
| `severity` | literal `P0`, `P1`, `P2` or `P3` |
| `blocking` | `bool` |
| `confidence` | literal `high`, `medium` or `low` |
| `location` | `text`; a source location or stable artifact locator |
| `trigger` | `text` |
| `impact` | `text` |
| `evidence` | nonempty texts |
| `required_fix` | `text` |
| `required_regression_coverage` | `text` |
| `restriction` | literal `none`, `normative` or `security` |

`P0` and `P1` require `blocking: true`. `P3` requires `blocking: false`. The reviewer chooses the Boolean for `P2`. Restriction is explicit, never inferred from the lens, severity or task permission.

A human disposition does not change any field in this object.

### 3.7 Provenance

Exactly:

```json
{
  "reviewer_role": "kapisch-reviewer",
  "independent_context": true,
  "read_only": "instructed"
}
```

`reviewer_role` is the literal `kapisch-reviewer`; `independent_context` is a Boolean; `read_only` is `enforced`, `instructed` or `unavailable`.

A structurally valid report may record a non-independent context. It cannot satisfy a gate. A report that counts for eligibility must have `independent_context: true`. `read_only` records the actual capability; `enforced` is not required by the gate. Instruction alone is never `enforced`. Disclose unavailable or unenforced isolation in the reviewer's limitations where relevant. Structural validation does not authenticate a reviewer or independently prove isolation.

### 3.8 Portable reviewer contract

Update `core/contracts/policy/review.md` and the task-first portion of `core/contracts/roles/reviewer.md`. Keep existing risk names and methods. Scope the sentence at `core/contracts/policy/review.md:39` about authoritative approval/readiness to the legacy integrated workflow. Task-first and standalone findings, recommendations and passes are evidence, never human approval or side-effect authority.

The reviewer establishes target identity, intended status, audience, governing sources, dependencies and available evidence before evaluating. It retrieves only applicable context, follows material relationships discovered during review, and names missing or unverified inputs. General documentation and cross-document review do not depend on a Git diff.

The shared contract must contain this minimum lens table:

| Identifier | Required context and evaluation criteria | Expected evidence and escalation |
|---|---|---|
| `intent_requirements` | Intended outcome, actors, boundaries, acceptance criteria, exclusions, governing requirements; challenge completeness, contradictions and unauthorized scope. | Requirement-to-behavior or requirement-to-artifact trace, counterexample or missing acceptance case. Escalate unresolved intent, authority or material scope choices. |
| `research_documentation` | Target status/audience, sources, versions, linked documents, relevant implementation, tests and observed behavior; check claims, currency, consistency and usability. | Located primary sources, compared versions, cross-document references and observed mismatches. Escalate missing authority or unverified material claims. |
| `architecture_contracts` | ADRs, interfaces, schemas, data ownership, compatibility, NFRs and dependencies; check invariants, direction, lifecycle and failure semantics. | Contract/consumer traces, boundary cases, ownership and compatibility evidence. Escalate incompatible changes, conflicting invariants or unresolved design authority. |
| `decision_readiness` | Material explicit and implicit decisions, assumptions, alternatives, constraints, consequences and remaining questions; challenge proportionality and fidelity to intent. | Decision-to-evidence trace, viable simpler/safer alternative or reason none applies, unresolved trade-offs. Escalate choices requiring human judgment; do not approve them. |
| `code_quality` | Changed implementation, callers, language/project standards and maintenance boundaries; check correctness, clarity, cohesion, concurrency and failure handling. | Located behavior and execution paths, reproducible trigger and relevant tests. Escalate material correctness, reliability or maintenance risks. |
| `security_privacy` | Trust boundaries, actors, permissions, selectors, data sensitivity, isolation and external effects; check least privilege and unauthorized paths. | Actor/resource traces, negative access evidence, isolation tests and auditability. Mark applicable restrictions; escalate security or normative violations. |
| `testing_verification` | Acceptance obligations, tests, verification strategy, relevant failure and restart paths, available runtime evidence; check what is actually proved. | Assertions, commands/results, uncovered cases, negative checks and omissions. Escalate material unverified behavior or inadequate proof. |
| `operations_deployment` | Deployment, configuration, migration, dependencies, monitoring, recovery, rollback and support constraints; check executability and safe operation. | Operational procedures, failure simulations, migration/rollback evidence and recovery expectations. Escalate unsafe deployment, data loss or unavailable recovery guarantees. |

Preserve the applicability table at `core/contracts/policy/risk.md:19–32`. Map its names under the eight, without creating additional WorkOrder identifiers:

- `behavior` → `intent_requirements`, `code_quality`;
- `api`, `compatibility` → `architecture_contracts`;
- `security`, `permissions`, `privacy`, `tenant-isolation`, `audit` → `security_privacy`;
- `data` → `architecture_contracts`, `security_privacy`;
- `concurrency` → `code_quality`, `architecture_contracts`;
- `migration`, `recovery`, `operations` → `operations_deployment`;
- `tests` → `testing_verification`.

These are applicable methods, not exclusive ownership boundaries. Preserve the six conditional methods of product §5.14: semantic consistency and invariants; dependencies and traceability; authority and ownership; temporal and lifecycle consistency; proof obligations and evidence quality; executability, feasibility and simplicity. Apply Decision Challenge to every material decision and Mutation and Side-effect Justification when relevant. Requested emphasis cannot suppress material findings. Record criteria actually used, evidence, limitations and escalation in the report.

The contract names the §3.4 snapshot helper as the only producer of `working_tree_digest`.

Retain the distinction at `core/contracts/roles/reviewer.md:13–20` between standalone retrieval and durable retained instructions. Do not make durable review depend on mutable installed methodology files.

Regenerate the three bundle copies using `tooling/build/build_bundle.py:20–43`. The bundle compiler inventories existing role and policy sources (`bundle.py:385–402`); do not introduce a new policy ID or change the legacy review capability/version.

## 4. PR 2 — WorkOrder requirement

An expanded task may add exactly:

```json
"review": {
  "lenses": ["architecture_contracts", "testing_verification"],
  "exceptions": "blocking_p2"
}
```

- `lenses`: nonempty JSON array of unique members of `REVIEW_LENSES`.
- `exceptions`: exactly `none` or `blocking_p2`.
- Both fields required. No unknown keys, nulls, implicit defaults, aliases, risk-method identifiers or empty requirements.

Absence means no review requirement. Do not synthesize the object or write empty review metadata into an old WorkOrder.

**Dropping a reviewed dependency needs approval** (owner decision). `depends_on` is a free edit (`_multi_task_records.py:62–63`), so a coordinator could drop the edge to a rejected task and release its dependent. `_approval_required` also returns true when, for a task in both the head and the new revision, a task carrying `review` in the head leaves its `task_lineage`. Rerouting that keeps it in the lineage stays a free edit. The refusal is the existing `NEW_APPROVAL_REQUIRED`, at publication and on reload. Revisions with no `review` task behave as before. This does not stop a new duplicate task that never depended on the reviewed one.

A review requirement is approval-relevant and part of the frozen claimed task entry. Before first claim, changing an existing requirement follows the existing new-approval rule. After first claim, adding, removing, reordering or changing it fails the existing claimed-task freeze, including after removal and reintroduction. Use the actual claim-bound WorkOrder to judge the result, not whatever requirement a caller supplies or the current head happens to contain.

Reject `review` on the single-task WorkOrder or its `task` object, even if null or empty. The existing single-task `advisory_review` field is unrelated and unchanged.

## 5. Review publication and persisted identity

### 5.1 API

Add to `multi_task.py`:

```python
def record_review_report(
    state_root: str | Path,
    run_ref: str,
    report: dict[str, Any],
    *,
    source_root: str | Path,
) -> Stored: ...
```

Use the ordinary expanded-Run root opener, owned-JSON input and `open_for_write` lock. Check closure before surfacing deferred input failures. Validate the existing generation before appending. No caller-supplied sequence or filesystem destination.

Publication:

1. Validate `review_report/1`.
2. Require `target.kind == "attempt"`.
3. Resolve the exact canonical same-Run task/result slot from validated attempt history. Require matching task ID, ref and raw-byte digest. The result must exist; a claim alone is insufficient.
4. Require the reviewed revision identity for a repository-backed expanded attempt. Its `base` must equal the bound claim's `base_commit`. Require valid `head` and `working_tree_digest`; never infer them from the result.
5. Allocate `n = len(validated_reviews) + 1` while holding the lock.
6. Publish only `reviews/<n>.json` with the normal exclusive atomic writer and return `Stored`. The file contains the report itself, without a Run wrapper or injected sequence.

A report may describe a historical stored result, an unsuccessful attempt, an unrequired lens or a non-independent review. Such evidence is not automatically eligible. A report for another result cannot supersede the review of this result.

A call whose bytes match the current report on that result for every lens it names returns the existing slot and writes nothing. Before publishing, the caller notes the stored reports (status `records.reviews`). After a lost response it reads them again (`load_review_report`): a matching report published since then means the publication succeeded. Otherwise it may resubmit only if no report published since then covers an overlapping lens of that result; reports already in the noted inventory do not prevent this. If one does, or the noted inventory is lost so order cannot be established, it does not resubmit, because an old return could become the latest evidence. A closed Run refuses publication, including identical content.

### 5.2 Storage and loading

The sole new directory is:

```text
.kapisch/runs/<run_id>/reviews/
    1.json
    2.json
    ...
```

Missing directory means zero reports. Require canonical, contiguous, positive decimal filenames starting at 1. Apply the existing directory type, symlink, crash-scratch, duplicate-key, regular-file, safe-path and immutable-publication rules. An unknown entry, gap, missing bound target, digest mismatch, malformed report or invalid revision binding fails closed.

`History` gains `reviews: list[Stored]`, in numeric order. Load and validate it after the attempt identities and results it targets are established. Keep the report data separate from `Snapshot.reports`, which continues to mean aggregation reports.

Do not read installed reviewer files, reconstruct a diff, inspect current HEAD, run a reviewer or ask a controller for a verdict during reload.

### 5.3 Git evidence limitation

The result format is unchanged. The core can establish that a report names a real attempt result, that its review base agrees with the claim and that its exact reviewed revision is durably recorded. It cannot establish from the old result alone that an asserted reviewed head/tree was the workspace at result publication. Do not claim that it can.

**Repository preconditions.** The §3.4 helper fails on submodules, sparse checkout, skip-worktree, intent-to-add entries, untracked symlinks and nested repositories, and needs `/proc/self/fd` (Linux). There no report for Git work can be produced, so a required lens could never be satisfied. Document this beside the WorkOrder `review` field. The helper also honours global and `.git/info/exclude` rules, unlike output collection, so an ignored recorded output is not in the digest.

The reviewer/adapter owns the accuracy of this observation just as it owns the review verdict. A new review of the unchanged result is not a new attempt, regardless of a different claimed reviewed head. It cannot evade the same-result override rule. A fix that changes the work requires a new attempt/result.

## 6. HumanDecision contracts

### 6.1 Shared record

Add exactly four `decision_type` values:

- `review_remediation`
- `review_exception`
- `review_override`
- `review_dispute`

Use the existing HumanDecision producer and decision inventory. Do not create a review-decision directory, a second approval channel, or a new interpretation of `approval`, `risk_acceptance` or `external_effect_authorization`.

For these four variants the exact required top-level fields are:

| Field | Type |
|---|---|
| `decision_id` | `id`, matching filename |
| `run_id` | canonical Run UUIDv4, matching owner |
| `question_id` | `text` |
| `question` | `text` |
| `answer` | literal `authorize` |
| `subject` | exact subject string below |
| `scope` | exact canonical JSON string below |
| `decision_type` | one of the four new literals |
| `source_kind` | `direct_operator`, `operator_reported_external` or `external_artifact` |
| `governing_inputs` | existing historical input array; every item exactly `{"ref": text, "digest": digest}` |

Optional fields are `source_ref: text`, `approving_party: text`, and `supersedes` with existing semantics. `source_ref` is mandatory for `external_artifact`. Each supersession edge is exactly `decision_id`, `decision_ref`, `decision_digest`, with the existing graph, identity, uniqueness and digest checks.

No new top-level free-form `reason`, `finding_ids`, `report_ref` or `review` extension. The specific reason and authority belong to the canonical scope. Preserve the existing historical governing-input semantics; a review decision is not a WorkOrder approval and does not receive an applicability record to release a lens.

The coordinator records the human's explicit direction and source. Machine checks establish type, identity, binding, recorded provenance and applicability, not the authenticity of a conversation. An agent is not authorized to manufacture human input, a re-review instruction or a dispute.

### 6.2 Subject and scope encoding

Let `R` be a validated stored review report. Define the subject exactly as:

```text
review report <R.ref> sha256:<R.digest>
```

There is one ASCII space between words, no terminal whitespace and no LF. `R.ref` is the full portable Run-relative reference.

`scope` is a **string**, not an object. Its value is the UTF-8 text of the existing task-first canonical serialization of the scope object, with exactly the serializer's one final LF removed. Sorted keys, compact separators and the same JSON escaping as `_task_artifacts.py:79–88`. An equivalent but differently formatted string does not match.

Validate the parsed scope with duplicate-key rejection and the exact variant shape, then require canonical re-encoding equality. Never use substring matching or silently canonicalize a supplied decision. One helper owns construction for producers and comparison for consumers.

Every scope includes:

```json
{
  "task_id": "implement",
  "result": {"ref": "<result_ref>", "digest": "<result_digest>"},
  "lens": "testing_verification"
}
```

Call this the common scope. It must match the subject report's attempt target and an evaluation in that report. A consumed decision must address a lens required by the claim-bound task.

### 6.3 Variant-specific scope

| Decision type | Subject report | Additional exact scope fields | Meaning |
|---|---|---|---|
| `review_remediation` | Rejected report | None | Authorize one retry of the exact rejected result against the named non-pass; no dependency release. |
| `review_exception` | Failing report | `finding_ids: nonempty array[id]` | Permit continuation notwithstanding the specified eligible blocking P2 findings. |
| `review_override` | Later passing report | `failed_report: binding`, `reason: text` | Human confirms a new independent pass on the unchanged result after the specified earlier failure. |
| `review_dispute` | Failing report | `finding_ids: nonempty array[id]`, `reason: text` | Human identifies the specified findings as reviewer errors, with a written reason. |

`finding_ids` are unique and strictly ascending by identifier. The order is part of the canonical scope; a producer must construct it in that order. Every ID must exist on the named report and lens. Do not infer this set from an unstructured answer.

For an override both reports must exist, concern the exact same task/result binding and cover the named lens. The failed slot must precede the passing slot. The original verdicts must be `fail` and `pass`, respectively.

Validate structural and exact report/target bindings when a new review decision is published and when persisted decisions are read with their Run history. A decision cannot precede its subject report or an override's failed report. Check *current* applicability separately at consumption: a decision that became stale remains valid historical evidence, not current authority.

### 6.4 Consumption and supersession

A decision citation is exactly `{"ref": "<full decision ref>", "digest": "<raw-byte SHA-256>"}`. Resolve it through the checked same-Run decision inventory. Require the exact type, answer, subject, scope and report binding. Wrong type, extra or missing IDs, wrong result, wrong lens, wrong Run, digest mismatch, missing target and superseded authority cannot release the edge.

At admission evaluate the full current supersession graph. At replay a decision existed at a transition only if the evidence of §8.3 proves it; that evidence also proves its transitive supersession targets existed.

Use the existing lineage algorithm. A superseder known to precede a transition invalidates use of its target at that transition. A later superseder never invalidates an otherwise valid past gate or claim retroactively. A later superseder of an active review disposition prevents further reliance on it and requires a new gate before further release. A later superseder of an already consumed remediation direction does not undo the attempt.

Completion `decision_set` remains the current, sorted, complete set of decision IDs and digests. Historical completion validation must include every review disposition and remediation decision its gate and accounted attempts consumed, and their supersession closure, in addition to existing requirements. No new decision-set format.

`multi_task` exports `review_decision_request` so a coordinator obtains the exact `subject`, `scope` and `answer` text instead of reconstructing it. It also exports `load_review_report`, which returns the stored report a `{ref, digest}` binding names, and `multi_task_status` lists those bindings per required lens as `review_evidence`, so a restarted coordinator needs no file reading or hashing of its own.

## 7. Gate format and evaluation

### 7.1 Gate fields

Retain existing gate fields:

- `report_ref`, `report_digest`, `tasks`, `issues`;
- optional `completion`, with its existing exact shape.

Add one **core-generated** top-level `review_seq` under §8. The coordinator's `record_gate` input must not supply it.

A gate task entry retains `task_id`, `eligibility`, `reason`; eligible entries retain `accepted_result_ref`, `accepted_result_digest`; `carry_forward` remains optional under its existing rules. Add exactly one conditional field:

```json
"reviews": [
  {
    "lens": "testing_verification",
    "report": {"ref": "<review ref>", "digest": "<digest>"}
  }
]
```

`reviews` is present **if and only if** the entry is `eligible` and the accepted result's claim-bound task has a review requirement. It is an array containing exactly one entry per required lens, in the requirement's declared order. No duplicates, missing lenses, additional lenses, optional nulls or empty array. An `ineligible` or `pending` entry may not carry review citations. An unreviewed task may not carry them either.

Each citation requires `lens` and `report`. The only optional fields are:

- `exception: binding`
- `override: binding`
- `disputes: nonempty array[binding]`

No duplicate decisions. Order dispute bindings by ascending decision ref. The reviewer produces the report content; the coordinator chooses which exact evidence and human authority to cite; the kernel validates it and supplies the watermark.

### 7.2 Result and report selection

At gate admission:

1. Validate the judged aggregation and existing gate rules: one task entry per reported task, proper issue/completion shapes, succeeded current result, exact accepted binding, no scope violations, all uncertain effects released and any required compatible carry-forward assessment.
2. Require the accepted binding to be the succeeded result **in the judged aggregation**, not merely another result of the same task.
3. Resolve that result's claim and WorkOrder. Read the requirement there.
4. For each required lens select the highest numbered review at or before `review_seq` whose target is the **exact result ref and digest** and whose `lenses` includes that lens.
5. Require the citation to bind that exact review. A report covering several lenses may be cited several times. A later report covering a different lens or result does not replace this one.
6. Require the selected report to be independent. Do not skip a newer non-independent or inconclusive report to find an older usable pass.
7. Apply §7.3. All required lenses must independently satisfy it.

No report, a stale citation, a report for a predecessor attempt, a non-independent selected report, or a non-pass without valid authority prevents `eligible`. Publishing evidence alone never changes a gate.

Historical gate replay performs the same evaluation against the aggregation's recorded attempt prefix, the gate's watermark and its historically established decisions. It must not compare the historical accepted result to today's tip after a remediation attempt.

### 7.3 Lens disposition

**Pass.** A passing review with no earlier relevant failure requires no disposition. `exception` and `disputes` are forbidden. A pass cannot be manufactured by deleting or altering a finding.

**Override.** On the same result and lens, if a later pass replaces a failure, require `override` naming an exact `review_override` decision that binds the selected pass and the latest preceding failed review for that result/lens. Preserve both reports. Do not allow repeated passes or an intervening inconclusive report to erase an unresolved earlier failure without human confirmation. An earlier gate's citation does not discharge this: every gate that selects a pass with an earlier failure on the same result and lens cites the override, so losing that decision's authority blocks release. The same decision may be cited again while the selected pass and the latest earlier failure are unchanged. A pass after only an inconclusive review, and a pass on a new result, need no override.

The human directs re-review and confirms the new pass with a reason. The gate checks the decision; it does not initiate re-review or infer human direction from the existence of two reports.

**Inconclusive.** No exception, override or dispute turns an inconclusive report into a pass. A missing review is likewise not exceptable.

**Fail.** `override` is forbidden. Start with the set of blocking finding IDs for this lens. A failure with no blocking findings remains a failure; require a new review rather than accepting an empty disposition.

1. Apply each cited `review_dispute` to its exact nonempty set of blocking findings. IDs must be disjoint across disputes. Reject P0 and any finding whose `restriction` is not `none`. A P1 or unrestricted blocking P2 may be disputed. No WorkOrder exception permission is needed. A dispute removes only its specified reviewer errors from the set of blockers; it is not a generic risk waiver.
2. If blockers remain, `exception` is required. The task must specify `exceptions: "blocking_p2"`. Require one exact `review_exception` covering **all and only** remaining blocking findings, each P2 and `restriction: "none"`. No partial, extra, nonblocking, P0, P1, normative or security coverage.
3. Reject an unused exception, empty or redundant dispute, overlap, missing disposition, or any remaining blocker.

The original report, verdict and findings remain unchanged. Admission is an authorized continuation, never a rewrite to `pass`.

### 7.4 Later reports and new gates

For an accepted reviewed result, inspect each required lens's subsequent reports after the gate's `review_seq` through the candidate transition's watermark.

A newer `fail` or `inconclusive` blocks new claims of **all descendants** and completion until a new gate evaluates that evidence. An intervening pass alone does not clear this block. A subsequent pass following only a pass does not by itself revoke an accepted gate. A newer non-independent review cannot be relied on as a fresh independent pass.

A report for another result, another task or an unrequired lens does not invalidate this acceptance.

The coordinator may publish a new aggregation and gate; it cannot edit the old gate. The latest gate must itself accept the required ancestor's current result with current valid citations before release. An omitted or pending reviewed ancestor cannot be bypassed by accepting only its immediate child. Keep independent branches available.

A newer superseding decision that invalidates a cited disposition has the same prospective effect. An unrelated review or decision does not block independent execution.

## 8. `review_seq` and ordering

### 8.1 Representation

`review_seq` is the number of successfully published review files under the Run lock at the transition. It is the highest contiguous review slot, not an aggregation number, verdict count, timestamp or per-task counter.

- When no review files exist, omit `review_seq` on new gates and claims. Its effective historical value is zero.
- When at least one review file exists, every newly published gate and every newly published claim, including independent and retry claims, has `review_seq: integer >= 1`.
- An explicit zero, negative, Boolean, float, string or value beyond the validated review inventory is invalid.
- The coordinator and adapter do not supply this field. The kernel alone stamps it on gate and claim publication.
- Never inject a field into already stored bytes.

For idempotent resubmission of an already published gate, compare the caller-owned gate content against the existing gate using its **original** kernel-generated watermark. A later review does not permit mutation of the old gate and must not make an identical open-Run resubmission fail merely because the current report count increased.

### 8.2 Replay constraints

Validate the watermark before using a prefix:

1. It is absent or a valid positive integer within the current contiguous inventory.
2. Gate watermarks are nondecreasing in gate-slot order.
3. A gate citation and every report named by its review decisions are within the gate's prefix.
4. A claim's watermark is at least its bound gate's watermark, and its remediation report is within its prefix.
5. Watermarks do not move backward along a task's attempt chain or across claims at successively later WorkOrder revisions. Do not invent order among unrelated claims at one revision.
6. A report's target claim necessarily precedes that report: the target claim's effective watermark is strictly less than the report's slot.
7. No claim that precedes a gate in the §8.3 relation can have a watermark greater than that gate's, whether or not the judged aggregation accounts for it.
8. Replay each claim's ancestor and remediation conditions through its own prefix, not through today's review inventory. Ordinary later negative reports do not revoke existing claims.

Reject an impossible ordering, missing marker where a positive lower bound is established, out-of-range binding or nonmonotone prefix. Never use file mtime, process memory, UUID order or caller assertions to repair the history. §8.3 records the one accepted exception: joint feasibility of effect releases.

The watermark is a kernel-produced durable observation under the same lock as publication. Like other immutable Run records, it is not an authenticated external event log: an independently rewritten, internally consistent history cannot reveal unrecorded real-world ordering. Do not claim stronger tamper detection than the persisted bindings provide.

### 8.3 Evidence that establishes order

Replay orders kernel records by one precedence relation: the transitive closure of the edges below. An edge says the first record was published before the second. The list is closed: nothing else establishes order, including timestamps, file metadata, identifiers, ref sort order, caller assertions and controller memory. Each edge rests on a binding the producer validates at publication, or on per-kind slot order. Each row is one function of the same name in `_multi_task_precedence.py`.

The records are WorkOrder revisions, applicability records, decisions, review reports, aggregations, gates, claims, results and observations.

| Edge rule | Earlier | Later |
| --- | --- | --- |
| `_slot_order` | each WorkOrder revision, applicability record, review report, aggregation and gate | the next slot of the same kind |
| `_attempt_order` | a claim; its result; that result and its observations | its result; its observations; the task's next claim |
| `_decision_targets` | a superseded decision | its superseder |
| `_decision_reports` | the review reports a review decision names (subject and `failed_report`) | that decision |
| `_applicability_decisions` | an applicability record's decision | the record |
| `_workorder_bindings` | a revision's approval and applicability record | the revision |
| `_claim_bindings` | a claim's WorkOrder, bound gate, effect releases, remediation report and decision | the claim |
| `_review_results` | the result a review report targets | the report |
| `_report_bindings` | the WorkOrder, claims and results an aggregation names, earlier attempts included | the aggregation |
| `_report_triggers` | the stored record whose `ref` and `digest` both equal an aggregation's trigger | the aggregation |
| `_gate_bindings` | a gate's aggregation, cited reports and decisions, completion decision set, accepted results, carry-forward source result and target WorkOrder, and the revision that first had each task an issue names | the gate |
| `_review_count` | review report number `review_seq`; a claim or gate | that claim or gate; review report number `review_seq` + 1 |
| `_head_succession` | a claim or aggregation of revision N, which required N to be the head | revision N+1 |
| `_next_gate` | a claim binding gate N, or none (N = 0) | the next existing gate with a slot above N (slots may be sparse) |
| `_accepted_tips` | a gate accepting a result, which was then the task's newest | the task's next claim |
| `_completion_set` | a completion gate | every decision its `decision_set` omits |
| `_frozen_dependencies` | a claim carrying `review_remediation` | every claim of a task that depends on its task |
| `_consumed_authority` | a gate or claim that needed a decision current | each decision superseding it |

A gate needs current the decisions it cites. A claim needs current its WorkOrder's approval, its effect releases, its remediation decision, and the dispositions its bound gate cites for the claim's ancestors.

A trigger that names no stored record is not evidence and replay does not reread it. Gates, results, observations, review reports, decisions and applicability records do not require the head, so `_head_succession` does not order them.

Every gate and claim is judged by the closure:

- **Possible order.** No gate, claim or aggregation may precede itself. This is how review watermark floors, preceding claims and frozen history are enforced.
- **Established decisions.** The supersession targets of every decision preceding a transition count as superseded at it.
- **Releases.** Where replay needs only that an effect release existed (an accepted result's effects at a gate, a dependency's effects at a claim), at least one candidate must be an observation, or an authorization that is neither superseded at the transition nor placed after it by the relation. The completion decision-set restriction still applies. Other candidates never refuse a history.
- **Later gates and completions.** A later gate or completion never proves that a decision it names existed at an earlier transition. A later completion can prove that a decision it omits did not: `_slot_order` and `_completion_set` place that decision after the earlier gate, which therefore cannot count it as a release.

**Limit: which authorization was bound.** Replay does not re-derive which of several usable authorizations the kernel bound in a retry claim: it checks the stored binding and never compares it with the release the kernel would choose. Closed Outcome validation is not limited this way: it recomputes the releases and compares the whole record.

**Accepted limitation: joint feasibility is not checked.** Release candidates are judged one effect at a time. A transition needing releases for several effects (of one result, several accepted results or several dependencies) is not refused when each effect has a feasible candidate but no choice of one per effect is mutually compatible, for example when the only authorization for one effect supersedes the only authorization for the other. The producer judges all releases against one supersession graph under the Run lock and refuses that state, so only an edited or corrupted Run can hold it. By owner decision (2026-12-27), replay does not search for a compatible choice. This is not a checked invariant: do not claim that replay refuses every impossible release history.

## 9. Claims, remediation and recovery

### 9.1 Ordinary claims

Existing required claim keys remain exactly:

```text
run_id, task_id, attempt_seq, attempt_id, output_ref, mode,
workorder_ref, workorder_digest, gate_ref, gate_digest,
workspace_id, base_commit, capabilities
```

Existing conditional `retry_of` and effect-release fields retain their rules. Add only the `review_seq` of §8 and the conditional `review_remediation` of §9.2.

For readiness at a candidate WorkOrder, continue checking all existing direct dependency, authority and gate issue rules. Additionally compute `task_lineage(tasks, task_id) - {task_id}` and check every reviewed ancestor against the latest gate, exact current accepted result, valid dispositions and any newer blocking evidence. Use the claim-bound WorkOrder and gate on replay. A task's own requirement does not prevent its initial execution.

If a task has already been claimed, a later report cannot invalidate that claim or prevent recording its result. It can block further execution of descendants and completion.

### 9.2 Remediation request and claim

Extend the keyword-only signature of `retry_task` with:

```python
review_remediation: dict[str, Any] | None = None
```

The value, when supplied, has exactly:

```json
{
  "lens": "testing_verification",
  "report": {"ref": "<review ref>", "digest": "<digest>"},
  "decision": {"ref": "<decision ref>", "digest": "<digest>"}
}
```

Own the request as plain JSON before taking the lock. The kernel copies the validated binding into the new claim under the identically named field. Do not auto-select a decision from several possible decisions.

The additional succeeded-result retry case requires all of:

- the existing request names the exact head WorkOrder and newest result;
- the predecessor status is `succeeded`;
- the predecessor's frozen task requires this lens;
- the cited report reviews that exact result/lens within this claim's watermark and its original verdict is `fail` or `inconclusive`; it need not be the latest, so a human can order a fix despite a later pass;
- the exact, current `review_remediation` decision binds that report, result and lens;
- no dependent has already been claimed, including a transitive dependent or a dependent subsequently removed from the head;
- the existing three-attempt maximum, scope, current approval, compatible governing inputs, dependency readiness, uncertain-effect releases and any required checkpoint assessment allow the retry;
- live preflight succeeds.

At admission, refuse if any claimed task's claim-bound `depends_on` names this task, whether or not it is still in the head. A claimed transitive dependent implies a claimed direct one. Replay needs no new claim check for this: it orders the remediating claim before every dependent's claim (the `_frozen_dependencies` edge of §8.3), and a valid later descendant claim binds a gate accepting the repaired result.

Require `retry_of` to bind the exact immediately preceding result, unchanged `base_commit`, fresh attempt ID and output location, and the normal monotone WorkOrder/gate bindings. For a succeeded predecessor, `review_remediation` is mandatory. For a first claim or a failed/interrupted predecessor it is forbidden. A cancelled predecessor remains nonretryable.

Do not globally add `succeeded` to `RETRYABLE_STATUSES`. Extend the successor validator and retry-checkpoint assessment purpose only for the explicit review-remediation case. A gate may carry a `retry_checkpoint` assessment for a succeeded result only if the claim-bound task requires a lens with a non-pass for that exact result within the gate's `review_seq`; replay checks the same. A compatible `retry_checkpoint` across changed authority is not a reuse acceptance and releases no dependencies.

A remediation direction authorizes execution, not eligibility. Publication of the fix claim immediately makes the earlier result unavailable as the current result. The new attempt must receive a result, its own required reviews and a new accepting gate. Old review evidence cannot transfer to the new result, including when output content happens to be identical.

### 9.3 Baseline and interruption

Use the existing clean checkout at the original `base_commit`, including staged changes, ignored-state conventions, capability and occupancy checks. The adapter may reapply the rejected work there, then apply the fix. The new result and review cover the combined work. Do not reset user work, change the baseline or automatically start a new branch.

If HEAD moved, reject the retry with the existing baseline error. A new approval and the existing WorkOrder replacement process are the way forward, not an implicit rebase of the old claim.

An interrupted or failed remediation attempt follows the existing ordinary retry rules with no new remediation field on that successor. The earlier remediation direction remains historical evidence. Pending, interrupted, failed or still-rejected work cannot restore the preceding success's eligibility.

Three total claims per task, not three remediation attempts in addition to ordinary attempts.

## 10. Admission, replay and completion

### 10.1 Shared validation layers

Use three boundaries:

1. **Portable shape:** pure report, requirement and decision-scope validation. No filesystem or live policy.
2. **Persisted binding:** resolve validated stored reports, decisions, WorkOrders, attempts, aggregations and gates; validate exact digests, frozen requirements, historical prefixes, effect releases, supersession facts and ordering.
3. **Current admission:** apply current head, actual latest gate, current decision graph, complete current report inventory and existing live preflight as appropriate.

Never reuse current-tip or full-current-inventory checks as a substitute for historical validation.

`load_history` must validate report shape/target bindings and review-decision references. `load_snapshot` must validate all gates, claims and historical review consumption. The public expanded `validate_run` path keeps its current scope (history validation); claim and gate replay runs where the snapshot loads (status, claim, gate, Outcome). Avoid an import cycle between history and snapshot: assemble the full public validation at the existing facade or a higher-level validation boundary rather than importing snapshot into its lower-level record loader.

Validate a new review decision against already published reports before its own publication. Validate a new gate or claim against one locked snapshot and publish only after all checks pass.

### 10.2 Historical success and carry-forward

A historical aggregation already describes an attempt prefix (`_multi_task_attempt_view.py:56–88,216–224`). Use that prefix to resolve the exact result the gate could have accepted. Require the accepted binding and reported result to agree and validate the claimed task, success, scope violations, effect releases and carry-forward edge for that specific attempt.

Separate the historical acceptance check from `reuse_current`, which must continue to require the present tip for *current* reuse. The historical gate for attempt 1 must remain readable after a lawful remediation claim for attempt 2; it must not make attempt 1 currently reusable.

Claim-edge replay is unchanged: remediation is refused once a dependent is claimed (§9.2).

### 10.3 Completion

Preserve the eight-condition predicate and its order. Add review currency to condition 5, alongside head-task eligibility:

- every in-head task must remain in scope and eligible for its exact current result;
- every required lens must have the valid accepting gate evidence;
- no subsequent blocking review may be pending;
- no consumed review disposition may have lost current authority.

The final task is subject to the same rule even when it has no descendants. Existing current aggregation, resolved claims/effects, no issues, decision-set and applicability rules continue to apply.

`Outcome` has no new fields. It binds the gate, which binds the cited reports and human decisions. Validate a closed Outcome by the same persisted snapshot and existing exact equality, without observing the current checkout.

## 11. Diagnostics, status and recovery

Use `ContractError`. Keep existing diagnostic text and refusal ordering for existing failure modes. New constants and stable text:

| Constant | Text |
|---|---|
| `INVALID_REVIEW_REPORT` | `invalid review report` |
| `UNSUPPORTED_REVIEW_VERSION` | `unsupported review report version` |
| `INVALID_REVIEW_TARGET` | `invalid review target` |
| `INVALID_REVIEW_LENS` | `invalid review lens` |
| `INVALID_REVIEW_FINDING` | `invalid review finding` |
| `INCONSISTENT_REVIEW_VERDICT` | `inconsistent review verdict` |
| `INVALID_REVIEW_PROVENANCE` | `invalid review provenance` |
| `INVALID_REVIEW_REQUIREMENT` | `invalid task review requirement` |
| `SINGLE_TASK_REVIEW` | `review requirements require an expanded Run` |
| `REVIEW_RESULT_MISMATCH` | `review does not bind a stored attempt result` |
| `REVIEW_REVISION_MISMATCH` | `review revision does not match the claimed baseline` |
| `INVALID_REVIEW_SEQUENCE` | `invalid review sequence` |
| `INVALID_REVIEW_BINDINGS` | `invalid gate review bindings` |
| `REVIEW_MISSING` | `required review is missing` |
| `REVIEW_STALE` | `review is not current` |
| `REVIEW_NOT_INDEPENDENT` | `review is not independent` |
| `REVIEW_FAILED` | `required review failed` |
| `REVIEW_INCONCLUSIVE` | `required review is inconclusive` |
| `REVIEW_OVERRIDE_REQUIRED` | `review override is required` |
| `INVALID_REVIEW_DECISION` | `invalid review decision` |
| `REVIEW_DECISION_STALE` | `review decision is not current` |
| `REVIEW_EXCEPTION_PROHIBITED` | `review exception is prohibited` |
| `REVIEW_DISPUTE_PROHIBITED` | `review dispute is prohibited` |
| `REVIEW_GATE_REQUIRED` | `a new review gate is required` |
| `REVIEW_REMEDIATION_REQUIRED` | `review remediation direction is required` |
| `REVIEW_DEPENDENT_CLAIMED` | `a dependent of the rejected result is already claimed` |

For task/lens-specific admission and derived readiness diagnostics append `: <task_id>: <lens>` to the constant text. For task-only failures append `: <task_id>`. For portable structure failures use the unadorned constant. Use the existing outer `invalid gate record` and `invalid claim record: <task_id>` wrappers where historical replay already wraps sub-errors, preserving the underlying `ContractError` as cause. Storage, scope, cap, checkout, effect, approval and carry-forward failures retain their existing errors.

Status:

- Preserve existing task `state`, gate-declared `eligibility`, `blocking_reasons`, retry fields and `unresolved_effects`. Do not change a stored `succeeded` result to `failed` because of review.
- For a task with a review requirement and a succeeded tip, append a derived `review_blockers` array of diagnostic strings, in declared lens order. Empty means the current gate accepts the result and there is no newer review or invalidated disposition blocking it. Omit the field for unreviewed tasks.
- Show a missing report, non-independent report, unresolved fail/inconclusive, outstanding override, stale disposition or need for an accepting/replacing gate as the corresponding diagnostic. A valid pass not yet accepted is `REVIEW_GATE_REQUIRED`, not an implicit release.
- Add ancestor review diagnostics to descendant `blocking_reasons`, preserving existing reason ordering and deduplicating the same ancestor/lens. Traverse ancestor IDs deterministically, then declared lens order.
- Preserve structural `awaiting_aggregation` and `awaiting_gate` meanings. A review blocker requiring a replacement gate must still be visible even when the previous aggregation and gate share a slot.
- `completion_possible` uses the full updated predicate.

Recovery retains the first-matching-row approach in `_multi_task_recovery.py:68–130`. Closed Run, open claim, uncertain effect and removal checks remain first. For a succeeded reviewed tip:

| Condition | `retry_eligible` | `retry_blocker` | `next_action` |
|---|---:|---|---|
| Rejected required lens, dependent already claimed | false | `review_dependent_claimed` | `reassess_or_decide` |
| Rejected required lens, attempt cap reached | false | `exhausted` | `remove_task` |
| Rejected required lens, no current exact remediation direction | false | `review_remediation_required` | `reassess_or_decide` |
| Exact remediation direction and all existing persisted retry checks pass | true | null | `retry_task` |
| Missing, non-independent or inconclusive required review | false | `review_missing` | `record_review_report` |
| Latest pass has an earlier unconfirmed failure | false | `review_override_required` | `reassess_or_decide` |
| Usable review evidence needs an accepting or replacement gate | false | `review_gate_required` | existing `publish_gate` or `publish_report_and_gate` selection |
| Accepted, current result with no pending review work | false | `not_retryable` | null |

A rejected lens is one whose latest report is an independent `fail` that no current exception or dispute settles. An independent `inconclusive` counts too when an earlier report on the same result and lens failed, or when the result has scope violations, because no gate accepts that result.

For several lenses, use any required non-pass with a usable exact remediation direction to establish a possible retry; the actual request must still identify the chosen report and decision. A missing review alone is not remediation authority. Prefer reviewing/recording a valid accepting gate over recommending a fix when the gate already lawfully accepts the unchanged result. A disposition is not itself a direction to fix it.

Use existing authority, input, dependency and assessment rows before reporting a possible remediation retry. Preserve ordinary failed/interrupted recovery and existing cancellation rules. Live Git and capability checks never become replay or recovery evidence. Recovery is guidance, not authority to dispatch automatically.

## 12. Producer and consumer inventory

Update the producer table in `core/contracts/task-first.md` with these entries and the new validation rules:

| Durable fact | Sole producer | Earlier authority / consumers |
|---|---|---|
| Task `review` | Coordinator's approved WorkOrder revision producer | Approval and task schema; frozen by first claim; consumed by gate, retry and replay |
| Original review target, verdicts, findings, verification and provenance | Reviewer; `provenance` values are stated by the host adapter in the invocation | Existing result and reviewed revision or standalone targets; supplied to the core |
| Review path, slot, immutable bytes and stored digest | `record_review_report` | Existing attempt result; consumed by review decisions, gates and remediation claims |
| Human direction, continuation exception, override or dispute | Human, recorded through `publish_multi_task_decision` | Previously stored report(s); consumed by exact gate/claim binding |
| Gate review citations | Coordinator through `record_gate` | Existing aggregation, result, reviews and decisions; consumed by claim and completion validation |
| Gate `review_seq` | Kernel in `record_gate` | Locked review inventory |
| Claim `review_seq`, validated remediation binding and retry link | Kernel in `claim_task`/`retry_task` | Locked review inventory, bound gate, predecessor result and decision |
| Review blockers and recovery guidance | Status derivation | Validated persisted authority; never consumed as authority |
| Outcome | Existing Outcome producer | Current aggregation, gate, decision set and accepted results; unchanged format |

No report producer writes a gate, no gate producer writes HumanDecisions, and no status view supplies missing authoritative input.

## 13. Compatibility and acceptance

Retain `multi_task_dag_v1` (`_multi_task_records.py:46`). Do not bump or migrate it. An old Run without review records has effective watermark zero, absent review fields, the same serialized WorkOrders, claims, results, gates and Outcome: the stored bytes of a review-free Run are unchanged. Derived status only gains keys (`records`, and `attempts` on claimed tasks); it is a view, not stored authority. Do not create an empty `reviews/` directory on paths that publish no review.

Keep old HumanDecision field behavior and all old task-first and Stage 6.5 contracts. Do not weaken existing validation to accommodate a proposed new record. Newly recognized optional fields are valid only under the conditions above.

Acceptance requires:

- **PR 1:** deterministic fake reviewer; Git and document/collection targets without Run context; eight lens contracts; strict positive and negative report validation; unchanged legacy contract behavior; identical regenerated bundle copies.
- **PR 2:** every transition case below exercised in-process and after a fresh process reload:
  - missing, failed, inconclusive and non-independent required lenses block; independent branches progress;
  - all required lenses must pass or have an exact permitted human disposition;
  - first and last task review requirements block descendants and completion respectively;
  - a later non-pass blocks all descendants prospectively, preserving existing claims;
  - fix direction alone, pending fix, interruption, failed fix and still-failing fix release nothing;
  - a new result needs new evidence; old report/decision bindings cannot transfer;
  - same-result failure-to-pass requires the human override, while pass after inconclusive alone and changed-result pass do not;
  - allowed and prohibited exceptions/disputes, restrictive findings and supersession;
  - historical acceptance remains replayable across legal remediation; rejection of a previously consumed predecessor cannot authorize remediation;
  - invalid prefixes, future references, digest changes, directory corruption, concurrent publication and closed Runs fail closed;
  - stored bytes of review-free Runs are unchanged; derived status only gains keys (`records`, `attempts`).
- **AC5:** immutable evidence, human-only scoped authority, no autonomous loop and no normative/security waiver.
- **AC11:** advisory and standalone fake reviews work without a WorkOrder, DAG, implementation authority or gate.
- No claim of real host invocation, enforced Pi read-only isolation or installed-reviewer acceptance. Those belong to Phase 4.
