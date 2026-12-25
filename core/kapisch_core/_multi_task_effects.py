"""Uncertain remote effects: their shape, what releases one, and replay of releases.

An attempt may report that a remote operation possibly happened. Only an adapter
observation or an exact human authorization releases it. Neither permits any attempt
to perform or repeat a remote operation.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from pathlib import PurePosixPath
from typing import Any

from ._multi_task_store import Attempt, RunPaths, Stored, TaskRecords, slot_number
from ._protocol_formats import is_capability_supported
from ._task_artifacts import ContractError
from ._task_decisions import _DecisionRecord

INVALID_OBSERVATION = "invalid effect observation record"
UNKNOWN_EFFECT = "observation does not name a reported uncertain effect"
QUERY_UNSUPPORTED = "adapter does not declare authoritative_effect_query"
ALREADY_RETRIED = "observation names an attempt that was already retried"
UNRESOLVED_EFFECT = "attempt has an unresolved remote effect"
INVALID_RELEASE = "retry does not bind the releases of its predecessor's effects"

# Optional fields: a result reports effects, the retry that follows binds releases.
_UNCERTAIN_EFFECTS = "uncertain_effects"
_EFFECT_RELEASES = "effect_releases"
_EFFECT_FIELDS = frozenset({"operation", "target"})
_QUERY_CAPABILITY = "authoritative_effect_query"
_OUTCOMES = ("occurred", "not_occurred")
_OBSERVATION_TEXTS = frozenset(
    {"run_id", "result_ref", "result_digest", "source"} | _EFFECT_FIELDS
)
_OBSERVATION_FIELDS = _OBSERVATION_TEXTS | {"outcome", "capabilities"}


def _is_text(value: Any) -> bool:
    return type(value) is str and bool(value.strip())


def valid_effects(value: Any) -> bool:
    """A non-empty list of distinct ``{operation, target}`` objects."""
    if not isinstance(value, list) or not value:
        return False
    if not all(
        isinstance(item, dict)
        and set(item) == _EFFECT_FIELDS
        and all(_is_text(text) for text in item.values())
        for item in value
    ):
        return False
    return len({(item["operation"], item["target"]) for item in value}) == len(value)


def reported_effects(result: Stored | None) -> list[dict[str, str]]:
    """The uncertain effects of a validated result; absence means none reported."""
    return [] if result is None else result.record.get(_UNCERTAIN_EFFECTS, [])


def authorization_request(result: Stored, effect: dict[str, str]) -> dict[str, str]:
    """The exact ``subject`` and ``scope`` a releasing authorization must carry."""
    return {
        "subject": f"uncertain effect in {result.ref} sha256:{result.digest}",
        "scope": json.dumps(effect, sort_keys=True),
    }


def _binding(stored: Stored | _DecisionRecord) -> dict[str, str]:
    return {"ref": stored.ref, "digest": stored.digest}


def _authorizations(
    result: Stored, effect: dict[str, str], decisions: dict[str, _DecisionRecord]
) -> list[_DecisionRecord]:
    """Decisions whose type, reply and binding release this effect, by decision id."""
    expected = {
        "decision_type": "external_effect_authorization",
        "answer": "authorize",
        **authorization_request(result, effect),
    }
    matching = [
        record
        for record in decisions.values()
        if all(record.decision.get(key) == value for key, value in expected.items())
    ]
    return sorted(matching, key=lambda record: record.decision["decision_id"])


def _candidates(
    attempt: Attempt, decisions: dict[str, _DecisionRecord]
) -> list[list[tuple[str | None, dict[str, str]]]]:
    """Per reported effect, in order, the evidence for it as (decision id, binding).

    An observation is the only candidate for its effect: it is always preferred, and
    none is accepted after a retry, so a retry that does not bind it is not ours.
    """
    if attempt.result is None:
        return []
    observed = {slot_number(stored): stored for stored in attempt.observations}
    return [
        [(None, _binding(observed[position]))]
        if position in observed
        else [
            (record.decision["decision_id"], _binding(record))
            for record in _authorizations(attempt.result, effect, decisions)
        ]
        for position, effect in enumerate(reported_effects(attempt.result), start=1)
    ]


def releases(
    attempt: Attempt,
    decisions: dict[str, _DecisionRecord],
    superseded: Collection[str],
) -> list[dict[str, str] | None]:
    """Per reported effect, in order, the evidence that releases it, or ``None``.

    The observation if there is one, else the lowest authorization not superseded.
    """
    return [
        next((bound for key, bound in options if key not in superseded), None)
        for options in _candidates(attempt, decisions)
    ]


def check_observation_shape(run: RunPaths, record: dict[str, Any]) -> None:
    """Exact fields and basic types, before the result it names is looked up."""
    capabilities = record.get("capabilities")
    if (
        set(record) != _OBSERVATION_FIELDS
        or not all(_is_text(record[key]) for key in _OBSERVATION_TEXTS)
        or record["run_id"] != run.run_id
        or record["outcome"] not in _OUTCOMES
        or not isinstance(capabilities, dict)
        or not set(capabilities) <= {_QUERY_CAPABILITY}
    ):
        raise ContractError(INVALID_OBSERVATION)


def names_result(record: dict[str, Any], result: Stored | None) -> bool:
    return result is not None and (record["result_ref"], record["result_digest"]) == (
        result.ref,
        result.digest,
    )


def observed_position(attempt: Attempt, record: dict[str, Any]) -> int:
    """The 1-based position of the effect a well-shaped observation of it names."""
    effect = {key: record[key] for key in _EFFECT_FIELDS}
    effects = reported_effects(attempt.result)
    if not names_result(record, attempt.result) or effect not in effects:
        raise ContractError(UNKNOWN_EFFECT)
    if not is_capability_supported(record["capabilities"].get(_QUERY_CAPABILITY)):
        raise ContractError(QUERY_UNSUPPORTED)
    return effects.index(effect) + 1


def validate_observations(run: RunPaths, tasks: dict[str, TaskRecords]) -> None:
    """Every stored observation is valid and sits in the slot of the effect it names."""
    for task_id, records in tasks.items():
        for attempt in records.attempts:
            for stored in attempt.observations:
                try:
                    check_observation_shape(run, stored.record)
                    position = observed_position(attempt, stored.record)
                except ContractError as exc:
                    raise ContractError(f"{INVALID_OBSERVATION}: {task_id}") from exc
                if position != slot_number(stored):
                    raise ContractError(f"{INVALID_OBSERVATION}: {task_id}")


def _valid_releases(
    claim: Stored, previous: Attempt | None, decisions: dict[str, _DecisionRecord]
) -> bool:
    allowed = [] if previous is None else _candidates(previous, decisions)
    if not allowed:
        return _EFFECT_RELEASES not in claim.record
    given = claim.record.get(_EFFECT_RELEASES)
    return (
        isinstance(given, list)
        and len(given) == len(allowed)
        and all(
            entry in [bound for _, bound in options]
            for entry, options in zip(given, allowed)
        )
    )


def validate_releases(
    tasks: dict[str, TaskRecords], decisions: dict[str, _DecisionRecord]
) -> None:
    """Every claim binds evidence for exactly the effects its predecessor reported.

    The stored binding is checked, never compared with the release ``releases`` would
    choose today, so evidence published later cannot invalidate a claim.
    """
    for task_id, records in tasks.items():
        previous = None
        for attempt in records.attempts:
            if not _valid_releases(attempt.claim, previous, decisions):
                raise ContractError(f"{INVALID_RELEASE}: {task_id}")
            previous = attempt


def release_decision_ids(claim: Stored) -> set[str]:
    """Ids of the decisions a validated claim consumed: ``effect_releases`` and
    the direction of its ``review_remediation``."""
    named = [e["ref"] for e in claim.record.get(_EFFECT_RELEASES, [])]
    if fix := claim.record.get("review_remediation"):
        named.append(fix["decision"]["ref"])
    refs = map(PurePosixPath, named)
    return {ref.stem for ref in refs if ref.parent.name == "decisions"}
