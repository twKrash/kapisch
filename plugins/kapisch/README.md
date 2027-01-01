# KAPISCH plugin

KAPISCH is a Codex-native workflow contract with portable agent roles, explicit
human gates, durable `.kapisch/runs/` evidence, and a read-only Python validator.
Codex continues to own agent dispatch, model selection, and sandboxing.

## Install

This plugin is distributed through the Git-backed `kapisch-local` marketplace,
not the OpenAI public Plugin Directory. After an authorized maintainer publishes
the immutable `v2.4.0` tag, install it with:

```text
codex plugin marketplace add twKrash/kapisch --ref v2.4.0
codex plugin add kapisch@kapisch-local
```

For mutable development only:

```text
codex plugin marketplace add twKrash/kapisch --ref main
codex plugin add kapisch@kapisch-local
```

The release tag is immutable; `main` is mutable. Start a fresh Codex session
after installation so `$kapisch` is available.

## Use

```text
Use $kapisch to fix the reconnect bug and add a regression test.
Use $kapisch with DURABLE end-to-end execution for this approved plan.
Use $kapisch to review my current branch before I open a PR.
```

New durable runs live under `.kapisch/runs/<task-id>/`. Add `.kapisch/` to the
consumer repository's `.gitignore`.

For agents invoking bundled scripts from another working directory, derive the
plugin root from the loaded KAPISCH skill path; see the
[internal script usage guide](skills/kapisch/references/internal-scripts.md).
Do not resolve `scripts/` relative to the consumer repository's CWD.

## Optional profiles

The templates in `agents/` are not activated by plugin installation. First
inspect a fresh target, then explicitly install it:

```text
python <plugin-root>/scripts/setup_profile.py --role reviewer --project-dir <consumer-repository>
python <plugin-root>/scripts/setup_profile.py --all --project-dir <consumer-repository> --profile-set balanced --install
python <plugin-root>/scripts/setup_profile.py --all --project-dir <consumer-repository> --profile-set quality --install
python <plugin-root>/scripts/setup_profile.py --all --project-dir <consumer-repository> --profile-set budget --install
```

`profile_state_version = 1` is the current local-state schema, not the plugin
version. New installs default to `balanced`; select `quality` or `budget` only
when intended. Same-set or changed-routing/profile-set updates are detected but
require explicit replacement:

```text
python <plugin-root>/scripts/setup_profile.py --all --project-dir <consumer-repository> --profile-set budget
python <plugin-root>/scripts/setup_profile.py --all --project-dir <consumer-repository> --profile-set budget --install --replace-managed
```

Setup refuses drift and identity/catalog collisions. Unsupported legacy state is
diagnostic-only: it receives no automatic migration or cleanup. Use the
[Manual cleanup procedure](docs/compatibility.md#legacy-profile-cleanup), then
inspect and install again. Removing the plugin and removing optional profiles
are separate operations; plugin removal does not remove profiles, and profile
removal is a deliberate user action.

See [profile sets](docs/profile-sets.md) for routing, replacement, recovery, and
legacy outcomes.

## Validator

The validator uses only the Python 3.11 standard library. It reads graph-free
advisory state, content-addressed architecture snapshots and promotion plans,
and durable TOML execution evidence; it never dispatches agents, writes
artifacts, invokes Git, or grants approval. Advisory acceptance is not execution
authority: graph promotion requires a separately approved, content-addressed
plan bound to accepted snapshots and reviewed decision dependencies.

```text
python -m pip install <plugin-root>
kapisch-validate --task-dir <consumer-repository>/.kapisch/runs/example --format json
python <plugin-root>/scripts/validate_kapisch.py --task-dir <consumer-repository>/.kapisch/runs/example
```

KAPISCH-owned generated artifacts use a documented deterministic write
contract while compatible historical inputs remain readable. See
[deterministic artifacts](docs/deterministic-artifacts.md) for the portable,
exact-evidence, and machine-local boundaries.

## Compatibility

Version-1 through version-4 durable manifests remain readable. Version-4
snapshots include a derived controller view; version-3 runs migrate to version 4
only through the explicit copy-and-validate command. Older
`.planning/task-workflow/<task-id>/` runs remain read-only inputs and migrate
only through the explicit approved command:

```text
python <plugin-root>/scripts/migrate_legacy_run.py --project-dir <consumer-repository> --task-id <task-id> --approve
```

Windows 11 with Codex Desktop and WSL2 remains the live release baseline.
PR #44's native Windows `windows-profile-setup` check passed for implementation
head `25818d8`; checks for the 2.4.0 candidate are pending. Live no-WSL support
is not yet claimed.
See [compatibility.md](docs/compatibility.md).

## Development checks

Run these maintainer checks from the plugin root:

```text
python -m unittest discover -s tests/kapisch_validation
python scripts/test_portable_package.py
python scripts/validate_kapisch.py --help
```

From the repository root, also run `python -m unittest discover -s tests` and
`git diff --check`.

## More documentation

- [Public workflow contract](skills/kapisch/SKILL.md)
- [Deterministic generated-artifact contract](docs/deterministic-artifacts.md)
- [Acceptance status](docs/acceptance.md)
- [2.4.0 candidate acceptance record](docs/acceptance-windows-v2.4.0.md)
- [2.3.1 candidate acceptance record](docs/acceptance-windows-v2.3.1.md)
- [Windows 2.3.0 candidate acceptance record](docs/acceptance-windows-v2.3.0.md)
- [Durable-run legacy migration and profile compatibility](docs/compatibility.md)
- [Profile sets and switching](docs/profile-sets.md)
- [Changelog](CHANGELOG.md)
- [Contributing](CONTRIBUTING.md)
- [Change 7 execution history and acceptance plan](docs/change-7-execution-plan.md)

## License

Apache-2.0. See [LICENSE](LICENSE).
