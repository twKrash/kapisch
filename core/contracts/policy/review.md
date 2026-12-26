# Review policy

Review is independent judgment, not a controller-authored checklist result. For a change or revision target, bind invocation and result to the exact target, scope, base and reviewed revision, and working-tree state. For a non-diff document target, bind the named artifact collection and its stable identity, version, status, audience, and governing sources; it does not require a repository revision or changed-file inventory. Iteration review covers its declared change delta; whole-branch review covers the complete change target with fresh context. A later relevant implementation delta invalidates prior final evidence.

## Behavioral branch matrix

When the reviewed delta changes observable behaviour, both iteration and whole-branch reviews require a Behavioral branch matrix. Enumerate every observable branch, including invalid-input and pause/resume paths, in this order:

1. entry point;
2. trigger;
3. state before the transition;
4. pending or persisted state;
5. reconstructed state after resume, including inputs and what is restored, reused, recalculated, normalized, or lost;
6. authorization and policy context;
7. side effect or persistence result;
8. final public result/status;
9. regression coverage; and
10. status: `pass`, `finding`, or `unverified`.

Iteration scope covers changed behavioural entry points in the bounded delta and directly affected callers, contracts, transitions, and public outcomes. Whole-branch scope covers every changed behavioural entry point across the complete branch; a delta-only matrix is insufficient. For documentation-only work with no changed observable behaviour, do not create an artificial empty matrix; record why it is not applicable. A missing changed branch is a blocking review gap.

## Invariant evidence matrix

Produce an Invariant evidence matrix for every applicable high-risk or state, recovery, concurrency, permissions, migration, or workflow-policy whole-branch review. Each applicable row records: source claim; schema or example; normal transition; failure or cancellation; resume; consumers or policy; negative scenario; fallback or bootstrap; evidence; and status (`pass`, `finding`, or `N/A`). Every `N/A` must include its reason. The matrix is review evidence, not a substitute for branch tracing or verification.

## Review depth and evidence

Apply depth and lenses from the Risk policy. Quick is valid only when there is no production behaviour, public contract, persistent state, permission, privacy, or external-side-effect change. Standard adds affected callers/consumers, compatibility edges, negative/error paths, and regression adequacy. Deep adds adversarial negative paths, cross-boundary invariants, applicable failure/cancellation/resume, persistence, rollback, recovery, migration, concurrency, permission, privacy, audit, and operational coverage, plus every applicable matrix above. Every depth blocks a discovered P0/P1 defect.

For a change or revision target, record the target, base and reviewed revision, working-tree state, changed-file inventory, caller/consumer coverage, verification performed and omitted, coverage gaps, residual risk, and reviewer provenance. For a non-diff document target, record the artifact collection and its stable identity, version, status, audience, governing sources, claim/evidence trace, verification performed and omitted, coverage gaps, residual risk, and reviewer provenance instead of inventing Git state. A standalone review returns findings only; it cannot approve or claim final readiness. Read-only instructions alone do not prove mutation confinement. In legacy work, if reviewer identity, context, enforcement, or required target evidence is unavailable, block authority rather than silently downgrade.

A finding records stable ID, severity, confidence, location, trigger, causal relationship, impact, evidence, required fix, and required regression coverage. For a change target, cite the changed evidence edge establishing how the reviewed delta introduced, exposed, or made the behavior unsafe. For a non-diff document target, cite the exact reviewed claim and its governing source; do not invent an introduced-by-diff relationship. Use one finding per root cause. Confidence is `confirmed`, `likely`, or `question`; speculative concerns are never reported as confirmed defects.

- **P0**: immediate or highly credible catastrophic impact, such as security compromise, cross-tenant exposure, destructive data loss, or credential disclosure. Always blocks approval.
- **P1**: likely core-workflow failure, permission/isolation/invariant violation, persisted incorrect state, unrecoverable migration, or credible serious incident. Blocks approval.
- **P2**: bounded correctness, resilience, compatibility, observability, or coverage defect. Blocks when acceptance criteria are violated, no safe workaround exists, persisted incorrect state is at risk, or required regression coverage is missing.
- **P3**: non-blocking maintainability, clarity, or cleanup unless repository policy requires otherwise.

In the legacy integrated workflow, authoritative approval or readiness requires validated reviewer provenance and current target evidence: repository revision and working-tree state for change targets, or stable artifact identity/version/status and governing authority for non-diff document targets. Validator success is structural evidence only; it does not prove semantic coverage, reviewer identity, or approval. A standalone review remains advisory even when findings are empty.

## Task-first review lenses

Task-first and standalone findings, recommendations and passes are evidence, never human approval or side-effect authority. Before evaluating, establish the target identity, intended status, audience, governing sources, dependencies and available evidence. Retrieve only applicable context, follow material relationships discovered during review, and name missing or unverified inputs. General documentation and cross-document review do not depend on a Git diff.

A task-first lens is exactly one of these eight identifiers. Risk names and methods are not lens identifiers.

| Identifier | Required context and evaluation criteria | Expected evidence and escalation |
| --- | --- | --- |
| `intent_requirements` | Intended outcome, actors, boundaries, acceptance criteria, exclusions, governing requirements; challenge completeness, contradictions and unauthorized scope. | Requirement-to-behavior or requirement-to-artifact trace, counterexample or missing acceptance case. Escalate unresolved intent, authority or material scope choices. |
| `research_documentation` | Target status and audience, sources, versions, linked documents, relevant implementation, tests and observed behavior; check claims, currency, consistency and usability. | Located primary sources, compared versions, cross-document references and observed mismatches. Escalate missing authority or unverified material claims. |
| `architecture_contracts` | ADRs, interfaces, schemas, data ownership, compatibility, NFRs and dependencies; check invariants, direction, lifecycle and failure semantics. | Contract and consumer traces, boundary cases, ownership and compatibility evidence. Escalate incompatible changes, conflicting invariants or unresolved design authority. |
| `decision_readiness` | Material explicit and implicit decisions, assumptions, alternatives, constraints, consequences and remaining questions; challenge proportionality and fidelity to intent. | Decision-to-evidence trace, a viable simpler or safer alternative or why none applies, unresolved trade-offs. Escalate choices requiring human judgment; do not approve them. |
| `code_quality` | Changed implementation, callers, language and project standards, maintenance boundaries; check correctness, clarity, cohesion, concurrency and failure handling. | Located behavior and execution paths, reproducible trigger and relevant tests. Escalate material correctness, reliability or maintenance risks. |
| `security_privacy` | Trust boundaries, actors, permissions, selectors, data sensitivity, isolation and external effects; check least privilege and unauthorized paths. | Actor and resource traces, negative access evidence, isolation tests and auditability. Mark applicable restrictions; escalate security or normative violations. |
| `testing_verification` | Acceptance obligations, tests, verification strategy, failure and restart paths, available runtime evidence; check what is actually proved. | Assertions, commands and results, uncovered cases, negative checks and omissions. Escalate material unverified behavior or inadequate proof. |
| `operations_deployment` | Deployment, configuration, migration, dependencies, monitoring, recovery, rollback and support constraints; check executability and safe operation. | Operational procedures, failure simulations, migration and rollback evidence, recovery expectations. Escalate unsafe deployment, data loss or unavailable recovery guarantees. |

### Risk methods

The Risk policy still decides which of its lenses apply. Apply them as methods under these identifiers; they are not exclusive ownership boundaries.

- `behavior`: `intent_requirements`, `code_quality`.
- `api`, `compatibility`: `architecture_contracts`.
- `security`, `permissions`, `privacy`, `tenant-isolation`, `audit`: `security_privacy`.
- `data`: `architecture_contracts`, `security_privacy`.
- `concurrency`: `code_quality`, `architecture_contracts`.
- `migration`, `recovery`, `operations`: `operations_deployment`.
- `tests`: `testing_verification`.

Also apply these conditional methods where they apply: semantic consistency and invariants; dependencies and traceability; authority and ownership; temporal and lifecycle consistency; proof obligations and evidence quality; executability, feasibility and simplicity. Apply Decision Challenge to every material decision and Mutation and Side-effect Justification when relevant. Decision Challenge asks whether each explicit or embodied decision fits the requirements, evidence and invariants, and whether a viable simpler or safer alternative exists. Mutation and Side-effect Justification asks, for each write, update, deletion, state transition or external effect, whether it should happen, whose data or resource it touches, under what authority and preconditions, and what verification shows it. Requested emphasis cannot suppress material findings. Record the criteria actually used, evidence, limitations and escalation in the report.

A lens verdict is `pass`, `fail` or `inconclusive`. It states what the review found and is never rewritten by a later human decision.
