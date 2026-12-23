# WS-6 Uncertain Remote Effects Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Block retry, acceptance, dependents and closure after an attempt reports an uncertain remote effect, until an authoritative observation or an exact human authorization releases it.

**Architecture:** One new low-level module, `_multi_task_effects.py`, owns effect shapes, release matching and replay of release bindings. One new producer module, `_multi_task_observation.py`, publishes observations. Existing admission, gate, Outcome and recovery code ask one helper, `open_effects`, whether a result is settled.

**Tech Stack:** Python 3.14, standard library, `unittest`.

**Spec:** [WS-6 design](../specs/2026-12-21-ws-6-uncertain-remote-effects-design.md). Section numbers below refer to it.

**Status:** implemented in the main session on 2026-12-21, after the five findings of the final `kapisch-reviewer` check were fixed here. Delivered as one commit and one PR, not one commit per task.

## Global Constraints

- Do not use Kapisch to plan or implement this work. `kapisch-reviewer` may review it, standalone and read-only.
- Every claim stays `local_execution_only`. Nothing here permits or performs a remote operation.
- No new dependency, format marker, retry parameter, WorkOrder field or gate field. No change to the legacy single-task path, V3 or the Pi extension.
- A result without `uncertain_effects` keeps its exact WS-5 bytes and behavior, and runs no release matching.
- Publish only through `publish` under `open_for_write`. Loading fails closed with `ContractError`.
- Public string constants of modules listed in the contract block must equal the `diagnostics` JSON in `core/contracts/task-first.md`; prefix non-diagnostic constants with `_`. Each task updates that JSON for the constants it adds.
- Module review trigger is about 350 lines, justification needed above about 500. `_multi_task_snapshot.py` (473) and `_multi_task_attempts.py` (456) take only the small edits named here.
- **Tasks 1 to 4 are one unit.** A Run written between them can hold a history that a later task refuses. Ship them in one PR, use only disposable test roots until Task 4 passes, and never continue a Run written by a partial build.
- Convert every caller-supplied record with `owned_json_outcome` before taking the lock, raise its failure inside `open_for_write`, and validate and publish only that copy.
- Work on a new branch from `main`. Leave the untracked WS-4 plan alone.

Focused tests: `PYTHONPATH=core python -m unittest discover -s tests/core -p 'test_multi_task_effect*.py' -v`
Core suite: `PYTHONPATH=core python -m unittest discover -s tests/core`

## Review Focus

1. A human replies `Authorize` or `authorize ` instead of `authorize`: refused, and the effect stays listed with its request text (Task 2).
2. The same push is reported again by the retry: the earlier release does not cover the new result (Task 3).
3. An operation containing quotes, a newline or non-ASCII text: the derived `scope` still matches after a JSON round trip (Task 2).
4. An observation arrives after the task was removed from the head: accepted, and it unblocks closure (Task 4).
5. Two coordinators record different observations for one effect at once: one wins, the other gets a stable refusal (Task 2).

## File Structure

| File | Change |
| --- | --- |
| `core/kapisch_core/_multi_task_effects.py` | Create: shapes, authorization text, release matching, replay of bindings |
| `core/kapisch_core/_multi_task_observation.py` | Create: `record_effect_observation` |
| `core/kapisch_core/_multi_task_attempts.py` | Optional result and claim fields |
| `core/kapisch_core/_multi_task_store.py` | Load `tasks/<id>/observations/<n>/<k>.json` into `Attempt.observations` |
| `core/kapisch_core/_multi_task_records.py` | Validate observations and releases on load |
| `core/kapisch_core/_multi_task_execution.py` | Report field, acknowledgement, retry refusal, claim binding |
| `core/kapisch_core/_multi_task_status.py` | `open_effects`; dependency and closure rules |
| `core/kapisch_core/_multi_task_snapshot.py` | Replay: supersession known at the claim or the completion; eligible entry has evidence |
| `core/kapisch_core/_multi_task_supersession.py` | Create: the lineage and completion helpers of `_multi_task_snapshot.py`, moved unchanged, plus the two new historical rules. The snapshot module would otherwise pass 500 lines |
| `core/kapisch_core/_multi_task_recovery.py`, `_multi_task_view.py` | New row; `unresolved_effects` |
| `core/kapisch_core/_multi_task_gate.py`, `_multi_task_outcome.py` | Refuse unsettled `eligible`; bind releases |
| `core/kapisch_core/multi_task.py` | Export `record_effect_observation` |
| `core/contracts/task-first.md` | Prose and the machine-checkable block |
| `tests/core/effect_fixtures.py`, `test_multi_task_effects.py`, `test_multi_task_effect_replay.py`, `test_multi_task_effect_scenario.py` | Create |
| `tests/core/test_package.py`, `test_import_layers.py`, `test_multi_task_snapshot_units.py`, `test_multi_task_attempts.py`, `test_multi_task_serialization_lock.py` | Contract entries, layer entries, changed helper and its mock, new producer |

---

### Task 1: Report an uncertain effect

**Files:**
- Create: `core/kapisch_core/_multi_task_effects.py`, `tests/core/effect_fixtures.py`, `tests/core/test_multi_task_effects.py`
- Modify: `core/kapisch_core/_multi_task_attempts.py` (`valid_report`, `_valid_result`), `core/kapisch_core/_multi_task_execution.py` (`_checked_report`, `_acknowledge`), `tests/core/test_import_layers.py`, `tests/core/test_package.py`, `core/contracts/task-first.md`

**Interfaces:**
- Produces: `valid_effects(value: Any) -> bool`; `reported_effects(result: Stored | None) -> list[dict[str, str]]` (`[]` for no result or no field). `_multi_task_effects` sits directly after `_multi_task_store` in `LAYERS` and may import only the store, `_task_artifacts`, `_task_decisions` and `_protocol_formats`.
- Produces for tests, in `effect_fixtures.py`:

```python
PUSH = {"operation": "git push origin 1a2b3c:refs/heads/main", "target": "origin refs/heads/main"}
DEPLOY = {"operation": "deploy release 42", "target": "production"}

class EffectCase(RecoveryBase):  # from test_multi_task_recovery
    """Independent tasks A, B, C and E, and D (depends on A); none is claimed."""
    def report(self, task_id="A", status="failed", effects=(PUSH,)) -> Any: ...  # claim, then finish with uncertain_effects
```

- [ ] **Step 1: Write the failing tests** in `test_multi_task_effects.py`

```python
def test_every_status_may_report_effects(self):
    for task_id, status in zip("ABCE", ("succeeded", "failed", "interrupted", "cancelled")):
        with self.subTest(status=status):
            result = self.report(task_id, status, [PUSH, DEPLOY])
            self.assertEqual(result.record["uncertain_effects"], [PUSH, DEPLOY])

def test_a_malformed_effect_list_is_refused(self):
    self.claim("A")
    for bad in ([], None, {}, "push", [PUSH, PUSH], [{"operation": "x"}],
                [{**PUSH, "extra": "x"}], [{**PUSH, "target": " "}], [{**PUSH, "operation": 1}]):
        with self.subTest(bad=bad), self.assertRaisesRegex(ContractError, "^invalid attempt report$"):
            self.finish("A", "failed", uncertain_effects=bad)

def test_a_result_without_the_field_keeps_the_ws5_bytes(self):
    claim = self.claim("A")
    result = self.finish("A", "failed")
    expected = {
        "run_id": self.run_id, "task_id": "A", "attempt_seq": 1,
        "attempt_id": claim.record["attempt_id"], "claim_ref": claim.ref, "claim_digest": claim.digest,
        "status": "failed", "worker_invoked": True, "reason": "fixture",
        "evidence": [], "scope_violations": [],
    }
    self.assertEqual((self.run_dir / "tasks/A/results/1.json").read_bytes(),
                     (json.dumps(expected, sort_keys=True, separators=(",", ":")) + "\n").encode())
```

Also: `test_restart_refuses_a_stored_malformed_effect_list` (rewrite `results/1.json` with `[]`; `multi_task_status` raises `invalid result record: A`), and `test_acknowledging_an_earlier_result_compares_the_effects`. The second builds two attempts through the WS-5 retry path with no effect on attempt 1, then re-reports attempt 1 with `[PUSH]` and expects `report conflicts with the recorded result`. Task 3 adds the direction where attempt 1 has the effect.

- [ ] **Step 2: Run the focused tests.** Expected: FAIL, `invalid attempt report` for the valid lists.
- [ ] **Step 3: Implement.** `valid_report` accepts an absent field or one that passes `valid_effects`. `_valid_result` and `_checked_report` allow exactly one optional key, `uncertain_effects`. `_acknowledge` compares every report field present in the stored result, so presence and absence both count.
- [ ] **Step 4: Update the contract** result paragraph, `LAYERS`, and the `modules` map in `test_package.py` (label `effects`). Run the focused tests, then the core suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat(core): record uncertain remote effects on attempt results`

### Task 2: Observations, authorizations and release matching

**Files:**
- Create: `core/kapisch_core/_multi_task_observation.py`
- Modify: `_multi_task_effects.py`, `_multi_task_store.py` (`_TASK_SUBDIRECTORIES`, `Attempt`, `load_tasks`), `_multi_task_records.py` (`load_history`), `multi_task.py`, the contract, `test_package.py`, `test_import_layers.py`, `test_multi_task_serialization_lock.py`
- Test: `tests/core/test_multi_task_effects.py`

**Interfaces:**
- Consumes: `reported_effects`, `valid_effects`.
- Produces: `Attempt.observations: tuple[Stored, ...] = ()`, in effect order. `load_tasks` lists `observations/` (only directories named `1` to the number of results are accepted) and loads each with `load_numbered(..., sparse=True)`.
- Produces in `_multi_task_effects.py`:

```python
INVALID_OBSERVATION = "invalid effect observation record"
UNKNOWN_EFFECT = "observation does not name a reported uncertain effect"
QUERY_UNSUPPORTED = "adapter does not declare authoritative_effect_query"
ALREADY_RETRIED = "observation names an attempt that was already retried"

def authorization_request(result: Stored, effect: dict[str, str]) -> dict[str, str]   # {"subject", "scope"}, spec section 4
def releases(attempt: Attempt, decisions: dict[str, _DecisionRecord],
             superseded: Collection[str]) -> list[dict[str, str] | None]   # {"ref", "digest"} per effect, in order; None if unreleased
def check_observation_shape(run: RunPaths, record: dict[str, Any]) -> None   # fields and types, before the lookup
def observed_position(attempt: Attempt, record: dict[str, Any]) -> int   # effect and capability; returns k
def validate_observations(run: RunPaths, tasks: dict[str, TaskRecords]) -> None   # each valid and in slot k
```

- Produces: `record_effect_observation(state_root, run_ref, observation, *, source_root) -> Stored`.
- Produces for tests: `EffectCase.observe(result, effect=PUSH, outcome="not_occurred", **over)` and `EffectCase.authorize(result, effect=PUSH, decision_id="auth1", **over)`. `authorize` uses `authorization_request`, type `external_effect_authorization`, answer `authorize` and `governing_inputs=[]`.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_authorization_text_is_exact(self):
    result = self.report()
    self.assertEqual(authorization_request(result, PUSH), {
        "subject": f"uncertain effect in {result.ref} sha256:{result.digest}",
        "scope": json.dumps(PUSH, sort_keys=True),
    })

def test_only_the_exact_reply_and_binding_release(self):
    result = self.report()
    other = {"subject": "implement the plan", "scope": json.dumps(DEPLOY, sort_keys=True),
             "decision_type": "approval"}
    cases = [{"answer": a} for a in ("No", "Authorize", "authorize ", "Approved")]
    cases += [{key: value} for key, value in other.items()]
    for number, over in enumerate(cases):
        with self.subTest(over=over):
            self.authorize(result, decision_id=f"n{number}", **over)
            self.assertIsNone(self.release(result))
    good = self.authorize(result, decision_id="good")
    self.assertEqual(self.release(result), {"ref": good.ref, "digest": good.digest})
```

`release(result, effect=PUSH)` is a test helper: it finds the attempt with that result in `load_history(open_run(...))` and returns its `releases` entry for the effect, with the superseded set from `_validate_supersession_graph`. Further tests:

| Test | Assertion |
| --- | --- |
| `test_each_part_of_the_binding_must_match` | Against A's `PUSH`: same target with another operation, same operation with another target, and the authorization text of B's real result reporting the identical `PUSH`: none releases A |
| `test_an_observation_releases_for_both_outcomes` | `occurred` and `not_occurred` each return the observation binding |
| `test_an_observation_wins_over_an_authorization` | Both present: the observation binding |
| `test_the_lowest_decision_id_wins` | `auth1` and `auth2`: `auth1`; after a decision supersedes `auth1`: `auth2` |
| `test_unusual_text_round_trips` | Operation `'say "hi"\nпривіт'`: authorization releases it |
| `test_observation_refusals_write_nothing` | Present `capabilities` that is `{}`, `unsupported` or has a blank reason: `QUERY_UNSUPPORTED`. Extra capability, each required field missing in turn (including `result_ref`, `result_digest` and `capabilities`), extra field, blank `source`, outcome `unknown`, other `run_id`: `INVALID_OBSERVATION`. Unknown result ref, wrong digest, unreported effect: `UNKNOWN_EFFECT`. `self.files()` unchanged each time |
| `test_an_identical_observation_writes_nothing` | Same call twice: same ref, one file |
| `test_a_different_observation_for_the_effect_is_refused` | `record already exists with different bytes`, also when two threads race with different outcomes (exactly one stored) |
| `test_a_closed_run_refuses_an_observation` | `Run is closed by an Outcome` |
| `test_restart_refuses_malformed_observations` | Observation moved to another effect's slot, to slot 9, or under an attempt with no result; edited `target`; edited `result_digest`: `multi_task_status` raises |
| In `test_multi_task_serialization_lock.py`: the new producer | The existing cases for other producers: reentrant serialization, caller mutation, overridden equality, failed serialization, and a closed Run refused first |

- [ ] **Step 2: Run the focused tests.** Expected: FAIL, missing names.
- [ ] **Step 3: Implement.** Match a decision on type, `answer == "authorize"`, `subject` and `scope`, using exact string equality. In the producer, in this order: own the input; take the lock (a closed Run is refused here); load the history; check the field set and basic types (`INVALID_OBSERVATION`); find the attempt by result ref and digest across all tasks (`UNKNOWN_EFFECT` if none); get `k` from `observed_position` (effect, then capability); refuse with `ALREADY_RETRIED` if the attempt is not the newest and slot `k` is empty, then `publish`, which already handles identical and different bytes.
- [ ] **Step 4: Update the contract** (records table, machine block entry `"tasks/<task_id>/observations/<n>/<k>.json": "record_effect_observation"`, authorization text), `multi_task.__all__` and `LAYERS` (`_multi_task_observation` after `_multi_task_records`). Run the focused tests and the core suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat(core): publish effect observations and match releases`

### Task 3: Block retry, bind the release, show it in recovery

**Files:**
- Modify: `_multi_task_effects.py`, `_multi_task_attempts.py` (`_valid_claim`), `_multi_task_records.py` (`load_history`), `_multi_task_status.py`, `_multi_task_execution.py` (`_prior_attempt`, `_claim_record`), `_multi_task_snapshot.py` (`_established_supersedes_claim`, `_check_claim_gates`), `_multi_task_recovery.py`, `_multi_task_view.py`, `tests/core/test_multi_task_snapshot_units.py`, `tests/core/test_multi_task_attempts.py`, the contract
- Test: `test_multi_task_effects.py`; create `test_multi_task_effect_replay.py`

**Interfaces:**
- Consumes: `releases`, `authorization_request`, `Attempt.observations`.
- Produces:

```python
# _multi_task_effects.py
UNRESOLVED_EFFECT = "attempt has an unresolved remote effect"
INVALID_RELEASE = "retry does not bind the releases of its predecessor's effects"
def validate_releases(tasks, decisions) -> None   # stored bindings match their effects; every observation of a retried attempt is bound
def release_decision_ids(claim: Stored) -> set[str]   # ids of decisions named in effect_releases

# _multi_task_status.py
def effect_releases(snap: Snapshot, attempt: Attempt | None) -> list[dict[str, str] | None]   # live: superseded decisions excluded
def open_effects(snap: Snapshot, attempt: Attempt | None) -> list[dict[str, str]]   # reported effects whose release is None

# _multi_task_snapshot.py, replaces _established_supersedes_claim
def _superseded_at_claim(history, claim_work, gate, gates, released: Iterable[str] = ()) -> set[str]   # ids superseded by decisions known to precede the claim

# _multi_task_recovery.py
UNCERTAIN_EFFECT = "uncertain_effect"; RESOLVE_EFFECT = "resolve_effect"
```

`effect_releases` returns `[]` before reading the supersession graph when no effect is reported.

- [ ] **Step 1: Write the failing tests**

```python
def test_an_uncertain_effect_blocks_retry_until_observed(self):
    result = self.report()
    self.expect("A", False, "uncertain_effect", "resolve_effect")   # also asserts that nothing is written
    self.refuses("attempt has an unresolved remote effect: A")
    self.assertEqual(self.status()["tasks"]["A"]["unresolved_effects"],
                     [{**PUSH, **authorization_request(result, PUSH)}])
    seen = self.observe(result)
    self.expect("A", True, None, "retry_task")
    claim = self.retry()
    self.assertEqual(claim.record["effect_releases"], [{"ref": seen.ref, "digest": seen.digest}])
    self.assert_cold_boundary()

def test_a_second_report_of_the_same_effect_needs_its_own_release(self):
    self.observe(self.report())
    self.retry()
    self.finish("A", "failed", uncertain_effects=[PUSH])
    self.refuses("attempt has an unresolved remote effect: A")
```

| Test | Assertion |
| --- | --- |
| `test_an_authorization_releases_the_retry` | Claim binds the decision |
| `test_two_effects_need_two_releases` | One released: refused. One observed and one authorized: bindings in the result's order |
| `test_removed_cancelled_succeeded_and_exhausted_tasks_show_the_effect` | Row is `uncertain_effect` for each; after release each shows its WS-5 row |
| `test_an_authorization_superseded_before_use_blocks` | Refused after the superseding decision |
| `test_an_authorization_superseded_after_use_keeps_the_claim` | The claim is unchanged, the retry succeeds and the Run closes with `assert_cold_boundary(outcome)` |
| `test_later_evidence_does_not_invalidate_a_claim` | Claim bound to `z1`; then authorization `a1` for the same effect: status loads. A first observation gives `ALREADY_RETRIED`. Then the retry succeeds and the Run closes |
| `test_an_identical_observation_after_the_retry_is_acknowledged` | Run still open: the stored record is returned and nothing is written |
| `test_a_later_gate_does_not_release` | Report and gate with no issues: still refused |
| `test_an_unrelated_retry_is_not_affected` | B fails without effects while A is unsettled: B is retried; its claim has no `effect_releases` |
| `test_acknowledging_an_earlier_result_with_its_effect` | After the retry, attempt 1 re-reported with `[PUSH]` returns the stored result; without it, or with `[{**PUSH, "operation": "git push origin 9f8e7d:refs/heads/main"}]`, `RESULT_CONFLICT` and `self.files()` unchanged |

Replay tests rewrite `claims/2.json` or evidence on disk and expect `multi_task_status` to raise: `effect_releases` missing; present when the predecessor reports none; one entry short; reordered; wrong digest; naming an authorization for another effect; an unbound observation added to the retried attempt; an authorization superseded by a gate completion before the claim, by an earlier WorkOrder revision's approval, or by the other release of the same claim; a release that supersedes the claim's own approval. For a dependent D of A: D's retry binds an authorization that supersedes A's only authorization. The missing and wrong-digest cases also run through `validate_run`, which reads no gates.

- [ ] **Step 2: Run the focused tests.** Expected: FAIL, the retry is admitted.
- [ ] **Step 3: Implement.** In `_prior_attempt`, refuse directly after the `EXPECTED_RESULT` check. `_valid_claim` permits the optional key only for slots after 1; `load_history` calls `validate_releases` after `validate_attempts`. `_superseded_at_claim` keeps today's established set and adds `released`: the `release_decision_ids` of this claim and the task's earlier claims. `_check_claim_gates` refuses the claim if its approval or a bound authorization is in the returned set, or if `releases` with that set leaves an effect of a direct dependency's succeeded newest attempt unreleased. Adapt the helper in `test_multi_task_snapshot_units.py` to test membership in the returned set; keep every existing lineage case, and add one where an earlier claim's release supersedes the approval (synthetic records: on disk that order can need circular digests). In `test_multi_task_attempts.py:404`, patch the new name with a set holding the fixture's approval ID. `validate_releases` never calls `releases`: it checks the stored binding, not the preferred one. The recovery row goes directly after `OPEN_CLAIM`.
- [ ] **Step 4: Update the contract** (refusal order, chain rule 1, recovery table and row numbers). Run the focused tests and the core suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat(core): block retry on unresolved remote effects`

### Task 4: Block acceptance, dependents and closure

**Files:**
- Modify: `_multi_task_gate.py` (`_check_eligible`), `_multi_task_snapshot.py` (`_eligible_is_admissible`), `_multi_task_status.py` (`_dependency_reasons`, `_claim_failure`), `_multi_task_outcome.py` (`compute_outcome`), the contract
- Test: `test_multi_task_effects.py`, `test_multi_task_effect_replay.py`

**Interfaces:**
- Consumes: `open_effects`, `effect_releases`, `releases`, `release_decision_ids`, `UNRESOLVED_EFFECT`.
- Produces: `PREDECESSOR_UNRESOLVED = "predecessor has an unresolved remote effect"` in `_multi_task_status.py`.

- [ ] **Step 1: Write the failing tests**

```python
def test_removal_does_not_let_the_run_close(self):
    result = self.report()
    self.revise([task("B")])                    # new approval; every other task removed
    self.complete(self.finish_all() + 1)
    with self.assertRaisesRegex(ContractError, "^attempt has an unresolved remote effect: A$"):
        self.api("publish_multi_task_outcome")
    seen = self.observe(result, outcome="occurred")
    outcome = self.api("publish_multi_task_outcome")
    entry = next(t for t in outcome.record["tasks"] if t["task_id"] == "A")
    self.assertEqual(entry["effect_releases"], [{"ref": seen.ref, "digest": seen.digest}])
    self.assert_cold_boundary(outcome)
```

| Test | Assertion |
| --- | --- |
| `test_an_unsettled_success_cannot_be_eligible` | `record_gate` raises `UNRESOLVED_EFFECT: A` and writes nothing; after an observation the same gate is accepted, D is claimed and finished, and the Run closes with `assert_cold_boundary(outcome)` |
| `test_superseding_after_the_gate_blocks_the_dependent_and_closure` | A succeeded, authorized, gated `eligible`; supersede the authorization: claiming D gives `PREDECESSOR_UNRESOLVED: A`, and the Outcome is refused with `UNRESOLVED_EFFECT: A`. The accepting gate is itself the completion gate, published before the supersession, because `complete()` would mark A eligible again and be refused at the gate. A new authorization and a fresh completion restore both |
| `test_a_dependent_claim_survives_a_later_supersession` | A succeeded, authorized by X and accepted; D claimed, then failed; a decision supersedes X: status loads (`assert_cold_boundary`), D's retry is refused with `PREDECESSOR_UNRESOLVED: A` and no write. After a new authorization D is retried and the Run closes |
| `test_a_completion_before_the_authorization_stays_valid` | A fails with an effect; a completion gate judges that attempt with A pending; then X is authorized and A retried with that gate bound: `assert_cold_boundary`, the old completion is unchanged, and the Run closes through a later report and gate |
| `test_an_authorization_must_be_in_the_completion_decision_set` | Authorizing after the completion gate gives `DECISION_SET_STALE` until a new report and gate |
| `test_removed_cancelled_and_exhausted_tasks_block_closure` | The same sequence for a cancelled A, and for an A whose third attempt reports the effect: refused, then closed after release |
| `test_an_outcome_without_effects_is_unchanged` | No task entry has `effect_releases` |
| Replay: `test_restart_refuses_an_eligible_entry_without_evidence` | Delete the only observation after the gate: `invalid gate record` |
| Replay: `test_a_completion_gate_counts_only_its_own_decisions` | Completion set omits the only authorization, or contains its superseder: `invalid gate record`. Superseding after a valid completion gate: the Run still loads |
| Replay: `test_a_completion_lists_authorizations_bound_by_reported_claims` | Set omits one: `invalid gate record` |
| Replay: `test_a_tampered_observation_after_closure_is_refused` | Change `source` in the stored observation: `validate_outcome` raises |

- [ ] **Step 2: Run the focused tests.** Expected: FAIL, the gate and Outcome publish.
- [ ] **Step 3: Implement.** The gate and status rules use `open_effects`. `_claim_failure` checks the tip after its missing-result check. `_eligible_is_admissible` calls `releases` with all decisions and nothing superseded, or, for a gate with completion, with only the decisions in its `decision_set` and the lineage they supersede. `_check_completion_history` adds the `release_decision_ids` of the attempts the report accounts for to its required set. `compute_outcome` adds `effect_releases` only for a tip that reports effects.
- [ ] **Step 4: Update the contract** (gate, Outcome condition 4, dependency reason). Run the focused tests and the core suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat(core): block acceptance and closure on unresolved remote effects`

### Task 5: End-to-end scenario, contract section and tracker

**Files:**
- Create: `tests/core/test_multi_task_effect_scenario.py`
- Modify: `core/contracts/task-first.md`, `docs/superpowers/product-realignment-tracker.md`

**Interfaces:**
- Consumes: the public `multi_task` API only.

- [ ] **Step 1: Write the scenario tests** through the public API, calling `assert_cold_boundary()` after every publication.
  - `test_uncertain_push_observed_retried_and_closed` (F1, F2), once with `not_occurred` and once with `occurred`: fail with `PUSH`, refused retry, observation, retry, success, report, gate, Outcome.
  - `test_uncertain_push_authorized_retried_and_closed` (F2): the decision takes `subject` and `scope` from `multi_task_status`, not from the internal helper.
- [ ] **Step 2: Prove the tests bind.** Temporarily make `open_effects` return `[]`: both must FAIL. Restore it: both PASS.
- [ ] **Step 2a: Confirm the no-result rule** (F14): `test_a_missing_result_is_not_evidence_of_no_effect` claims A and reports nothing. It calls `self.api("retry_task", ...)` directly with a placeholder result binding, as the existing initial-open-claim test does (`self.retry()` needs a stored result), and expects `claim has no result: A` before removal. After removal it expects the Outcome refused over a current completion.
- [ ] **Step 3: Add the contract section** "Uncertain remote effects": the records, the release rule, the coordinator duties (copy `subject` and `scope` from status; state the operation, target and uncertainty; say that only `authorize` releases; use a new `question_id` to ask again; never add a task that repeats an unsettled operation; never author an observation), the adapter duties from section 4, and the limits from section 7.
- [ ] **Step 4: Run the full checks.** Every positive scenario in the effect test files ends with `assert_cold_boundary`. Core suite; `PYTHONPATH=core python -m unittest discover -s tests/conformance`; `PYTHONPATH=core python tooling/build/build_bundle.py --check`; `bun test harnesses/pi/tests/*.test.ts`; `code-gates` as `quality-gates.md` in the `code-standards` skill describes. Expected: all pass, except the six `tests/test_plugin_version_policy.py` failures the investigation attributes to this machine's global Git hook if that suite is run.
- [ ] **Step 5: Update the tracker**: the WS-6 row and AC6 evidence, stated as portable core with deterministic adapters only.
- [ ] **Step 6: Commit** `docs(core): WS-6 contract and tracker evidence`
- [ ] **Step 7: Whole-diff review** by a standalone `kapisch-reviewer` against the spec, before any PR.

## Spec coverage

| Spec | Task |
| --- | --- |
| Section 4: result field | 1 |
| Section 4: observation, authorization | 2 |
| Section 4: claim; section 5: retry and replay; section 6 | 3 |
| Section 4: Outcome; section 5: gate, dependents, closure | 4 |
| Section 7, contract | 5 |
| F3, F9 | 2 |
| F4, F7, F11 | 3 |
| F5 | 4 |
| F6, F8 | 3 (view, retry) and 4 (closure, dependents) |
| F10 | 1 to 4, each for its own records |
| F12 | 1 and 3 |
| F13 | 3 |
| F14 | 5 |
| F1, F2 | 5 |
