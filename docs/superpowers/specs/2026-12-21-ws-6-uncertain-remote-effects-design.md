# WS-6 design: uncertain remote effects

**Status:** scope, design direction and limits, including the replay limit, approved by the owner on 2026-12-21. The owner authorized implementation in the main session. The final `kapisch-reviewer` check found no design gap; its five plan findings were fixed first (section 10). Implemented on 2026-12-21.
**Baseline:** `main` at `4a2776a` (WS-5 merged, PR #94).
**Inputs:** [WS-6 investigation](../plans/2026-12-21-ws-6-investigation.md) (findings), [product design](2026-10-25-kapisch-product-realignment-design.md) (**P**: AC6 in sections 5.5, 6.5 and 8), [WS-5 design](2026-12-18-ws-5-local-retry-design.md) (**R**), an `oracle` review (2026-12-21, "sound with changes") and a standalone `kapisch-reviewer` pass on the first draft (2026-12-21, ten findings, all accepted) with one delta pass (five more) and a final check (five, plan only). Dispositions are in section 10; no question is open. Code is under `core/kapisch_core/`.

## 1. Goal and non-goals

An attempt can report that a remote effect (push, merge, deployment, non-idempotent API write) may have happened. From then on, retry, acceptance, dependents and closure stay blocked until an authoritative observation or an explicit human authorization settles that exact effect. A failed attempt that pushed and lost the connection is no longer retried as an ordinary failure.

This is incident handling, not permission. Every claim stays `local_execution_only` (R decision h) with its meaning unchanged. A reported effect is a possible breach of that restriction. Neither an observation nor an authorization permits any attempt to perform or repeat a remote operation.

Not in scope: tasks that intend a remote effect; performing or querying remote operations in the kernel; production adapter enforcement (WS-11/12); the legacy single-task and V3 paths; tracking across Runs; a new Run format marker. As in R section 1, no expanded Run is in production use, so the format changes in place and older binaries must not operate on WS-6 Runs.

## 2. Approaches

| Approach | Trade-off | Result |
| --- | --- | --- |
| **A. Block from results, release on independent evidence** | One new record family, one optional result field, one conditional claim and Outcome field | **Chosen by the owner** |
| A'. Block, release through a coordinator gate entry (the investigation's leaning) | No new record, but later gates can omit an entry, and the coordinator would author a fact about remote state | Rejected |
| Human decision only | Smallest, but omits the authoritative-observation half of AC6 | Rejected |
| New `uncertain` result status | Uncertainty is independent of status: a succeeded attempt can carry it | Rejected |
| B. Declared remote-effect tasks | Grants external-effect permission before a real adapter can enforce it | Deferred, needs a new owner decision |

## 3. Decisions

| # | Decision | Reason |
| --- | --- | --- |
| a | The adapter's report may carry `uncertain_effects`. Absence means "none reported", never "none occurred". | Existing results keep their exact shape and meaning |
| b | All four result statuses may carry it. | A success with an unsettled effect must not be accepted; cancellation must not become a bypass |
| c | The open set is derived from stored results, never from gates, issues or the head WorkOrder. | Omission and task removal cannot release anything |
| d | Two independent releases: an adapter observation, or a HumanDecision of type `external_effect_authorization`. | AC6 |
| e | An authorization releases only when its `subject` and `scope` equal kernel-derived text naming the exact result, operation and target, and its `answer` is exactly `authorize`. | The Pi producer stores the reply verbatim and takes the type from the request, so today a "No" is stored as an authorization (`harnesses/pi/extensions/human-decisions.ts`, `recordDecision`) |
| f | No applicability record is used or needed for an authorization. | It names one immutable result, which cannot drift, and an extra applicability record would block the Outcome (condition 8) |
| g | An observation needs the adapter to declare `authoritative_effect_query` as `supported`. | P section 5.6: a capability that is not declared blocks. Without it the effect waits for a human |
| h | `occurred` and `not_occurred` both release. "Still unknown" cannot be recorded. | P requires the exact state to be known, not a particular state. The next attempt is local-only either way |
| i | A retry claim binds the releases it used, and the Outcome binds those of each final attempt. | Cold restart can replay what was consumed; the worker can see it |
| j | Superseding an authorization withdraws it only while unused. A published retry stays valid. | Same rule as R section 5, historical replay |
| k | Only the affected task, its dependents and closure are blocked. | AC6: ordinary local retries do not invoke this gate |

## 4. Records

**Result** (`tasks/<id>/results/<n>.json`, producer `record_attempt_result`, content from the adapter). Optional field:

```json
"uncertain_effects": [{"operation": "git push origin 1a2b3c:refs/heads/main", "target": "github.com/org/repo refs/heads/main"}]
```

A non-empty list of objects with exactly `operation` and `target`, both non-blank strings, with no duplicate pair. An empty list is refused. Adapter duty: `operation` identifies the exact request (commit, request ID, deployment ID), not only its kind, because a target's current state does not show which request produced it. Acknowledging an earlier attempt's result compares this field too, including its absence.

**Observation** (`tasks/<id>/observations/<n>/<k>.json`, producer `record_effect_observation`, content from the adapter): `<n>` is the attempt and `<k>` the 1-based position of the effect in its result. The kernel derives the slot, so an effect has at most one observation and slots imply no order between tasks. Exactly:

| Field | Rule |
| --- | --- |
| `run_id` | this Run |
| `result_ref`, `result_digest` | the result of a task's newest attempt; the task may be out of the head |
| `operation`, `target` | equal to one effect that result reports |
| `outcome` | `occurred` or `not_occurred` |
| `source` | non-blank: the authority queried and what identifies the operation there |
| `capabilities` | exactly `authoritative_effect_query`, `supported`, with a non-blank reason |

Recording an identical observation writes nothing; a different one for the same effect is refused. A first observation for an attempt that was already retried is refused: its effects were settled when the retry was admitted. So every stored observation is bound, by the retry claim or by the Outcome. An observation is as trustworthy as the adapter that supplies it, like a result; the coordinator transports it and never authors it.

**Authorization** (existing `decisions/<decision_id>.json`). For an effect of a stored result, the kernel derives:

- `subject`: `uncertain effect in <result_ref> sha256:<result_digest>`
- `scope`: the JSON object `{"operation": ..., "target": ...}` as `json.dumps(effect, sort_keys=True)` prints it

`multi_task_status` returns both strings so the coordinator copies them into the decision request. The question must state the operation, target and uncertainty in plain language, and say that only the reply `authorize` releases it. Any other reply is a valid decision that releases nothing; asking again needs a new `question_id`.

**Claim** (`tasks/<id>/claims/<n>.json`, producer `retry_task`). When the preceding result reports uncertain effects, the claim adds `effect_releases`: one `{ref, digest}` per effect, in the result's order, naming the observation or decision used. Otherwise the field is absent. The kernel selects the release; the caller supplies nothing.

**Outcome** (`outcome.json`). A task whose final result reports uncertain effects adds the same `effect_releases` list to its entry.

## 5. Rules

An effect is **released** when it has an observation, or a matching authorization that is not superseded. When publishing, the kernel binds the observation if there is one, otherwise the authorization with the lowest `decision_id`. An attempt is **settled** when every effect it reports is released.

| Consumer | Rule |
| --- | --- |
| `retry_task` | Refused while the attempt it follows is not settled. Checked after the expected-result check and before status and attempt limit. All WS-5 checks still apply, so a succeeded, cancelled or exhausted task stays non-retryable after release |
| `record_gate` | `eligible` is refused for a result that is not settled |
| Dependent claim or retry | Refused while a direct dependency's accepted result is not settled. This matters when an authorization is superseded after the gate |
| Outcome | Condition 4 (claims resolved) also requires every task's newest attempt to be settled, including removed tasks. Earlier attempts were settled when their retry was admitted |
| WorkOrder revision, unrelated claims and retries | Unchanged |

An open claim without a result blocks as today. A retry that reports the same effect again creates a new effect on a new result, which needs its own release.

**Replay.** Loading a Run validates from persisted records alone, and fails closed:

- Result field shape; observation shape, slot and exact binding. An observation without its result, or one on a retried attempt that the retry does not bind, is refused.
- A claim has `effect_releases` exactly when its predecessor reports effects, and each entry names by ref and digest an observation or authorization that matches that effect. Replay checks the stored binding itself. It never compares it with the release the kernel would choose today, so evidence that arrives later cannot invalidate a claim.
- **Superseded before the claim.** The decisions known to precede a claim are those bound by its own or an earlier WorkOrder revision, those listed in gate completions up to its gate (both existing rules), and those named in `effect_releases` of this claim and the task's earlier claims. None of them, directly or transitively, may supersede the claim's own approval or an authorization the claim binds. Each direct dependency's accepted result must still have a release for every effect once those superseded decisions are excluded. A later supersession never invalidates the claim.
- **Gate entries.** A stored `eligible` entry has a release for every effect. If the gate declares completion, only decisions in its `decision_set` count, excluding those that set supersedes. That set must also contain every authorization bound by a claim its report accounts for.

**Replay limit (accepted by the owner; section 10).** Decisions carry no publication order, and replay uses only the sources listed above. It does not combine other tasks' claims, other gates or later completions to work out when a decision must have appeared, so it can accept a hand-edited history that the kernel would have refused to publish. Publication enforces the order under the Run lock, so the kernel itself cannot write such a history. As for a claim's own approval today, supersession is checked where gates are read (status, claims, results, reports, gates, Outcome), not by the history-only reads (`validate_run`, revision and observation publication).

## 6. Status and recovery

Each task in `multi_task_status` adds `unresolved_effects`: for the newest attempt, a list of `{operation, target, subject, scope}`, empty when there are none.

The recovery view adds one row after `open_claim` and before `removed`: blocker `uncertain_effect`, next action `resolve_effect`. It comes first because removal, success, cancellation and exhaustion do not settle an effect. `retry_task` still admits exactly the tasks the view marks eligible, subject to live preflight.

An authorization is a new decision, so a completion gate must list it in `decision_set` (existing condition 7).

## 7. Limits accepted by the owner

1. An authorization lets local work continue. It never lets Kapisch repeat the remote operation.
2. An adapter that stays silent about an effect is not caught.
3. The same work under a new task ID is not detected. The coordinator must not add a task that repeats an unsettled operation.
4. AC6 is shown with deterministic adapters only. Real harness proof is WS-11/12. No production adapter declares `authoritative_effect_query` today, so real effects would wait for a human.

## 8. Acceptance

Deterministic adapters; every positive scenario ends with a fresh-process check of `multi_task_status` and, when closed, `validate_outcome`.

| # | Scenario |
| --- | --- |
| F1 | A failed attempt reports an uncertain push: retry refused with no write; `not_occurred` recorded; retry admitted and bound to it; the Run closes |
| F2 | Same with `occurred`, and with a human authorization |
| F3 | Reply `No`, `Authorize`, `authorize ` or `Approved`; another decision type; subject or scope of another result, operation or target: none releases |
| F4 | Two effects, one released: still blocked. Both released, one each way: admitted, bindings in order |
| F5 | Succeeded with an effect: gate `eligible` refused, dependent blocked, closure blocked, then released and closed |
| F6 | Cancelled, exhausted and removed tasks with an effect: `uncertain_effect` shown; removal under a new approval does not allow the Outcome; release does |
| F7 | A later gate that omits issues and mentions nothing: still blocked |
| F8 | Authorization superseded before use: retry refused. After the retry is published: Run loads and closes. After a gate accepted the success: dependent and Outcome refused until a new release |
| F9 | Observation refusals: undeclared capability, unknown result, wrong digest, effect not reported, unknown outcome, second different observation, an attempt already retried, closed Run. Identical repeat writes nothing |
| F10 | Malformed history: missing, extra, reordered or wrong-digest `effect_releases`; release superseded before the claim (by a WorkOrder, a completion, or the other release of the same claim); dependency release superseded before the claim; completion gate whose set omits or supersedes the only authorization; observation in a wrong slot, without a result, or unbound on a retried attempt; empty or malformed `uncertain_effects`; tampered observation after closure |
| F11 | Unrelated task retried while another has an unsettled effect. A result without the field has exactly the WS-5 bytes |
| F12 | Late acknowledgement of an earlier attempt with the field equal, different or missing |
| F13 | After a retry binds an authorization, a second one with a lower ID is recorded: the claim stays valid and the Run closes |
| F14 | A claim with no result still blocks retry and closure: silence is not a report of no effect |

## 9. Not verified

This section is as written before implementation. No test was run for this design. The investigation's probes were confirmed against source but not run again.

## 10. Reviews

| Finding | Disposition |
| --- | --- |
| WS6-01, WS6-02, WS6-03 (replay accepted impossible supersession orders) | Accepted: the "superseded before the claim" and "gate entries" rules in section 5 |
| WS6-04 (Run-wide observation numbers allowed a circular history) | Accepted, by design change: slots are per attempt and effect, so they imply no order |
| WS6-06 (an observation could survive closure unbound) | Accepted, by design change: only the newest attempt can be observed, so every observation is bound |
| WS6-10 (replay might reselect a release) | Accepted: stated in section 5, and F13 |
| WS6-05, WS6-07, WS6-08, WS6-09 (plan) | Accepted: see the plan |
| WS6-13, WS6-14, WS6-15 (delta pass, plan and test wording) | Accepted: see the plan |
| Residual WS6-01 (supersession is not checked by `validate_run`) | Not taken: the claim's own approval has the same split today (contract, "Attempt chains"), and every retry, gate, dependent and Outcome path reads the full snapshot |
| WS6-16 to WS6-20 (final check: no P0 or P1; test coverage and plan wording) | Accepted: see the plan. No design change |
| WS6-11, WS6-12 (delta pass, P1: replay ignores order implied by other tasks' claims, other gates and later completions) | Accepted as the replay limit in section 5 (owner, 2026-12-21). The facts are confirmed; no rule is added |
| PR #96 review: gates and dependent claims do not name the release they relied on, so replay accepts either one after its observation is deleted outside the kernel and a different one is recorded in its place | Accepted, no rule added ([reply on PR #96](https://github.com/twKrash/kapisch/pull/96#issuecomment-7966915441)). Replay checks these against any valid release (section 5); it does not prove which evidence was used at the time. The limit does not cover the releases a retry claim binds for its own preceding attempt, or those the Outcome binds: both are bound by ref and digest |

**Why the limit is accepted.** Run records are not edited by hand: a user who wants a change tells the agent, which records it through the kernel (owner, 2026-12-21). Live admission refuses both cases, so they need record files written past the kernel. Decisions and observations are unsigned, so anyone who can write those files can write a valid-looking authorization directly, and no ordering rule would notice. `core/contracts/task-first.md` already says of its decision checks that they are "not a security boundary against arbitrary local filesystem corruption or a subject able to modify authoritative artifacts". Closing the two cases needs a Run-wide ordering calculation over claims, gates, lagging reports and completions, which is more logic than the rest of WS-6 replay and adds ways to refuse a legitimate Run.
