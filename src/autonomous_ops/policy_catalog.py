"""Deterministic, version-aware retrieval for the small fictional policy corpus."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

from autonomous_ops.models import (
    Policy,
    PolicyQuery,
    PolicyReference,
    PolicyResolution,
    PolicyResolutionStatus,
)


class DuplicatePolicyVersion(ValueError):
    """A policy ID/version pair must have exactly one authoritative document."""


class PolicyCatalog:
    """Resolve exactly one policy by market, currency, and effective timestamp."""

    def __init__(self, policies: Iterable[Policy]):
        documents = tuple(policies)
        seen: set[tuple[str, str]] = set()
        for policy in documents:
            key = (policy.policy_id, policy.version)
            if key in seen:
                raise DuplicatePolicyVersion(f"duplicate policy ID/version: {key[0]}@{key[1]}")
            seen.add(key)
        self._policies = documents

    @property
    def documents(self) -> tuple[Policy, ...]:
        return self._policies

    @classmethod
    def from_directory(cls, directory: str | Path) -> "PolicyCatalog":
        root = Path(directory)
        if not root.is_dir():
            raise FileNotFoundError(f"policy directory does not exist: {root}")
        policy_files = sorted(root.glob("*.json"))
        policies: list[Policy] = []
        for path in policy_files:
            payload = json.loads(path.read_text(encoding="utf-8"))
            policy = Policy.model_validate(payload)
            if policy.source_ref != path.relative_to(root.parent).as_posix():
                raise ValueError(f"policy source_ref does not match catalog path: {path.name}")
            policies.append(policy)
        return cls(policies)

    def resolve(self, query: PolicyQuery) -> PolicyResolution:
        if not isinstance(query, PolicyQuery):
            raise TypeError("query must be a PolicyQuery")
        applicable = tuple(
            policy
            for policy in self._policies
            if query.market in policy.markets
            and query.currency == policy.currency
            and query.as_of >= policy.effective_from
            and (policy.effective_until is None or query.as_of < policy.effective_until)
        )
        sources = tuple(
            PolicyReference(
                policy_id=policy.policy_id,
                version=policy.version,
                source_ref=policy.source_ref,
                snapshot_hash=policy.content_hash(),
            )
            for policy in applicable
        )
        if not applicable:
            return PolicyResolution(status=PolicyResolutionStatus.NO_MATCH, query=query)
        if len(applicable) > 1:
            return PolicyResolution(
                status=PolicyResolutionStatus.CONFLICT,
                query=query,
                sources=sources,
            )
        return PolicyResolution(
            status=PolicyResolutionStatus.RESOLVED,
            query=query,
            policy=applicable[0],
            sources=sources,
        )


def load_default_policy_catalog() -> PolicyCatalog:
    policy_dir = Path(__file__).resolve().parents[2] / "policies"
    return PolicyCatalog.from_directory(policy_dir)
