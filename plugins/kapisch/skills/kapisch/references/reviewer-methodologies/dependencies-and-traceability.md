# Dependencies and traceability

**Load when:** the target depends on, produces, or is consumed by other artifacts, domains, implementation, or verification.

**Retrieve:** governing requirements, identified producers and consumers, dependency and sequencing statements, relevant code/tests, domain boundaries, acceptance criteria, and verification obligations.

**Check:** missing/incorrect dependencies and cross-domain effects; requirement-to-design and design-to-plan traceability; plan-to-implementation coverage; implementation-to-test/observed-verification coverage; explicit producers for consumed artifacts; and each acceptance/verification obligation. Check whether downstream consumers can rely on the claimed output and lifecycle.

## Producer/consumer invariant symmetry

When a change affects persisted records or their readers, trace each affected record from publication to every consumer that relies on it, including cold restart. For each invariant, identify the producer guarantee, the corresponding reader check before use, and any contract-backed reason for a difference.

- Check field constraints (valid identities, required and forbidden fields by mode) and collection invariants (unique paths, conflicting entries). Include guarantees implicit in how producers construct data.
- Reconstruct cross-record authorization from the original bindings, including task scope, dependency lineage and gate issues. A later revision, removal or cleared gate must not legitimize an invalid earlier action.
- Separate live-only checks from durable facts. Never require replay to inspect a mutable workspace or re-run external effects. Respect the record's version and documented compatibility rules.

Challenge each material gap with a minimal inconsistent record and a valid control. Keep unrelated references and digests consistent so the intended check is reached. Trace whether the reader rejects it before granting authority, releasing resources or accepting completion. Report the first unsafe consumer, consequence and regression case. Distinguish reproduced behavior from static analysis.

**Report:** show the evidenced edge, its source and consumer, or the missing edge and consequence. Distinguish missing documentation from a proven missing dependency; do not assume an artifact or producer exists without evidence.
