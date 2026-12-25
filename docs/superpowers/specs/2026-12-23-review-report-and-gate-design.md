# Portable ReviewReport and optional review gate (WS-3.1 remainder + WS-3)

Status: **APPROVED by the owner** (2026-12-23): one design for both workstreams,
shipped as two PRs; approach A. Items marked *(proposed)* were approved with it.

## Intent

A review result that the portable core can store and validate by itself, so a
dependent task can be held until its required lenses pass. A review is evidence.
It is never human approval.

Governing text: product spec §5.4, §5.14, AC5, AC11; execution-order amendment,
Phase 2. Those govern where this document is silent.

## Goals

- An immutable ReviewReport for code and non-code targets.
- An optional per-task review requirement in expanded WorkOrders.
- Everything the gate decided is rebuilt from persisted records after a restart.

## Non-goals and anti-goals

- No automatic review/fix loop, no approval subsystem, no lens engine.
- No gate for advisory or standalone review (AC11). No gate on the single-task path.
- No real host reviewer invocation (Phase 4). AC5 uses a deterministic fake.
- No Pi, Claude, Codex or session identifiers in core records.
- No change to the meaning of stored data. The Stage 6.5 records in
  `core/kapisch_core/review.py` are public exports and stay as they are.

## Approaches

| | Approach | Trade-off |
| --- | --- | --- |
| **A, chosen** | The coordinator's existing gate record cites review reports | Reuses immutable publication, gate replay and Outcome. A pass counts only once a gate records it. |
| B | Separate review history, evaluated at each transition | Reviews take effect alone; needs new ordering and replay rules. |
| C | New Run format with review-aware records | Strongest isolation of old data; far the largest change. |

## PR 1: ReviewReport contract (WS-3.1)

A new module beside `review.py`, with a closed, versioned shape (`review_report/1`)
and one validator, usable with no Run.

| Field | Content |
| --- | --- |
| `target` | One of: `attempt` (`task_id`, result ref and digest, plus reviewed revision for Git work); `revision` (base, head, working-tree digest); `artifacts` (each ref, version, digest, plus governing sources). Documents need no Git state. |
| `lenses` | Per lens: identifier, verdict `pass` / `fail` / `inconclusive`, criteria, evidence. These are the original verdict. |
| `findings` | ID, lens, severity P0–P3, `blocking`, confidence, location, trigger, impact, evidence, required fix, required regression coverage, `restriction` (none / normative / security). |
| report text | unresolved issues, recommendation, escalation, verification done and omitted, limitations. |
| `provenance` | Reviewer role, whether its context was independent, and whether read-only access was `enforced`, `instructed` or `unavailable`. |

Rules:

- Lens identifiers are a closed set of eight: `intent_requirements`,
  `research_documentation`, `architecture_contracts`, `decision_readiness`,
  `code_quality`, `security_privacy`, `testing_verification`,
  `operations_deployment`. Risk and analytical methods are methods, not lenses.
- PR 1 writes each lens's evaluation criteria and expected evidence (spec §5.4
  item 3) and tells the reviewer how to report them. The existing risk lens names
  in `core/contracts/policy/risk.md` are kept and mapped under the eight; a
  WorkOrder requires only the eight.
- A report that satisfies a gate must come from an independent context.
- P0 and P1 are always `blocking`; P3 never is; the reviewer sets it for P2.
- A lens cannot be `pass` while it has a blocking finding.
- *(proposed)* Provenance is recorded but the gate does not require `enforced`
  read-only access, because Pi cannot provide it.
- Encoding and digests follow the task-first records (stored bytes), not
  `bundle.canonical_json`.

Also: document the contract, and reword `core/contracts/policy/review.md`
"Authoritative approval or readiness" so it applies only to the legacy integrated
workflow; task-first reports are evidence only. Regenerate all bundle copies.

*(proposed)* The proposal's "No Kernel change" for WS-3.1 limits how methods are
executed; it does not forbid a portable data contract in the core.

## PR 2: the gate (WS-3)

Expanded Runs only.

**Requirement.** A task may carry
`"review": {"lenses": [...], "exceptions": "none" | "blocking_p2"}`.
Absent means today's behaviour; nothing is inserted into stored bytes. The
single-task path rejects a WorkOrder carrying the field instead of ignoring it.
Claimed tasks already freeze their approval-relevant fields, so the requirement
judged on replay is the one the claim bound.

**Publication.** `record_review_report` writes `reviews/<n>.json`, contiguous from
1, under the Run lock. The reviewer owns the content; the core is the only writer.
The target must be `attempt` and name a stored result exactly. Closed Runs refuse it.

**Gate record.** A task entry that is `eligible` and has a requirement cites, per
required lens, the report ref and digest, and the gate stores `review_seq`, the
number of reports that existed. The cited report must be the latest one up to
`review_seq` covering that result and lens, and must be `pass` or covered by a
valid exception. A retry produces a new result, so older reports stop applying.

**Override** (owner decision). For an unchanged result, a later `pass` replaces an
earlier `fail` only with a HumanDecision `review_override` naming both reports and
giving the reason; the gate entry cites it. The human asks the agent to re-review,
typically with the context the reviewer lacked, and confirms the new pass. The
agent never does this on its own. A `pass` after `inconclusive`, or on a changed
result, needs no decision. Both reports stay as written.

**Later reports** (owner decision). A newer non-pass for an accepted result
blocks new claims of all its descendants, and completion, until a new gate. Claims
already made stay valid.

**Dropped dependency** (owner decision). A WorkOrder revision that removes a
task with a review requirement from another task's dependency chain needs a new
approval, so the edge to a rejected task cannot be dropped silently.

**Claim watermark.** A claim in a Run with reviews also stores `review_seq`, so
replay can prove that no report existing at claim time blocked it (the
cold-restart rule). Claims without reviews are unchanged.

**Completion.** Completion already needs every task `eligible`, so a required lens
on the last task blocks Outcome too. Outcome binds the gate, which binds the
reports; its format does not change.

**Fixing a rejected task** *(proposed)*. Today only `failed` and `interrupted`
results can be retried. Add one case: a `succeeded` result with a non-pass on a
required lens may be retried when the claim binds that report and a HumanDecision
`review_remediation` naming it exactly. Same three-attempt limit and baseline.
Refused if a dependent is already claimed. The decision releases nothing; the new
result needs its own passing report. An interrupted fix uses the existing retry.
(Owner decision.) The existing retry rules hold: a clean checkout at the
original commit. The adapter may re-apply the rejected work there, so the new
result and its review cover original plus fix. If HEAD has moved, the retry is
refused and the way forward is a new approval. The rule may change later: fix
claims are identifiable by their report binding, so a new baseline rule can be
added for them without reinterpreting stored claims.
Rejected alternative: a separate corrective task, which would mean rewiring every
dependent.

**Exception** *(proposed)*. A HumanDecision `review_exception` names one report
(ref and digest), the lens and the finding IDs, bound the same exact way as
external-effect authorization. The gate entry cites it. It is valid only if the
task allows `blocking_p2` and it covers every blocking finding of that lens, all
of them P2 with `restriction: none`. P0, P1, restricted findings, `inconclusive`
and a missing report cannot be excepted. The report is never changed.

**Disputed finding** (owner decision, last resort). A HumanDecision
`review_dispute` names one report, the lens and specific finding IDs as reviewer
errors, with a written reason. The gate entry cites it, and a disputed finding no
longer blocks. It needs no task permission. It never applies to P0 or to a finding
with a `security` or `normative` restriction, and the agent cannot use it on its
own. It does not cover `inconclusive` or a missing report. The report is never
changed.

**Also update:** status and recovery reasons, store directory inventory, the
producer table in `core/contracts/task-first.md`, and the tracker.

## Testing

PR 1: Git and document targets, malformed and unknown fields, inconsistent
verdicts, standalone use without a Run.

PR 2, each also after a restart from disk: failed lens blocks dependents and
completion; independent tasks progress; fix direction alone releases nothing;
interrupted and still-failing fixes stay blocked; stale report after retry or
supersession; newer non-pass; permitted and prohibited exceptions, overrides and
disputes; WorkOrders and
Runs without `review` behave byte-identically.

## Left to the builder

Module layout, function and error names, exact field spelling, and whether the
result record already pins the content of Git work (if it does, the report need not
repeat the revision).
