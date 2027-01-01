# Windows acceptance record — 2.4.0

**Status: local component suites passed; the root suite is incomplete; CI, native Windows, live marketplace, and release acceptance are pending.** No native Windows or live marketplace result is claimed.

- Release: `2.4.0`; intended immutable tag: `v2.4.0`.
- Tested runtime SHA: `7f577e7e2569021d1d8859871ebc3047aafbc32e`.
- The SHA identifies a Git tree object, not a commit.
- Reproduce the tree from the candidate base with a temporary Git index, adding candidate source and test files while excluding `docs/superpowers/**`, `plugins/kapisch/docs/acceptance.md`, and this candidate acceptance record. Then run `git write-tree`.
- Local KAPISCH validator suite: 503 passed, 0 platform-capability skips.
- Pi harness suite (`bun test` in `harnesses/pi`): 66 passed; generated-resource and portable-package checks passed.
- Core suite: 1534 passed; conformance suite: 34 passed; CoreBundle copy check passed.
- Root suite (`python -m unittest discover -s tests`, 18 tests): incomplete. Six `test_plugin_version_policy` cases error because a local Git hook refuses their temporary commits; the hook was not bypassed. Inside a `.worktrees` checkout, the marketplace manifest test also fails because it filters out that path; it passes on a copy outside it.
- CI and native Windows/live marketplace acceptance: pending.
- Automated runtime evidence is bound to this exact source tree.
- Final release SHA: pending review, merge, and authorized release preparation.

This release adds remediation analysis guidance and an explicit standalone
direct-reply mode for the `researcher` and `architect` profiles. No behavioral
trial of either has been run.
