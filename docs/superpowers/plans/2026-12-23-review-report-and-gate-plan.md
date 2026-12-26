# Portable ReviewReport and Optional Review Gate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task, natively in the main session. Steps use checkbox (`- [ ]`) syntax for tracking. Do not use subagent-driven development.

**Goal:** Deliver an independently usable immutable `review_report/1` contract and an optional expanded-Run gate that enforces required review lenses and narrowly scoped human decisions across restarts.

**Architecture:** PR 1 adds a portable report validator and reviewer contract beside the unchanged Stage 6.5 review records. PR 2 integrates immutable review evidence into existing task-first storage, WorkOrder approval, coordinator gates, claims, supersession and Outcome replay. The existing gate remains the sole eligibility authority; no independent review state machine or approval subsystem is introduced.

**Tech Stack:** Python >=3.14, standard library, existing task-first JSON and immutable Run store, Git, `unittest`, existing bundle builder, Bun harness checks and repository code gates.

**Spec:** [2026-12-23-review-report-and-gate-spec.md](../specs/2026-12-23-review-report-and-gate-spec.md) and [owner-approved design](../specs/2026-12-23-review-report-and-gate-design.md). Read both before execution. The product specification §§5.4/5.14, AC5/AC11 and execution-order amendment Phase 2 govern their scope.

## Global Constraints

- Work in `/home/dvory/code/kapisch`; begin each PR on a new branch from freshly fetched `origin/main`. PR 2 begins after PR 1 is merged and available on `origin/main`.
- Execution is native in the main session with `superpowers:executing-plans`. No implementation subagents, no per-task review dispatch and no Kapisch-managed development workflow.
- One fresh independent, read-only reviewer examines the **whole diff** at the end of each PR. The owner controls acceptance and follow-up. Do not use Kapisch to design, implement, plan or orchestrate its own changes.
- Every commit step is a checkpoint. Show the proposed paths, relevant checks and commit message; wait for the owner's explicit go-ahead before committing. Do not push, open a PR or merge without authorization.
- Python >=3.14, standard library only. PEP 8, explicit code, focused functions and one reason to change per production module. Reassess around 350 module lines and 60 function lines; decompose or explicitly justify over 500/100. Do not split mechanically.
- Preserve `multi_task_dag_v1`, Stage 6.5 public review records, old HumanDecision semantics, ordinary retry rules and the existing Outcome format. No new framework, persistence mechanism or host integration.
- Every new wire object has a closed shape. Use exact built-in types, fail closed with `ContractError`, immutable references and raw stored-byte SHA-256. One implementation per semantic rule.
- Every consumed durable record must have a prior explicit producer; kernel-generated authority has exactly one owner. Rebuild historical transitions from persisted authority, not current Git state, controller memory, caller-supplied verdicts or derived status.
- Task-first encoding is sorted compact JSON plus LF, not `bundle.canonical_json`. Do not add empty or default review fields to old records.
- `review_report/1` uses exactly the eight lens identifiers in spec §3.8. Risk and analytical methods are not WorkOrder lens identifiers.
- No automatic review/fix loop. Reviews are evidence, never human approval. No real reviewer or host invocation, no hard requirement for enforced read-only access. AC5 and AC11 use deterministic fakes.
- TDD on each behavior. A negative test must fail for the intended missing behavior, not an unrelated malformed fixture. Re-run affected legacy suites after each integration task.
- Core commands below assume the repository's Python 3.14 environment is active. Run from repository root unless a command explicitly changes directory.

## Review Focus

1. A previously accepted success is retried after rejection: historical gates must still validate their original result, but cannot release descendants against the obsolete attempt. Pin in Tasks 6 and 8.
2. A late negative review affects a grandchild through an already accepted intermediate task, while an independent branch and previously made claims remain valid. Pin in Task 7.
3. A caller mutates a nested report, supplies JSON-equivalent but noncanonical decision scope, or uses a Boolean sequence: publication and replay must agree on exactly what was authorized. Pin in Tasks 1, 4 and 5.
4. A partial dispute, unreviewed restricted finding, repeated pass or later supersession must not silently bypass a human decision requirement. Pin in Tasks 5 and 7.
5. A lost response, simultaneous review/gate publication, crash residue or a no-review historical Run must not introduce sequence gaps, rewritten authority or unexpected serialized fields. Pin in Tasks 4, 6 and 9.

---

## File structure and dependency boundaries

Paths below are relative to the repository root. New files are proposed implementation locations, not additional public architectural layers. Keep private helpers in their owning module unless a concrete second responsibility requires extraction.

### PR 1 — WS-3.1 portable reviewer contract

| File | Responsibility |
|---|---|
| `core/kapisch_core/review_report.py` | Portable report constants, exact target/lens/finding/provenance validation and canonical bytes |
| `core/kapisch_core/_task_artifacts.py` | Existing encoding/JSON primitives; extract shared ownership helper here only if needed |
| `core/kapisch_core/_multi_task_store.py` | Delegate existing ownership operation if extracted; no behavior change |
| `core/kapisch_core/review_snapshot.py` | Read-only CLI printing `head` and `working_tree_digest` from the existing repository capture |
| `tests/core/test_review_snapshot.py` | Snapshot helper determinism, sensitivity and failure tests |
| `tests/core/review_report_fixtures.py` | Deterministic fake reviewer and plain-JSON target/finding fixtures |
| `tests/core/test_review_report.py` | Portable positive, negative, immutability and encoding tests |
| `tests/core/test_bundle.py` | Reviewer/policy contract and retained legacy assertions |
| `core/contracts/policy/review.md`, `core/contracts/roles/reviewer.md` | Lens criteria, evidence, methods, task-first evidence boundary and reporting instructions |
| `core/contracts/task-first.md` | Portable report shape and evidence boundary |
| `core/dist/core-bundle.json`, `core/kapisch_core/resources/core-bundle.json`, `tests/conformance/fixtures/v3/bundle.json` | Generated identical bundle copies |
| `docs/superpowers/product-realignment-tracker.md` | WS-3.1 and AC11 evidence, remaining WS-3 scope |

### PR 2 — WS-3 optional gate

| File | Responsibility |
|---|---|
| `core/kapisch_core/_multi_task_schema.py`, `core/kapisch_core/_task_authority.py` | Optional expanded requirement and explicit single-task refusal |
| `core/kapisch_core/_multi_task_records.py`, `core/kapisch_core/_multi_task_store.py` | Review inventory, validated `History.reviews` and historical bindings |
| `core/kapisch_core/_multi_task_reviews.py` | Stored review target validation, result/lens selection and prefix checks |
| `core/kapisch_core/_multi_task_review_publication.py` | Locked review publication API; no policy duplication |
| `core/kapisch_core/_task_decisions.py`, `core/kapisch_core/_review_decisions.py` | New decision types, structural scope construction/validation and exact binding |
| `core/kapisch_core/_multi_task_authority.py` | Check report prerequisites before publishing review decisions |
| `core/kapisch_core/_multi_task_review_gate.py` | Lens disposition and accepting-entry review rules shared by admission and replay |
| `core/kapisch_core/_multi_task_gate.py`, `core/kapisch_core/_multi_task_snapshot.py` | Gate admission, watermark ownership, full historical gate/claim validation |
| `core/kapisch_core/_multi_task_carry_forward.py`, `core/kapisch_core/_multi_task_supersession.py` | Attempt-relative historical acceptance, review decision lineage and narrow checkpoint support |
| `core/kapisch_core/_multi_task_review_flow.py` | Current and historical ancestor review currency, remediation eligibility and diagnostics |
| `core/kapisch_core/_multi_task_attempts.py`, `core/kapisch_core/_multi_task_execution.py` | Claim shape, retry admission, successor checks and kernel-generated bindings |
| `core/kapisch_core/_multi_task_status.py`, `core/kapisch_core/_multi_task_recovery.py`, `core/kapisch_core/_multi_task_view.py` | Readiness, completion condition 5, review diagnostics and recovery guidance |
| `core/kapisch_core/task_contract.py`, `core/kapisch_core/multi_task.py` | Expanded public validation and review-publication export |
| `tests/core/multi_task_review_fixtures.py` | Review-enabled `MultiTaskCase` helpers, exact decision and gate fixtures |
| `tests/core/test_multi_task_review_*.py`, `tests/core/test_task_contract.py` | Focused schema, publication, policy, replay, transition, retry and acceptance tests |
| `core/contracts/task-first.md`, `docs/superpowers/product-realignment-tracker.md` | Wire contract, producer table, diagnostics, compatibility and evidence |

The new portable module must not depend on expanded Run loading. `_review_decisions.py` owns decision text and comparison, not filesystem access. `_multi_task_reviews.py` operates on validated stored records and narrow arguments; it must not import `Snapshot` at runtime. Publication is above the snapshot loader. Pass narrow arguments rather than importing `History` for annotations (`test_import_layers.py` counts `TYPE_CHECKING` imports); add each new module to its `LAYERS` and run that suite from Task 4 on; do not introduce a registry or generic policy framework.

The existing `review.py`, `_multi_task_outcome.py` and `_multi_task_aggregation.py` should require no format change. Modify an existing module not listed above only when repository evidence establishes a required integration point.

### Preparation — preserve the owner's documents and establish the baseline

- [ ] **Step 1: Inspect the checkout and preserve uncommitted work.**

```bash
git status --short --branch
git fetch origin
git rev-parse origin/main
git diff --stat
```

Expected: an identified base and no unexplained changes. The approved design and newly saved spec/plan may be untracked. Do not discard, overwrite or silently include unrelated work. If the base changed from `fed6178`, recheck the integration findings in spec §2 against the new source.

- [ ] **Step 2: Start the PR 1 branch.**

```bash
git status --short --branch  # ws-3-1-portable-review-report already exists, from origin/main
```

Expected: a new branch based on `origin/main`. Preserve the owner's documents. If isolation is needed, use the owner's normal worktree procedure at execution time, not a Kapisch workflow.

- [ ] **Step 3: Record baseline verification results.**

```bash
python --version
PYTHONPATH=core python -m unittest discover -s tests/core -v
PYTHONPATH=core python -m unittest discover -s tests/conformance -v
PYTHONPATH=core python tooling/build/build_bundle.py --check
```

Expected: Python 3.14, green tests and current generated copies. Record any pre-existing failures with exact output before editing; do not treat them as exceptions to the new tests.

- [ ] **Step 4: Owner checkpoint for the governing documents.**

If not already committed, identify the three files:

```text
docs/superpowers/specs/2026-12-23-review-report-and-gate-design.md
docs/superpowers/specs/2026-12-23-review-report-and-gate-spec.md
docs/superpowers/plans/2026-12-23-review-report-and-gate-plan.md
```

Proposed commit, only after approval: `docs: specify portable review reports and optional review gates`.

---

# PR 1 — WS-3.1 portable ReviewReport

### Task 1: Validate portable report targets and canonical bytes

**Files:**

- Create: `core/kapisch_core/review_report.py`
- Create: `tests/core/review_report_fixtures.py`
- Create: `tests/core/test_review_report.py`
- Modify if sharing the existing ownership helper: `core/kapisch_core/_task_artifacts.py`, `core/kapisch_core/_multi_task_store.py`

**Interfaces:**

- Consumes: `_task_artifacts._serialize_json(record: dict[str, Any], error_message: str) -> bytes`, `_object_without_duplicate_keys`, `_required_id`, `_DIGEST`, `ContractError`.
- Produces: `REVIEW_REPORT_VERSION = "review_report/1"`, `REVIEW_LENSES: frozenset[str]`, `validate_review_report(report: dict[str, Any]) -> None`, `review_report_bytes(report: dict[str, Any]) -> bytes`.
- Test fixtures: `revision_target() -> dict[str, Any]`, `artifact_target() -> dict[str, Any]`, `attempt_target(result: Any, base: str) -> dict[str, Any]`, `fake_report(target: dict[str, Any], *, lens: str = "testing_verification", verdict: str = "pass", independent: bool = True) -> dict[str, Any]`.

- [ ] **Step 1: Write `ReviewReportTests` with a deterministic fake and target/encoding assertions.**

```python
def test_revision_requires_no_run_or_checkout(self):
    report = fake_report(revision_target())
    self.assertIsNone(validate_review_report(report))

def test_document_collection_needs_no_git_state(self):
    report = fake_report(artifact_target())
    self.assertNotIn("revision", report["target"])
    self.assertIsNone(validate_review_report(report))

def test_bytes_match_task_first_encoding_and_own_input(self):
    report = fake_report(artifact_target())
    expected = (json.dumps(report, sort_keys=True, separators=(",", ":"),
                           allow_nan=False) + "\n").encode("utf-8")
    actual = review_report_bytes(report)
    report["lenses"][0]["criteria"].append("later mutation")
    self.assertEqual(actual, expected)
    self.assertNotEqual(review_report_bytes(report), actual)
```

Add `test_attempt_target_requires_matching_task_in_result_path`, `test_rejects_malformed_and_duplicate_artifact_identities`, `test_rejects_missing_unknown_and_wrong_version_fields`, `test_rejects_invalid_revision_width_digest_and_utf8`, and `test_rejects_duplicate_nested_keys_and_non_json_values`. Assert `ContractError` with spec §11's relevant diagnostic, not incidental exceptions. Include wrong ref slot `01`, a false digest, case changes, null required fields, extra target keys, a lone surrogate and an adversarial duplicate-key mapping.

- [ ] **Step 2: Run the new tests before production code.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p test_review_report.py -v
```

Expected: failure importing the missing module or missing public symbols.

- [ ] **Step 3: Implement report identity and targets.**

In `review_report.py`, implement the public signatures above and focused private target validators for spec §§3.2–3.4. Use the task-first serializer and plain-JSON ownership behavior. If moving the existing ownership primitive out of `_multi_task_store.py`, leave its public-internal `owned_json` behavior and deferred `owned_json_outcome` refusal ordering intact.

Require closed root and variant keys. Validate versions, canonical positive result slots, task IDs and commit widths. Do not open a Run, dereference an artifact, generate a Git snapshot or alter the report.

- [ ] **Step 4: Verify target and storage behavior.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p test_review_report.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_store.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_serialization_lock.py -v
```

Expected: all selected tests pass, including existing caller-ownership and lock tests.

- [ ] **Step 5: Owner commit checkpoint.**

Show the diff and selected results. After approval, stage only Task 1 paths and commit `feat(core): add portable review report identity and encoding`.

### Task 2: Enforce lens, finding, verdict and provenance semantics

**Files:**

- Modify: `core/kapisch_core/review_report.py`
- Modify: `tests/core/review_report_fixtures.py`, `tests/core/test_review_report.py`

**Interfaces:**

- Consumes: Task 1's portable validator and fake report.
- Produces: complete `validate_review_report` and `review_report_bytes` behavior from spec §§3.3–3.7.
- Test fixture: `finding(finding_id: str = "F1", *, lens: str = "testing_verification", severity: str = "P2", blocking: bool = True, restriction: str = "none") -> dict[str, Any]`.

- [ ] **Step 1: Add focused structural and semantic tests.**

```python
def test_blocking_finding_cannot_coexist_with_pass(self):
    report = fake_report(revision_target())
    report["findings"] = [finding()]
    with self.assertRaisesRegex(ContractError, "inconsistent review verdict"):
        validate_review_report(report)

def test_non_independent_review_is_valid_evidence(self):
    report = fake_report(artifact_target(), independent=False)
    self.assertIsNone(validate_review_report(report))
    self.assertIs(report["provenance"]["independent_context"], False)
```

Add `test_exact_eight_lenses_reject_methods_and_duplicates`, `test_finding_id_and_lens_membership_are_exact`, `test_every_severity_blocking_combination`, `test_restriction_confidence_and_provenance_are_closed`, `test_conclusive_verdict_requires_evidence`, `test_inconclusive_names_missing_verification`, and `test_no_effective_verdict_or_human_approval_fields`.

Assert the exact lens set from spec §3.8, both legal P2 choices, P0/P1 true only, P3 false only, strict Boolean typing, the three read-only literals and all required nonblank finding fields. Exercise failure without blockers as a preserved original verdict, not an inferred pass.

- [ ] **Step 2: Demonstrate red.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p test_review_report.py -v
```

Expected: new invalid reports are accepted or lack the intended stable errors.

- [ ] **Step 3: Implement the complete pure report contract.**

In `review_report.py` add `_validate_lenses`, `_validate_findings`, `_validate_provenance` and a focused verdict consistency check. Return the lens-to-verdict index internally rather than searching the report repeatedly. Use the spec's exact spellings, arrays and enumerations. Keep verdicts and findings immutable in the serialized evidence.

Assess module/function sizes now; if meaningful decomposition is needed, separate target validation from report semantics without changing the public surface.

- [ ] **Step 4: Verify portable and retained review contracts.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p 'test_review*.py' -v
```

Expected: both the new portable suite and existing `test_review.py` pass without modifying Stage 6.5 data.

- [ ] **Step 5: Owner commit checkpoint.**

After approval, commit Task 2 paths as `feat(core): validate portable review lenses findings and provenance`.

### Task 3: Publish the reviewer contract, preserve AC11 and regenerate bundles

**Files:**

- Modify: `core/contracts/policy/review.md`, `core/contracts/roles/reviewer.md`, `core/contracts/task-first.md`
- Create: `core/kapisch_core/review_snapshot.py`, `tests/core/test_review_snapshot.py`
- Modify: `tests/core/test_bundle.py`, `tests/core/test_review_report.py`
- Regenerate: `core/dist/core-bundle.json`, `core/kapisch_core/resources/core-bundle.json`, `tests/conformance/fixtures/v3/bundle.json`
- Modify: `docs/superpowers/product-realignment-tracker.md`
- Read, do not rename risk methods: `core/contracts/policy/risk.md`

**Interfaces:**

- Consumes: Task 2's `REVIEW_LENSES`, deterministic fake and validator; `kapisch_core.bundle.compile_bundle(root: Path) -> bytes`.
- Produces: retained portable lens criteria/evidence contract, clear legacy-only approval language, standalone findings-only behavior and three identical bundle copies.

- [ ] **Step 1: Add contract and AC11 tests.**

Add `test_task_first_review_policy_has_eight_lenses_and_evidence`, `test_review_policy_maps_existing_risk_methods`, `test_task_first_review_is_evidence_not_approval` to the bundle contract suite. Read the compiled role and policy using the established pattern in `tests/core/test_bundle.py:1253–1269`.

```python
for lens in REVIEW_LENSES:
    self.assertIn(lens, review_policy)
self.assertIn("evidence, never human approval", review_policy.lower())
self.assertIn("legacy integrated workflow", review_policy.lower())
self.assertIn("review_report/1", reviewer)
```

Check all risk names at `core/contracts/policy/risk.md:25–32`, the six conditional methods, Decision Challenge and Mutation and Side-effect Justification. Preserve the existing standalone/durable method and evidence-matrix assertions.

Add `test_advisory_and_standalone_fake_without_execution_authority` to `test_review_report.py`: execute the deterministic fake for a revision and a document collection in an otherwise empty temporary directory, validate the reports and assert:

```python
self.assertEqual(list(root.iterdir()), [])
self.assertNotIn("approved", report)
self.assertNotIn("gate", report)
self.assertNotIn("run_id", report)
```

- [ ] **Step 2: Demonstrate the missing retained contract.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p test_bundle.py -v
```

Expected: new contract assertions fail against the baseline policy or role.

- [ ] **Step 2a: Add the snapshot helper, test first.**

Write `tests/core/test_review_snapshot.py` against a temporary Git repository: two copies of one state give the same digest; an mtime change does not alter it; a tracked edit, a deletion, a staged change and a new nonignored untracked file each alter it; an ignored file and a `.kapisch/` file do not (set `HOME` and `XDG_CONFIG_HOME` to the temporary directory and do not ignore `.kapisch/`, or a developer's global ignore hides a failure); a non-repository exits 1 with empty stdout. Then add `core/kapisch_core/review_snapshot.py` per spec §3.4:

```python
def snapshot(repo: Path) -> dict[str, str]:
    untracked = tuple(
        path for path in capture_untracked(repo) if not path.startswith(b".kapisch/")
    )
    state = capture_repository_state(repo, untracked)
    if any(
        not e.included and not e.path.startswith(b".kapisch/")
        for e in state.untracked
    ):
        raise RepositoryCaptureError("repository changed during inspection")
    state = dataclasses.replace(
        state, untracked=tuple(e for e in state.untracked if e.included)
    )
    return {
        "head": state.head,
        "working_tree_digest": hashlib.sha256(state.canonical_bytes()).hexdigest(),
    }
```

`main` parses `--repo`, prints the object as sorted JSON and returns 0; `RepositoryCaptureError` goes to stderr with return 1.

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p test_review_snapshot.py -v
```

- [ ] **Step 3: Write the shared reviewer instructions.**

Use spec §3.8's eight rows, risk mapping, selection rules, original-verdict obligation, provenance limitations and the snapshot helper in §3.4. Scope the existing authoritative-approval sentence to legacy integrated review. Keep graph-free standalone and advisory behavior; retain the durable role's prohibition on depending on mutable installed methodology. Do not load or execute Kapisch's own reviewer workflow.

Document the portable structure and ownership in `core/contracts/task-first.md`, including spec §5.3's repository preconditions beside the WorkOrder `review` field. Do not add a new policy ID or alter the existing bundle capability versions.

- [ ] **Step 4: Regenerate and verify the actual three bundle copies.**

```bash
PYTHONPATH=core python tooling/build/build_bundle.py
PYTHONPATH=core python tooling/build/build_bundle.py --check
cmp core/dist/core-bundle.json core/kapisch_core/resources/core-bundle.json
cmp core/dist/core-bundle.json tests/conformance/fixtures/v3/bundle.json
PYTHONPATH=core python -m unittest discover -s tests/core -p test_bundle.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_review_report.py -v
```

Expected: builder reports three identical copies, `--check` succeeds, both comparisons exit zero and both suites pass. No changes to legacy bundle fixtures or schema capability versions.

- [ ] **Step 5: Update the tracker with measured evidence.**

Update WS-3.1 and the AC11 evidence in `docs/superpowers/product-realignment-tracker.md`. Distinguish portable fake/contract evidence from host invocation. Leave WS-3 gate enforcement and Phase 4 acceptance outstanding.

- [ ] **Step 6: Owner commit checkpoint.**

After approval, commit only Task 3 paths as `docs(core): publish portable reviewer lens contract and regenerate bundles`.

### PR 1 completion gate

- [ ] **Step 1:** Run the full verification block at the end of this plan. Record exact outcomes and any environmental limitations.
- [ ] **Step 2:** Review the full accumulated diff against `origin/main`, including generated copies, retained review formats, AC11 and the ownership/verification limitations of Git evidence.
- [ ] **Step 3:** Arrange the single fresh independent read-only review of the whole PR 1 diff. Supply the approved design, implementation spec and repository standards. Require explicit findings on cold restart, producer ownership, old-format behavior, unsupported claims of approval/isolation, test adequacy and accidental scope expansion.
- [ ] **Step 4:** Resolve findings in the main session with focused failing tests, rerun affected and full verification, and obtain owner approval for any corrective commit and PR publication. Record the actual review outcome; do not represent the plan as executed evidence.

---

# PR 2 — WS-3 optional expanded-Run gate

### Preparation — start from the merged report contract

- [ ] **Step 1: Refresh the base and verify PR 1 is present.**

```bash
git fetch origin
git status --short --branch
git show origin/main:core/kapisch_core/review_report.py
git switch -c ws-3-optional-review-gate origin/main
PYTHONPATH=core python -m unittest discover -s tests/core -p test_review_report.py -v
```

Expected: the merged contract is on `origin/main`, a new clean PR 2 branch exists, and the portable suite passes. Do not create a dependent branch against an unmerged PR 1 unless the owner explicitly revises the execution order.

### Task 4: Admit review requirements and publish validated review evidence

**Files:**

- Modify: `core/kapisch_core/_multi_task_schema.py`, `core/kapisch_core/_task_authority.py`
- Modify: `core/kapisch_core/_multi_task_records.py`, `core/kapisch_core/_multi_task_store.py`, `core/kapisch_core/multi_task.py`
- Create: `core/kapisch_core/_multi_task_reviews.py`, `core/kapisch_core/_multi_task_review_publication.py`
- Create: `tests/core/multi_task_review_fixtures.py`, `tests/core/test_multi_task_review_records.py`
- Modify: `tests/core/test_task_contract.py`, `core/contracts/task-first.md`

**Interfaces:**

- Consumes: PR 1's validator/constants; `open_run`, `open_for_write`, `owned_json_outcome`, `load_numbered`, `publish`, `Stored`, `Attempt`, existing `MultiTaskCase`.
- Produces: `History.reviews: list[Stored]`.
- Produces in `_multi_task_reviews.py`:

```python
def validate_stored_review(
    review: Stored, tasks: dict[str, TaskRecords]
) -> None: ...

def latest_review(
    reviews: list[Stored], result: Stored, lens: str, through: int
) -> Stored | None: ...

def review_sequence(record: dict[str, Any], available: int) -> int: ...
```

- Produces in `_multi_task_review_publication.py`, exported from `multi_task.py`:

```python
def record_review_report(
    state_root: str | Path,
    run_ref: str,
    report: dict[str, Any],
    *,
    source_root: str | Path,
) -> Stored: ...
```

- Test helpers: `requirement(*lenses: str, exceptions: str = "none") -> dict[str, Any]`; `ReviewCase(MultiTaskCase).review(result: Stored, *, lens: str = "testing_verification", verdict: str = "pass", independent: bool = True, findings: list[dict[str, Any]] | None = None) -> Stored`. Base the review revision on the stored claim, not mutable HEAD.

- [ ] **Step 1: Write requirements and retained-format tests.**

Use `task`, `start`, `new_revision` and `claim` from `tests/core/multi_task_fixtures.py:95–112,180–223`. Add:

```python
def test_requirement_survives_reload_without_default_insertion(self):
    required = requirement("testing_verification")
    _, _, work = self.start([task("a", review=required), task("b")])
    self.assertEqual(work.record["tasks"][0]["review"], required)
    self.assertNotIn("review", work.record["tasks"][1])
    self.assert_cold_boundary()
```

Add `test_requirement_rejects_unknown_lens_empty_duplicates_and_extra_fields`, `test_requirement_change_needs_new_approval`, `test_claim_freezes_review_even_after_reintroduction`. Assert the existing errors `revision requires a new approval decision` and `claimed task is frozen` where applicable.

In the existing single-task fixture suite add `test_single_task_rejects_review_field_on_task_and_workorder`. Use `fixture(tmp_path)` and the existing record/digest helpers to rebuild valid bindings for each case; the failing diagnostic must be `review requirements require an expanded Run`, not a stale workorder digest.

- [ ] **Step 2: Write store, target and race tests.**

Add `test_review_files_are_contiguous_and_match_exact_stored_bytes`, `test_publication_owns_nested_input`, `test_refuses_wrong_run_task_result_digest_or_baseline`, `test_refuses_nonattempt_and_missing_git_revision`, `test_review_inventory_rejects_gap_symlink_and_unknown_entries`, `test_closed_run_refuses_identical_review`, `test_concurrent_review_publication_allocates_distinct_slots` and `test_review_sequence_rejects_bool_float_zero_and_future_values`.

```python
self.assertEqual(first.ref, f".kapisch/runs/{self.run_id}/reviews/1.json")
self.assertEqual(second.ref, f".kapisch/runs/{self.run_id}/reviews/2.json")
self.assertEqual(first.digest, hashlib.sha256(raw).hexdigest())
self.assertEqual(raw, review_report_bytes(original))
self.assertEqual(self.fresh_status(), self.status())
```

For the race use the existing serialization-lock tests' synchronization approach; assert exactly slots 1 and 2, no collision, no gap and a readable fresh generation. ~~A subsequent explicit identical report is a new slot.~~ Superseded: a report identical to the still-current one returns its existing slot, so that a lost response is recoverable (spec §5.1).

- [ ] **Step 2a: Require approval to drop a reviewed dependency (spec §4).**

Add `test_dropping_a_reviewed_dependency_requires_new_approval` (direct and transitive edge, refused under the same decision and accepted under a new one), `test_rerouting_that_keeps_the_reviewed_ancestor_is_free` and `test_dropping_an_unreviewed_dependency_stays_free`. In `_multi_task_records.py`, inside the `if task_id in self.head_entries:` branch of `_approval_required`, using `task_lineage` from `_multi_task_schema`:

```python
lost = task_lineage(self.head_entries, task_id) - task_lineage(entries, task_id)
if any("review" in self.head_entries[other] for other in lost):
    return True
```

State the rule in `core/contracts/task-first.md` beside the free-edit fields.

- [ ] **Step 3: Establish red.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_review_records.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_task_contract.py -v
```

Expected: review requirements are refused or ignored, the public publication symbol is missing, or invalid single-task review data is accepted.

- [ ] **Step 4: Implement WorkOrder and store integration.**

Add only `review` to the existing optional task set; validate spec §4 with the portable lens constant. Explicitly refuse single-task review. Do not modify `_FREE_EDIT_FIELDS` or the whole-entry freeze comparisons.

Add `reviews` to `_ROOT_DIRECTORIES` and use `load_numbered`; do not pre-create it. Add the validated list to `History` without breaking existing constructor sites. Resolve exact attempt slots through stored tasks, require revision/base binding, and keep `latest_review` pure and result/lens/prefix-specific.

Implement the public append producer with owned input, locked validation, no caller-supplied slot and the existing `publish` primitive. Preserve closed-first refusal and raw-byte hashing.

- [ ] **Step 5: Run the schema, publication and existing storage suites.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_review_records.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_task_contract.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_records.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_store.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_serialization_lock.py -v
```

Expected: all pass. Check that the ordinary fixture has no `reviews/` directory and old WorkOrder bytes are unchanged.

- [ ] **Step 6: Owner commit checkpoint.**

After approval, commit Task 4 paths as `feat(core): publish immutable attempt reviews and validate review requirements`.

### Task 5: Bind the four human review decisions and evaluate lens dispositions

**Files:**

- Modify: `core/kapisch_core/_task_decisions.py`, `core/kapisch_core/_multi_task_authority.py`, `core/kapisch_core/_multi_task_records.py`
- Create: `core/kapisch_core/_review_decisions.py`, `core/kapisch_core/_multi_task_review_gate.py`
- Modify: `tests/core/multi_task_review_fixtures.py`
- Create: `tests/core/test_multi_task_review_decisions.py`

**Interfaces:**

- Consumes: Task 4's validated reports, `latest_review`, existing `_DecisionRecord`, `_validate_decision_fields`, `_validate_supersession_graph` and task-first serializer.
- Produces in `_review_decisions.py`:

```python
def review_decision_request(
    decision_type: str,
    report: Stored,
    lens: str,
    *,
    finding_ids: list[str] | None = None,
    failed_report: Stored | None = None,
    reason: str | None = None,
) -> dict[str, str]: ...

def validate_review_decision_shape(decision: dict[str, Any]) -> None: ...

def validate_review_decision_target(
    decision: dict[str, Any], reviews: list[Stored]
) -> None: ...
```

`review_decision_request` returns the exact `subject`, `scope` and `answer` fields of spec §6; it is not a decision producer. Export it from `multi_task.py`.

- Produces in `_multi_task_review_gate.py` a focused decision/citation check:

```python
def check_lens_disposition(
    citation: dict[str, Any],
    review: Stored,
    requirement: dict[str, Any],
    decisions: dict[str, _DecisionRecord],
    superseded: set[str],
    *,
    failed_report: Stored | None,
) -> None: ...
```

The caller supplies the unresolved preceding failure, if any; the helper checks the exact authorized disposition, not present-day report selection.

- Fixtures: `binding(stored: Stored) -> dict[str, str]`; `ReviewCase.direction(decision_id: str, decision_type: str, report: Stored, lens: str, **scope: Any) -> Stored`. Use the real `publish_multi_task_decision` API. Construct at least one expected subject and scope independently of the production helper.

- [ ] **Step 1: Write exact decision-shape and publication tests.**

```python
self.assertEqual(decision.record["answer"], "authorize")
self.assertEqual(
    decision.record["subject"],
    f"review report {report.ref} sha256:{report.digest}",
)
self.assertEqual(
    decision.record["scope"],
    json.dumps(expected_scope, sort_keys=True, separators=(",", ":")),
)
```

Add `test_four_review_decision_variants_have_exact_scopes`, `test_old_decision_shapes_remain_compatible`, `test_review_decision_rejects_unknown_keys_and_noncanonical_scope`, `test_decision_requires_existing_exact_review_and_matching_lens`, `test_override_requires_ordered_same_result_fail_and_pass`, `test_dispute_and_override_require_written_reason`, `test_source_and_supersession_rules_are_not_bypassed`.

Reject a structurally equivalent scope with added whitespace, an invalid answer, duplicate scope key, altered ref, wrong digest, foreign Run, noncanonical finding order, missing source and an agent-invented source kind.

- [ ] **Step 2: Write the disposition matrix.**

Add `test_exception_covers_exactly_all_unrestricted_blocking_p2`, `test_exception_cannot_cover_p0_p1_restricted_or_inconclusive`, `test_dispute_can_remove_p1_without_task_exception_permission`, `test_dispute_never_removes_p0_normative_or_security`, `test_partial_dispute_keeps_remaining_blockers`, `test_dispute_and_exception_cover_disjoint_remaining_sets`, `test_unused_duplicate_and_wrong_type_decisions_fail_closed`, `test_non_independent_pass_never_releases`.

For every prohibited case assert `ContractError` and unchanged original report bytes. Require failure without blockers to stay blocked. Include a permitted `read_only="instructed"` independent review and an unpermitted `independent_context=False` review.

- [ ] **Step 3: Demonstrate red.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_review_decisions.py -v
```

Expected: new decision types are rejected by the existing enumeration or missing helpers prevent disposition evaluation.

- [ ] **Step 4: Implement exact decision semantics.**

Extend only the four type literals in `_task_decisions.py`. Check the closed variant fields without changing the old field-set policy. Parse and compare canonical scope text with one helper; keep `answer` exactly `authorize`. Reuse historical-input and supersession validation.

At `publish_multi_task_decision` validate the new decision's exact report prerequisites before immutable publication. Validate persisted review decisions after their referenced reports are available during history loading. Avoid a `decision_records` → `load_history` → `decision_records` cycle.

Implement spec §7.3 in `check_lens_disposition` using the selected report's original verdict, exact blocking IDs, restriction and type. Dispute first, then an exact permitted exception for remaining blockers. Reject all unused authority.

- [ ] **Step 5: Verify the new matrix and existing decision/effect behavior.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_review_decisions.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_effects.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_effect_replay.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_task_contract.py -v
```

Expected: the matrix and old authorization/supersession behavior pass. A generic approval, risk acceptance or external-effect authorization must never satisfy a review disposition.

- [ ] **Step 6: Owner commit checkpoint.**

After approval, commit Task 5 paths as `feat(core): bind human review decisions to exact reports and findings`.

### Task 6: Bind coordinator gates and replay historical review evidence

**Files:**

- Modify: `core/kapisch_core/_multi_task_gate.py`, `core/kapisch_core/_multi_task_snapshot.py`
- Modify: `core/kapisch_core/_multi_task_review_gate.py`, `core/kapisch_core/_multi_task_reviews.py`
- Modify: `core/kapisch_core/_multi_task_carry_forward.py`, `core/kapisch_core/_multi_task_supersession.py`, `core/kapisch_core/task_contract.py`
- Modify: `tests/core/multi_task_review_fixtures.py`
- Create: `tests/core/test_multi_task_review_gate.py`, `tests/core/test_multi_task_review_replay.py`

**Interfaces:**

- Consumes: Tasks 4–5's `History.reviews`, `review_sequence`, `latest_review`, `check_lens_disposition`, stored decision inventory and exact bindings.
- Produces in `_multi_task_review_gate.py`:

```python
def check_entry_reviews(
    entry: dict[str, Any],
    attempt: Attempt,
    requirement: dict[str, Any] | None,
    history: History,
    through: int,
    superseded: set[str],
) -> None: ...

def review_decision_ids(entry: dict[str, Any], history: History) -> set[str]: ...
```

- Produces in `_multi_task_attempt_view.py` a historical result resolver shared by `_multi_task_snapshot.py` and `_multi_task_carry_forward.py`:

```python
def reported_attempt(
    reported: dict[str, Any], records: TaskRecords
) -> Attempt | None: ...
```

It uses the aggregation's validated prefix, never `records.tip` as the historical answer.

- Fixtures: `citation(lens: str, report: Stored, **decisions: Any) -> dict[str, Any]`; `reviewed_entry(task_id: str, result: Stored, *citations: dict[str, Any]) -> dict[str, Any]`. Use existing `gate_task`, `publish_report`, `publish_gate`, `decision_set`, `assert_cold_boundary` from `tests/core/multi_task_fixtures.py:305–320,375–425,491–501`.

- [ ] **Step 1: Write gate-admission tests.**

Add `test_eligible_requires_exactly_the_declared_lenses_in_order`, `test_pending_and_unreviewed_entries_cannot_smuggle_reviews`, `test_latest_is_per_result_and_lens_not_latest_file`, `test_gate_rejects_missing_failed_inconclusive_and_non_independent`, `test_gate_accepts_exact_exception_or_dispute_without_mutating_report`, `test_gate_must_accept_the_result_in_its_aggregation` and `test_only_kernel_stamps_review_seq`.

```python
self.assertEqual(gate.record["review_seq"], 2)
self.assertEqual(
    gate.record["tasks"][0]["reviews"][0]["report"],
    binding(selected_review),
)
self.assert_cold_boundary()
```

Call `record_gate` directly with a caller-provided `review_seq` and require `ContractError`. Re-submit identical coordinator input after publishing another review; assert equality of the original gate's ref, bytes and digest. A changed citation in the occupied slot must fail.

- [ ] **Step 2: Write override and historical binding tests.**

Add `test_same_result_pass_after_fail_needs_exact_human_override`, `test_pass_after_only_inconclusive_needs_no_override`, `test_repeated_pass_does_not_launder_unconfirmed_failure`, `test_second_gate_still_cites_override_and_superseding_it_blocks_claim_and_completion`, `test_wrong_prior_failure_or_other_result_override_is_refused`, `test_historical_gate_resolves_reported_attempt_not_tip`, and `test_completion_decision_set_covers_review_dispositions`.

For the historical resolver unit test, construct two stored attempt records and an aggregation of the first, then assert:

```python
self.assertEqual(reported_attempt(reported, records), records.attempts[0])
self.assertNotEqual(reported_attempt(reported, records), records.tip)
```

Test that an old accepted result is not reusable as the current tip. The complete legal success→remediation history is exercised in Task 8.

- [ ] **Step 3: Write cold-replay corruption tests.**

Add `test_replay_rejects_future_review_ref_and_nonmonotone_gate_seq`, `test_replay_rejects_changed_review_bytes`, `test_replay_rejects_citation_for_different_report_lens`, `test_validate_run_checks_review_authority`, `test_replay_checks_supersession_known_at_gate`, `test_later_superseder_does_not_invalidate_historical_gate`.

`validate_run` keeps its history-only scope: `test_validate_run_checks_review_authority` corrupts a report and a review decision; gate and claim corruption is asserted through a snapshot-backed call.

Use `write_json` and the existing fresh-process helpers. For each malformed record assert a cold validation failure, not merely an in-memory exception. Preserve valid later historical decisions without treating them as earlier authority.

- [ ] **Step 4: Establish red.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_review_gate.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_review_replay.py -v
```

Expected: baseline gate shape refuses the extension or fails to enforce the review contract and historical result rule.

- [ ] **Step 5: Implement the gate and historical result contract.**

Teach the shared entry shape about conditional `reviews`; retain the exact accepted-result pair and existing `carry_forward` restrictions. Distinguish the caller gate input shape from the stored shape. Stamp the current review count once inside `record_gate`, omit zero, and retain the original marker on duplicate publication.

Centralize eligible-result lookup against the judged aggregation. At admission also require the actual tip. At replay use `reported_attempt` and historical effect decisions, preserving `reuse_current` for current edges. Resolve the requirement from the accepted attempt's claim.

Select the latest review per result/lens through the watermark. Check every disposition with Task 5's helper. Require the override whenever the selected pass has any earlier same-result failure on that lens, whatever earlier gates cited. Do not let a later standalone pass erase a failed review without the required override.

Extend stored gate structure and full replay, known review decision lineage and historical completion coverage. Keep the snapshot loader's dependencies one-way; move the expanded public validation orchestration upward if needed. No latest-only shortcut for an old bound gate.

- [ ] **Step 6: Verify the gate and replay paths against retained behavior.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p 'test_multi_task_review_*.py' -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_aggregation.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_carry_forward.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_snapshot_units.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_persisted_invariants.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_validate_run_lock.py -v
```

Expected: all pass, including historical gate and old completion behavior. Inspect module sizes and decompose historical review chronology into the focused reviews module rather than expanding the snapshot orchestrator beyond its responsibility.

- [ ] **Step 7: Owner commit checkpoint.**

After approval, commit Task 6 paths as `feat(core): gate eligibility on exact review evidence and replay its history`.

### Task 7: Enforce prospective blocking, claim watermarks and completion

**Files:**

- Create: `core/kapisch_core/_multi_task_review_flow.py`
- Modify: `core/kapisch_core/_multi_task_attempts.py`, `core/kapisch_core/_multi_task_execution.py`
- Modify: `core/kapisch_core/_multi_task_snapshot.py`, `core/kapisch_core/_multi_task_supersession.py`
- Modify: `core/kapisch_core/_multi_task_status.py`, `core/kapisch_core/_multi_task_view.py`, `core/kapisch_core/_multi_task_recovery.py`
- Modify: `tests/core/test_multi_task_review_replay.py`
- Create: `tests/core/test_multi_task_review_flow.py`

**Interfaces:**

- Consumes: accepted gate review citations, validated historical prefixes and decision sets from Task 6; existing `task_lineage(tasks, task_id) -> set[str]`, readiness and completion predicates.
- Produces in `_multi_task_review_flow.py`:

```python
def review_blockers(
    history: History,
    gate: Stored | None,
    task_id: str,
    through: int,
    superseded: set[str],
) -> list[str]: ...

def ancestor_review_reasons(
    history: History,
    work: Stored,
    gate: Stored | None,
    task_id: str,
    through: int,
    superseded: set[str],
) -> list[str]: ...
```

- Produces: omission or positive kernel-generated claim `review_seq`; derived per-reviewed-task `review_blockers`; updated `flow_reasons` and completion condition 5 without an Outcome change.

- [ ] **Step 1: Write the transitive and independent scheduling scenario.**

Use tasks `a -> b -> c`, where `a` requires `testing_verification`, plus unrelated task `d`. Accept `a`, claim and finish `b`, then accept both. Publish a newer `fail` for `a`.

```python
status = self.status()
self.assertNotIn("c", status["ready"])
self.assertIn("d", status["ready"])
self.assertIn(
    "a new review gate is required: a: testing_verification",
    status["tasks"]["c"]["blocking_reasons"],
)
self.assertFalse(status["completion_possible"])
self.assert_cold_boundary()
```

Name the test `test_later_nonpass_blocks_grandchild_not_independent_branch`. Also assert an attempted `claim("c")` publishes nothing and `claim("d")` succeeds with the new watermark. A subsequent pass without an accepting replacement gate keeps `c` blocked.

Add `test_existing_claim_survives_late_failure_and_can_finish`, `test_new_gate_releases_only_after_required_disposition`, `test_unrequired_lens_and_other_result_do_not_revoke_acceptance`, `test_last_task_review_blocks_completion`, `test_superseded_exception_requires_new_gate_not_rewritten_history`, and `test_pending_reviewed_ancestor_cannot_be_bypassed`.

- [ ] **Step 2: Add watermark reconstruction and omission tests.**

Add `test_first_claim_before_reviews_has_no_marker`, `test_every_subsequent_claim_has_locked_review_count`, `test_claim_prefix_is_checked_against_bound_gate`, `test_claim_prefix_precedes_its_own_result_review`, `test_replay_rejects_claim_that_crossed_unaccepted_failure`, `test_claim_review_prefix_order_across_revisions_and_retries`, `test_same_revision_independent_claims_have_no_invented_order`.

```python
self.assertNotIn("review_seq", first_claim.record)
self.assertEqual(independent_claim.record["review_seq"], 2)
self.assertEqual(self.fresh_status(), self.status())
```

Create a gate/claim binding whose prefix includes a blocking review after the gate, while maintaining other digests and shapes. Reject it on fresh replay. Include explicit `True`, `1.0`, zero, missing required lower bound and future values.

- [ ] **Step 3: Establish red.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_review_flow.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_review_replay.py -v
```

Expected: previously accepted ancestors remain incorrectly reusable, the claim field is missing, or replay accepts an impossible chronology.

- [ ] **Step 4: Implement prospective flow and historical claim checks.**

In `_multi_task_execution.py` stamp the review count under the existing lock before claim publication; accept no request field for it. In `_multi_task_attempts.py` extend the strict claim shape with only the allowed positive marker.

Implement prefix ordering in the persisted reconstruction path, using established WorkOrder, gate, aggregation, attempt and target-before-review relationships. For historical claim decisions, include gate review dispositions and bound review directions in supersession knowledge rather than applying the entire future decision inventory.

Use `task_lineage` to inspect reviewed ancestors. Preserve existing direct dependency and issue checks; add deterministic review reasons. A subsequent non-pass remains blocking until an accepting replacement gate, even after a later pass. Resolve decision supersession prospectively.

Update completion condition 5 and status derivation with spec §11's `review_blockers`. Keep `state`, declared `eligibility`, existing structural aggregation/gate flags and Outcome serialization unchanged. Use the existing recovery action selector for gate publication.

- [ ] **Step 5: Verify flow, acceptance and status locking.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p 'test_multi_task_review_*.py' -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_execution.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_acceptance.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_status_lock.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_effect_scenario.py -v
```

Expected: new and existing suites pass; a late failure blocks prospective use without making the earlier bound gate and claim unreadable.

- [ ] **Step 6: Owner commit checkpoint.**

After approval, commit Task 7 paths as `feat(core): enforce review currency for claims and completion across restart`.

### Task 8: Admit human-directed remediation without relaxing ordinary retries

**Files:**

- Modify: `core/kapisch_core/_multi_task_review_flow.py`
- Modify: `core/kapisch_core/_multi_task_attempts.py`, `core/kapisch_core/_multi_task_execution.py`
- Modify: `core/kapisch_core/_multi_task_snapshot.py`, `core/kapisch_core/_multi_task_supersession.py`, `core/kapisch_core/_multi_task_recovery.py`
- Modify: `tests/core/multi_task_review_fixtures.py`, `tests/core/test_multi_task_review_replay.py`
- Create: `tests/core/test_multi_task_review_remediation.py`

**Interfaces:**

- Consumes: exact review decisions, current prefix selection, historical gate result resolution, Task 7's ancestor readiness and original `retry_task` expected-head/result arguments.
- Produces: `retry_task(..., *, source_root, workspace_id, capabilities, expected_result_ref, expected_result_digest, expected_workorder_ref, expected_workorder_digest, review_remediation: dict[str, Any] | None = None) -> Stored`.
- Produces in `_multi_task_review_flow.py`:

```python
def check_remediation(
    history: History,
    predecessor: Attempt,
    request: dict[str, Any],
    through: int,
    superseded: set[str],
) -> None: ...

def dependent_claimed(history: History, task_id: str) -> bool: ...
```

The latter is true if any claimed task's claim-bound `depends_on` names this task, including removed tasks. Claim-edge replay does not change.

- Fixture: `ReviewCase.retry_reviewed(task_id: str, result: Stored, report: Stored, decision: Stored, *, lens: str = "testing_verification", **fields: Any) -> Stored`, passing the actual head/result bindings and ordinary capabilities through the public API.

- [ ] **Step 1: Write the succeeded-attempt retry tests.**

Add `test_succeeded_retry_requires_exact_nonpass_and_human_direction`, `test_remediation_cannot_use_old_result_lens_report_or_superseded_decision`, `test_fix_of_a_nonpass_is_admitted_despite_a_later_pass`, `test_missing_review_pass_or_unrequired_lens_cannot_authorize_fix`, `test_remediation_forbidden_on_first_failed_interrupted_or_cancelled_claim`, `test_claimed_direct_or_transitive_dependent_refuses_fix`, and `test_removed_dependent_does_not_erase_prior_consumption`.

```python
self.assertEqual(fix.record["retry_of"], binding(result))
self.assertEqual(fix.record["review_remediation"], {
    "lens": "testing_verification",
    "report": binding(rejected),
    "decision": binding(direction),
})
self.assertEqual(fix.record["review_seq"], 1)
self.assertNotEqual(fix.record["attempt_id"], original.record["attempt_id"])
self.assertNotEqual(fix.record["output_ref"], original.record["output_ref"])
self.assertEqual(fix.record["base_commit"], original.record["base_commit"])
```

Assert `retry_task` without a remediation request still refuses an ordinary success. A stale direction, wrong expected head, scope failure or unresolved effect must publish no claim.

- [ ] **Step 2: Write interruption, checkpoint, occupancy and attempt-limit tests.**

Add `test_interrupted_fix_uses_existing_retry_without_new_direction`, `test_three_claim_cap_includes_remediation`, `test_dirty_checkout_and_moved_head_refuse_remediation`, `test_changed_authority_requires_exact_checkpoint_assessment`, `test_checkpoint_on_success_without_required_nonpass_is_refused`, `test_unreleased_effect_and_occupied_workspace_still_block`, `test_changed_result_needs_new_review_but_not_same_result_override`.

Use `git` and the repository fixtures to create real staged/unstaged changes and a moved commit. Assert existing baseline/dirty refusal and preservation of user-owned files. Do not make the implementation reset the checkout.

- [ ] **Step 3: Write complete legal-history and recovery tests.**

Add `test_old_accepting_gate_remains_valid_after_successful_remediation`, `test_fix_direction_pending_interrupted_and_still_failing_never_release`, `test_later_descendant_of_repaired_result_does_not_invalidate_fix`, `test_recovery_reports_missing_direction_exhaustion_and_current_gate_action`, `test_recovery_offers_directed_fix_while_another_lens_is_unreviewed`, `test_replay_rejects_forged_remediation_link_and_supersession`.

At each publication boundary call `assert_cold_boundary()`. Pin guidance:

```python
self.assertEqual(state["retry_blocker"], "review_remediation_required")
self.assertEqual(state["next_action"], "reassess_or_decide")
self.assertFalse(state["retry_eligible"])
```

After exact direction and persisted checks:

```python
self.assertTrue(state["retry_eligible"])
self.assertEqual(state["next_action"], "retry_task")
self.assertNotIn("dependent", self.status()["ready"])
```

After the repair result without new review, the dependent remains blocked. Only a new review and accepting gate release it. Complete the scenario and assert `self.assert_cold_boundary(outcome)`.

- [ ] **Step 4: Establish red.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_review_remediation.py -v
```

Expected: the existing success retry prohibition, absent keyword argument, tip-relative historical gate validation or missing recovery branch prevents the new scenario.

- [ ] **Step 5: Implement the narrow admission and replay changes.**

Own the optional remediation object before acquiring the lock. Check number, exact predecessor and head, unresolved effects and the review-remediation predicates in the existing retry refusal order. Do not broaden `RETRYABLE_STATUSES`. Preserve every live preflight check and original `base_commit`.

Bind the exact reviewed report and decision into the new claim. Extend the strict claim field set and `_check_successor` only for a succeeded predecessor with the required binding. Validate the binding again in full-history replay against the claim watermark and historically established decisions.

Allow a `retry_checkpoint` assessment for this explicit succeeded remediation edge across changed authority without treating it as `reuse_result`. Keep failed/interrupted retry behavior unchanged. Reject a retry of an already consumed rejected result even if the dependent was removed. Use historical aggregation prefixes rather than today's tip for old gates.

Update recovery per spec §11; select eligible remediation only when a valid current direction exists and the ordinary persisted checks also pass. Do not have recovery dispatch work or silently choose the human's direction on admission.

- [ ] **Step 6: Verify remediation and the entire retained retry family.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p 'test_multi_task_review_*.py' -v
PYTHONPATH=core python -m unittest discover -s tests/core -p 'test_multi_task_retry*.py' -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_attempts.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_result_attempts.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_recovery.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_workspace_changes.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_carry_forward.py -v
```

Expected: all pass. Confirm that historical failed/interrupted records still replay without any synthetic remediation or review fields.

- [ ] **Step 7: Owner commit checkpoint.**

After approval, commit Task 8 paths as `feat(core): admit scoped human-directed retries of review-rejected results`.

### Task 9: Prove AC5/AC11, crash behavior and unchanged no-review formats

**Files:**

- Create: `tests/core/test_multi_task_review_acceptance.py`
- Modify: `tests/core/test_multi_task_review_records.py`, `tests/core/test_multi_task_review_replay.py`, `tests/core/multi_task_review_fixtures.py`
- Modify production files only for failures exposing a required contract gap
- Modify: `core/contracts/task-first.md`, `docs/superpowers/product-realignment-tracker.md`
- Regenerate bundle copies only if a bundled contract source changed in PR 2

**Interfaces:**

- Consumes: completed portable fake, expanded public APIs, `multi_task_status`, `task_contract.validate_run`, `task_contract.validate_outcome`, existing `MultiTaskCase.fresh`, `fresh_status`, `fresh_failure`, `fresh_validate_outcome`, `assert_cold_boundary`.
- Produces: deterministic end-to-end AC5 and AC11 evidence, retained-format regression fixtures, documented producer table and accurate tracker state.

- [ ] **Step 1: Write end-to-end cold-restart acceptance cases.**

Name the cases:

```text
test_ac5_failed_lens_human_fix_and_fresh_passing_result
test_ac5_exception_preserves_original_report_and_verdict
test_ac5_human_override_preserves_both_reviews
test_ac5_dispute_does_not_waive_restricted_findings
test_ac5_newer_failure_blocks_current_completion_not_existing_claim
test_ac11_standalone_and_advisory_remain_graph_free
test_no_review_run_preserves_exact_record_shapes_and_bytes
```

For the ordinary case use the existing claim, aggregation, gate, completion and Outcome builders with deterministic generated identities or the existing fixture's exact stored identities. Independently construct the expected pre-review record shapes and encoding. Assert:

```python
self.assertNotIn("review", work.record["tasks"][0])
self.assertNotIn("review_seq", claim.record)
self.assertNotIn("review_seq", gate.record)
self.assertNotIn("reviews", gate.record["tasks"][0])
self.assertNotIn("review_remediation", claim.record)
self.assertNotIn("review_blockers", status["tasks"]["a"])
self.assertFalse((self.run_dir / "reviews").exists())
self.assertEqual(actual_bytes, expected_pre_review_bytes)
self.assert_cold_boundary(outcome)
```

Compare WorkOrder, claim, result, aggregation, gate and Outcome bytes against independently formed old-format expectations. Do not use a production function that injects the new fields to calculate its own expected output. Check that a retained old HumanDecision with previously accepted extra fields is not newly rejected.

For each review scenario assert the precise gate/claim bindings and unchanged source report bytes. Include a prohibited normative and security exception/dispute alongside a permitted unrestricted P2 exception. A final accepted Outcome must validate in a fresh process.

- [ ] **Step 2: Write lock and crash/recovery regression cases.**

Add `test_review_and_gate_are_serialized_as_one_generation`, `test_lost_gate_response_keeps_original_prefix`, `test_crash_before_review_publish_leaves_no_consumable_evidence`, `test_crash_after_review_publish_reloads_before_next_slot`, `test_review_scratch_is_not_a_published_slot`, `test_no_public_validation_path_trusts_corrupt_review_authority`.

Use the existing store and lock test patterns. Force publication order by synchronization rather than sleeps. For a review race, require either a gate before the later review followed by prospective blocking, or a gate observing the later review and rejecting an outdated citation. No snapshot may combine a newer review inventory with a falsely stamped earlier acceptance.

For a deliberately malformed persisted report or decision, exercise status, expanded validation, new claim, new gate and Outcome validation where applicable. Require stable `ContractError` results in a cold process.

- [ ] **Step 3: Demonstrate red for any remaining gaps and establish the acceptance baseline.**

```bash
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_review_acceptance.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_review_records.py -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_multi_task_review_replay.py -v
```

Expected: the completed implementation satisfies the integrated scenarios; an uncovered gap must produce a specific failing assertion before its correction.

- [ ] **Step 4: Correct only verified gaps; inspect producer ownership and restart behavior.**

Trace WorkOrder → claim → result → review → human decision → gate → descendant claim/Outcome. Confirm each generated field has one writer and every consumed ref has an earlier producer. Confirm later supersession is prospective, historical gate validation is attempt-relative, old records are never normalized, and no checker consults mutable reviewer instructions or Git state to reconstruct a verdict.

Check changed production module/function sizes. Especially reassess `_multi_task_attempts.py`, `_multi_task_execution.py`, `_multi_task_snapshot.py` and the new review policy modules. If a changed module exceeds approximately 500 lines or a function exceeds approximately 100, split along a demonstrated responsibility boundary or document an explicit justification before final review.

- [ ] **Step 5: Update contracts and evidence.**

Add the complete format additions, exact decision subject/scope construction, review-sequence omission/order rules, historical-vs-current validation, producer table, status/recovery reasons and unchanged baseline rule to `core/contracts/task-first.md`. Preserve the existing WS-2 machine-checkable contract block and single-task behavior except the explicit review rejection.

In `docs/superpowers/product-realignment-tracker.md` update WS-3, WS-3.1 and AC5/AC11 evidence using the actual passing suite and review state. Name the deterministic fake and remaining Phase 4 real-adapter gap. Do not claim merged or CI-successful status in advance.

If any bundled role or policy was changed in this task, run:

```bash
PYTHONPATH=core python tooling/build/build_bundle.py
```

Then always run:

```bash
PYTHONPATH=core python tooling/build/build_bundle.py --check
PYTHONPATH=core python -m unittest discover -s tests/core -p 'test_multi_task_review_*.py' -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_review_report.py -v
```

Expected: all pass. The task-first Markdown alone is not a bundled policy source; do not introduce unrelated generated churn.

- [ ] **Step 6: Owner commit checkpoint.**

After approval, commit Task 9's scoped tests and documentation as `test(core): prove review gate restart safety and retained-format compatibility`. If a corrective implementation change was needed, present it separately for the owner's commit decision.

### PR 2 completion gate

- [ ] **Step 1:** Run the complete verification block below and record the results against the actual PR 2 base.
- [ ] **Step 2:** Inspect the whole branch diff against `origin/main`. Verify all owner decisions in the design, especially override, disputed findings, prospective blocking and the original-commit remediation baseline.
- [ ] **Step 3:** Arrange the single fresh independent read-only review of the entire PR 2 diff. Supply both governing documents, the approved design, the baseline and the test evidence. Require explicit review of cold restart, producer ownership, supersession timing, old success replay, transitive descendants, exact scope authority, concurrent publication, old-format bytes and false claims about Git/content verification.
- [ ] **Step 4:** Address findings natively with focused failing tests, rerun verification and obtain owner approval for any corrective commit and publication. Keep the reviewer independent and read-only; it does not implement fixes or create workflow authority.

---

## Full verification — run at the end of each PR

These are the repository's Linux CI commands from `.github/workflows/quality.yml:7–34`, the bundle builder's check, and the repository code-gates wrapper in `scripts/run-code-gates.sh:1–27`. Use a Python 3.14 environment with the existing test/build prerequisites. Do not add project dependencies merely to run the checks.

- [ ] **Step 1: Check the entire diff and generated files.**

```bash
git status --short --branch
git diff --check
git diff --check origin/main...HEAD
git diff --stat origin/main...HEAD
PYTHONPATH=core python tooling/build/build_bundle.py --check
cmp core/dist/core-bundle.json core/kapisch_core/resources/core-bundle.json
cmp core/dist/core-bundle.json tests/conformance/fixtures/v3/bundle.json
```

Expected: no whitespace errors, only intended paths and identical bundle copies. Inspect any uncommitted task changes as well as `origin/main...HEAD`.

- [ ] **Step 2: Run harness and generated-source verification.**

```bash
bun test harnesses/pi/tests/*.test.ts
bun run --cwd harnesses/pi check:generated
```

Expected: all tests and generated-source checks pass. No host invocation is required for the new report contract.

- [ ] **Step 3: Run the complete Python, core and conformance checks.**

```bash
python -m unittest discover -s tests
PYTHONPATH=core python -m unittest discover -s tests/core -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_domain.py -v
PYTHONPATH=core python -m unittest discover -s tests/conformance -v
PYTHONPATH=core python -m unittest discover -s tests/core -p test_bundle.py -v
PYTHONPATH=core python tooling/build/build_bundle.py --check
```

Expected: every command exits zero. Record the root suite separately from the dedicated core and conformance suites; the root discovery command is not a substitute for either. Investigate failures against the recorded baseline and do not weaken tests.

- [ ] **Step 4: Run plugin and packaging checks in their actual working directory.**

```bash
(
  cd plugins/kapisch &&
  python -m unittest discover -s tests/kapisch_validation &&
  PYTHONHASHSEED=1 python -m unittest tests.kapisch_validation.test_deterministic_acceptance -v &&
  PYTHONHASHSEED=8675309 python -m unittest tests.kapisch_validation.test_deterministic_acceptance -v &&
  python scripts/test_portable_package.py &&
  python scripts/validate_kapisch.py --help
)
```

Expected: plugin suites, both deterministic seeds and portable package checks pass; the validator prints help and exits zero. These are repository verification commands, not Kapisch-managed development workflows.

- [ ] **Step 5: Run the existing quality-gates wrapper.**

```bash
sh scripts/run-code-gates.sh
```

Expected: the core coverage run, LCOV generation and configured `code-gates` checks succeed. The wrapper requires `uv` and `code-gates`; report an unavailable prerequisite explicitly rather than claiming success or changing policy.

- [ ] **Step 6: Check the Windows CI job through the repository's normal CI evidence.**

The Windows profile job in `.github/workflows/quality.yml` uses Python 3.11 for the retained plugin profile. It runs from `plugins/kapisch`:

```powershell
python -m unittest discover -s tests/kapisch_validation -p test_setup_profile.py
$env:PYTHONHASHSEED='1'; python -m unittest tests.kapisch_validation.test_deterministic_acceptance -v
$env:PYTHONHASHSEED='8675309'; python -m unittest tests.kapisch_validation.test_deterministic_acceptance -v
python scripts/test_portable_package.py
```

Expected: green Windows job. Do not represent Linux execution as Windows evidence or lower the portable core's Python requirement.

- [ ] **Step 7: Record final evidence and request the owner's next authorization.**

Provide the base revision, scoped diff, new tests, complete command outcomes, independent reviewer findings and disposition, and any unresolved limitations. Keep host acceptance, merge status and tracker evidence distinct from local deterministic checks.

## Execution handoff

The owner selected native execution with `superpowers:executing-plans` and one whole-diff independent review per PR. The execution method is not an open choice. Obtain the owner's confirmation that the saved specification and plan capture the intended work before starting implementation. At each commit checkpoint wait for explicit authorization.
