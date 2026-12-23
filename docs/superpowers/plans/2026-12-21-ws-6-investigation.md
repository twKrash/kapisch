# WS-6 investigation: ambiguous external effects and explicit authorization boundaries

**Status:** findings and open questions only. This is not a design and authorizes no runtime work.
**Baseline:** `main` at `4a2776a` (WS-5 merged in PR #94, `80345b5`). Tracker row: WS-6, depends on WS-2 (merged).
**Verification:** source and spec reading, plus throwaway probes run against the public `multi_task` API with the tracked test fixtures. The probes are not tracked tests. Results marked *probed* were observed; everything else is read from source. No independent review has been run.

References: **P** = [product design](../specs/2026-10-25-kapisch-product-realignment-design.md); **V2** = [WS-4 v2 design](../specs/2026-12-03-ws-4-multi-task-design-v2.md); **R** = [WS-5 design](../specs/2026-12-18-ws-5-local-retry-design.md); **C** = `core/contracts/task-first.md`. Code paths are under `core/kapisch_core/`.

**Governing requirement:** AC6 (P §5.5, §6.5, §8 item 6). After an ambiguous remote effect (push, merge, deployment, non-idempotent API write), retry stays blocked until an authoritative query establishes the exact outcome or a human records explicit scoped authorization. A missing agent result is not proof that the effect did not occur. Ordinary local retries do not invoke this gate. The proposal (§5, "Failure and retry") adds that an observation must be tied to the requested operation and target, and that if the adapter cannot query reliably the action stays blocked for a human.

## 1. What already exists

- **Local-only boundary.** Every claim must carry an adapter declaration `local_execution_only`, checked at admission (`_multi_task_execution.py`, `_preflight`) and on every read (`_multi_task_attempts.py:158`). An adapter that cannot declare it is refused (*probed*). It is an assertion; WS-5 does not enforce it (R decision h). So a task whose purpose is a remote effect cannot be claimed honestly today.
- **Missing results already block.** A claim without a result blocks retry and the Outcome.
- **Decision type.** `external_effect_authorization` is an accepted HumanDecision type (`_task_decisions.py:99`), and the Pi decision producer can capture it. Nothing consumes it. It cannot authorize a WorkOrder (*probed*), which is correct.
- **Precedent for assessments.** WS-5 `carry_forward` gate entries bind an exact result and head WorkOrder, live in an immutable gate, and are replayed on restart. No separate record type was needed.
- **Legacy V3 is separate.** `side-effect-permission` is refused there because no request producer exists (`_gate_approval.py:340,419`), and `policy.py` rejects external-write effects. WS-6 does not need to change it.

## 2. Gaps

1. **An ambiguous effect is retried as an ordinary failure.** An attempt that ended `failed` with the reason "git push sent, connection lost; remote state unknown" is shown as `retry_eligible: true`, and `retry_task` admits it (*probed*). The uncertainty exists only as free text in `reason`.
2. **The adapter cannot report uncertainty.** A report has exactly `status`, `worker_invoked` and `reason`; an extra field is refused (*probed*).
3. **A gate issue blocks but does not hold.** An open issue naming the task blocks retry. The next gate can omit the issue with no evidence or decision, and the retry is then admitted (*probed*). Issues are coordinator judgments, so they cannot satisfy AC6 alone.
4. **The Run can close over an unresolved effect.** After a new approval removes the affected task, the Outcome publishes without mentioning the uncertainty (*probed*).
5. **The effect can be repeated under another task ID.** A revision under the same approval can add a task with the same scope, and it is admitted at once (*probed*). The kernel cannot detect that two scopes mean the same effect.
6. **Authorization has no usable binding.** The decision's `subject` and `scope` are free text and name no attempt, operation or target. Publishing an applicability record for it also blocks the Outcome, because the record is newer than the head WorkOrder's (*probed*), and such a decision can never be bound to a WorkOrder revision. The WS-2 applicability path therefore cannot be reused unchanged.
7. **A later observation has no home.** Evidence is hashed once, when the result is recorded. A file added later to the attempt's output directory is ignored, and a file elsewhere under the task is refused as an unexpected entry (*probed*). An authoritative query normally happens after the result, so its record needs a named producer and slot.

## 3. The main scope question

| Option | Meaning | Assessment |
| --- | --- | --- |
| A. Block and resolve | Claims stay local-only. An attempt can report that a remote effect may have happened; retry and closure stay blocked until it is resolved. | Covers AC6 as written with small additions to existing records. Kapisch still never performs or permits a remote effect. |
| B. Declared remote tasks | A WorkOrder task declares an operation and target, intent is persisted before the call, and claims may be non-local. | Needed to run pushes or deployments as tasks. Grants external-effect permission, and cannot be shown safe without real adapters (WS-11/12). |
| C. Guidance only | Tell coordinators to open a gate issue. | Fails AC6: see gaps 1 and 3. |

**Recommendation: A.** It has one consequence the owner must accept. A retry must also declare `local_execution_only`, so a human authorization would permit *continuing the local work* despite the uncertainty. It would not permit the retried attempt to repeat the push or deployment; a human or the host does that outside the Run. Option B can be added later without changing A's blocking rule.

## 4. Questions for the design

**Owner decision** (it changes external-effect permissions, which P §9 reserves for the owner):

- Is option A the WS-6 scope, with remote-effect tasks deferred until real adapters exist?

**Delegated engineering choices**, with the current leaning:

| Question | Leaning |
| --- | --- |
| How is uncertainty reported? | An optional structured field in the adapter's report naming operation and target. Absence means none is reported, so stored results stay valid and local retries are untouched. |
| Where is the resolution stored? | A gate task entry modelled on `carry_forward`, bound to the exact result. It must persist or be re-derived across later gates, so that omission never releases the block (gap 3). |
| What resolves it? | An observation (`occurred` or `not_occurred`, for the same operation and target) or a HumanDecision of type `external_effect_authorization`. "Still unknown" does not resolve it. |
| Who produces the observation, and where? | Open. Either a new Run-local evidence slot written by the adapter, or a HumanDecision that cites an external artifact. The second needs no new record but always needs a human. |
| How is a decision bound to the effect? | By exact result reference and digest plus operation and target, not by free-text scope. Superseding the decision must withdraw a release that has not been used. |
| Does `occurred` allow a retry? | Open. P allows it once the exact state is known, but a worker that repeats the effect would duplicate it. The claim should at least bind the resolution so the worker can see it. |
| Which statuses can carry uncertainty? | All four. A `succeeded` result with an unresolved effect should not become `eligible`. |
| Does removing the task clear it? | No. The Outcome should stay blocked until it is resolved (gap 4). |
| Can the kernel stop a twin task? | Not semantically (gap 5). Blocking the whole Run would also stop unrelated local retries, which AC6 excludes. Leave it as an explicit coordinator duty, or block only tasks first introduced after the unresolved result. |

## 5. What WS-6 requires

1. An attempt can report an uncertain remote effect as validated data, not prose.
2. Retry, eligibility and the Outcome stay blocked while it is unresolved, after restart, across later gates and after task removal.
3. Release needs an observation or a human authorization bound to that exact attempt, operation and target. Silence, a missing result, a coordinator statement or an unrelated approval never releases it.
4. Results that report no uncertain effect behave exactly as in WS-5.
5. The recovery view names the blocker and the next action from persisted records.
6. Every new field has one producer, and existing stored Runs keep their meaning.
7. Deterministic-adapter tests cover stale, mismatched, superseded, omitted and crash-boundary cases.

It does not require performing or querying remote operations in the kernel, a side-effect request producer for legacy V3, cross-Run tracking, or production adapter enforcement (WS-11/12). Limit to state in the design: the kernel trusts the adapter to report uncertainty, so an adapter that stays silent is not caught.

## 6. Next step

The owner answers the scope question in section 4. The WS-6 design is then written as plain docs and needs owner approval before any runtime work. Per the repository `AGENTS.md`, Kapisch must not be used to plan or implement Kapisch work; the standalone `kapisch-reviewer` may review the design.
