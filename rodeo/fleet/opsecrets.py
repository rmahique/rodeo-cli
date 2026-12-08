"""Secrets only the operator has, checked before a workshop is built.

A lab's plan marks some ``??key`` secrets as the operator's own — an SCC regcode, a
mirror password, the admin password a pre-built image was made with. Every host
generates the rest for itself, but these it cannot invent: ``rodeo up --yes`` stops
and says so. In a fleet that happens on every host at once, after the machines are
already running and billing.

So the operator's side checks first, from the profile's own files:

- which of them the lab asks for (:func:`rodeo.secretgen.operator_plan_secrets`)
- which are listed in ``workshop.yaml``'s ``lab.operator_secrets``, the list
  ``rodeo fleet deploy`` pushes to each host
- which of those are actually in the operator's ``~/.rodeo/secrets.yaml``

A lab that comes from git has no plan to read here: its secrets are known only once a
host has cloned it, so there is nothing to check and nothing is claimed.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import yaml

from .inventory import FleetInventory


@dataclass(frozen=True)
class OperatorSecrets:
    """What the labs ask of the operator, and what is missing.

    ``asked`` is every operator-supplied secret the lab's plan references.
    ``unlisted`` are the ones ``workshop.yaml`` does not push (``lab.operator_secrets``),
    so each host would stop and ask for them. ``unset`` are listed but absent from the
    operator's own secrets file, which ``rodeo fleet deploy`` refuses on. ``readable``
    says whether a plan could be read at all: false for a lab that comes from git."""

    asked: tuple[str, ...] = ()
    unlisted: tuple[str, ...] = ()
    unset: tuple[str, ...] = ()
    readable: bool = True

    @property
    def ok(self) -> bool:
        return not self.unlisted and not self.unset


def profile_plan(inventory: FleetInventory) -> dict[str, Any] | None:
    """The plan of the profile this workshop seeds, read locally; None when there is none
    to read (a lab that comes from git, an unknown profile, an unreadable file)."""
    if inventory.lab_source or not inventory.lab_profile:
        return None
    try:
        from ..labseed import resolve_profile_source

        raw = yaml.safe_load((resolve_profile_source(inventory.lab_profile) / "rodeo-plan.yaml").read_text())
    except (OSError, yaml.YAMLError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def check(inventory: FleetInventory, secrets: dict[str, Any] | None = None) -> OperatorSecrets:
    """What the labs need from the operator, and what is still missing.

    *secrets* defaults to the operator's own ``~/.rodeo/secrets.yaml``. Read-only: nothing
    is written, nothing is prompted, and a value is never returned — only its key."""
    plan = profile_plan(inventory)
    if plan is None:
        return OperatorSecrets(readable=False)
    from ..secretgen import operator_plan_secrets

    asked = tuple(operator_plan_secrets(plan))
    if not asked:
        return OperatorSecrets()
    listed = {str(k) for k in inventory.operator_secrets or ()}
    if secrets is None:
        from ..secretgen import secrets_path

        path = secrets_path()
        try:
            loaded = yaml.safe_load(path.read_text()) if path.exists() else {}
        except (OSError, yaml.YAMLError):
            loaded = {}
        secrets = loaded if isinstance(loaded, dict) else {}
    return OperatorSecrets(
        asked=asked,
        unlisted=tuple(k for k in asked if k not in listed),
        unset=tuple(k for k in asked if k in listed and secrets.get(k) in (None, "")),
    )


def lines(result: OperatorSecrets, inventory: FleetInventory) -> list[str]:
    """What to tell the operator: one line each, empty when there is nothing to fix."""
    if not result.readable or result.ok:
        return []
    out: list[str] = []
    if result.unlisted:
        out.append(
            f"{inventory.lab_profile} needs secrets only you have: {', '.join(result.unlisted)}. "
            "List them under lab.operator_secrets in workshop.yaml, so every lab is given them; "
            "otherwise each host stops and asks."
        )
    if result.unset:
        out.append(
            f"not in your ~/.rodeo/secrets.yaml: {', '.join(result.unset)}. "
            "Add them there (key: \"value\"); fleet deploy reads them from you, never from a lab."
        )
    return out
