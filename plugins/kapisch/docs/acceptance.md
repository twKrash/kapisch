# Acceptance status

Automated tests establish package and contract behavior. Live acceptance
separately proves marketplace resolution, session discovery, named-agent
dispatch, durable execution, and the installed public validator.

## Current matrix

| Surface | Status | Evidence |
| --- | --- | --- |
| Marketplace layout and canonical plugin source | passed | root `tests/test_marketplace.py` |
| Portable package and validator | passed | `scripts/test_portable_package.py` and `tests/kapisch_validation` |
| 2.4.0 remediation-analysis candidate | Component suites passed and the root suite is incomplete against tested runtime tree `7f577e7e2569021d1d8859871ebc3047aafbc32e`; CI, native Windows, live marketplace, and final release SHA pending | [2.4.0 candidate record](acceptance-windows-v2.4.0.md) |
| 2.3.1 agent-script invocation candidate | Local tests passed against tested runtime tree `66234d7e3d98bbba25d7c61cf65b1c889494cee4`; CI, native Windows, live marketplace, and final release SHA pending | [2.3.1 candidate record](acceptance-windows-v2.3.1.md) |
| 2.3.0 standalone-review candidate | Local tests passed against tested runtime tree `594cb899b855ef3489204a26885ee3595eefde27`; CI, native Windows, live marketplace, and final release SHA pending | [2.3.0 candidate record](acceptance-windows-v2.3.0.md) |
| 2.2.0 graph-free advisory candidate | CI passed for tested runtime tree `1c2631f2c4e691d436d3822e8a0bafd02a91d651` on push and PR runs; final release SHA pending | [2.2.0 candidate record](acceptance-windows-v2.2.0.md), [PR #44 checks](https://github.com/twKrash/kapisch/pull/44/checks) |
| 2.1.0 deterministic-artifact candidate (prior candidate) | passed for tested runtime tree `804957019eaee45116201202d463dc9f7345b312`; final release SHA pending | [2.1.0 Windows record](acceptance-windows-v2.1.0.md) |
| 2.0.0 local-profile compatibility candidate | historical automated pass for tested runtime tree `ab0f00708d4baee9ebb8b81005d6f2e3a92c6daa` | [2.0.0 Windows record](acceptance-windows-v2.0.0.md) |
| Unix-like release 1.0.0 | historical complete | [historical runtime record](acceptance-runtime.md) |
| Windows 11 Desktop + WSL2 release baseline | historical complete | [1.0.1 Windows record](acceptance-windows-v1.0.1.md) |
| 1.0.1 exact release SHA and remote tag | historical complete | [1.0.1 Windows record](acceptance-windows-v1.0.1.md) |
| Pre-2.0 Windows/release candidate rows | historical | prior acceptance records |
| Native Windows without WSL | PR #44 automated `windows-profile-setup` passed on corrected head `1c2631f2c4e691d436d3822e8a0bafd02a91d651`; live flow not claimed | [PR #44 Windows check](https://github.com/twKrash/kapisch/actions/runs/36362504465) |
| OpenAI public Plugin Directory | out of scope | Git-backed `kapisch-local` is the distribution path |

## Automated acceptance

Run from the plugin directory:

```text
python -m unittest discover -s tests/kapisch_validation
python scripts/test_portable_package.py
```

Run from the repository root:

```text
python -m unittest discover -s tests
git diff --check
```

Project-understanding procedures, role boundaries, handoffs, and independent
review remain covered by the contract acceptance suite.

## Latest CI evidence — 2.2.0 candidate

Tested runtime SHA: `1c2631f2c4e691d436d3822e8a0bafd02a91d651`.

| Workflow run | Event | Result |
| --- | --- | --- |
| [36362502034](https://github.com/twKrash/kapisch/actions/runs/36362502034) | push | `ci` and `windows-profile-setup`: PASS |
| [36362504465](https://github.com/twKrash/kapisch/actions/runs/36362504465) | pull_request | `ci` and `windows-profile-setup`: PASS |

Both workflows passed on the corrected branch head, including the authority
validation fixes and synchronized 2.2.0 metadata. Native Windows evidence is
automated only; no live no-WSL marketplace flow is claimed.

### Historical 2.1.0 CI evidence

Tested runtime SHA: `804957019eaee45116201202d463dc9f7345b312`

CI workflow: `34728390116`

| Check | Status |
| --- | --- |
| Linux CI | PASS |
| Windows `windows-profile-setup` | PASS |

The Linux workflow completed 17 root tests, 434 plugin tests, and 434 copied
portable-package tests: 885 passed, 0 platform-capability skips. Both explicit
deterministic-acceptance seed runs also passed. Native Windows completed 70
profile tests, both six-test deterministic seed runs, and the 434-test portable
suite with 6 platform-capability skips.

The suites cover canonical output bytes, path relocation, exact-evidence digest
sensitivity, strict manifest versions, lifecycle and previous-snapshot
compatibility, reviewer invocation evidence, legacy durable-run migration,
profile identity and drift, presentation themes, delegation records, installed
console-command discovery, and the canonical marketplace source. The 2.0.0
profile boundary remains: current schema replacement and recovery are covered,
while unsupported legacy state is rejected without mutation.

## Live acceptance boundary

A release flow uses a new authenticated `CODEX_HOME`, an unrelated clean
consumer repository, and a marketplace reference pinned to one full commit SHA.
It must prove marketplace resolution, all six optional profile installs, a fresh
durable `$kapisch` task, independent review and final readiness, a separate
read-only reviewer, and the installed `kapisch-validate` command returning `[]`.

The 1.0.0 Linux and 1.0.1 Windows Desktop + WSL2 flows are historical evidence.
The 2.2.0 PR #44 native-Windows result is automated CI evidence, not a live
no-WSL support claim. Both `ci` and `windows-profile-setup` passed on corrected
head `1c2631f2c4e691d436d3822e8a0bafd02a91d651`.

## Delegation boundary

Read-only `repository-read` and `external-read` delegation records are
supported for version-3 durable graphs. Delegated `external-write` and
`destructive` routes fail closed. No acceptance result authorizes installation,
authentication, commit, push, publication, sending, or destructive work.
