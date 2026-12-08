"""What this machine has running, across every workshop it started.

``rodeo fleet`` writes one entry per lab, keyed ``<workshop>/<host id>``, as each
command learns its facts: ``provision`` the machine, ``deploy`` the zone the lab
answers for, ``dns`` the public names, ``deprovision`` its removal. ``rodeo fleet
registry`` prints it.

The index is a convenience, never a source of truth: each workshop's own
``workshop.yaml`` is authoritative, and nothing here feeds a decision. An operator
running two workshops from one laptop can still answer "what is up, and under which
names" without opening every inventory, and a stale entry is only ever noise.

Only ``rodeo fleet`` writes it. A single ``rodeo up`` has nothing to index.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

VERSION = 1
# Hostnames, regions and paths: no credentials. 0600 anyway, like everything in
# ~/.rodeo, because it maps a person's running labs.
MODE = 0o600


def registry_path() -> Path:
    """``~/.rodeo/fleet-registry.yaml``."""
    from ..paths import rodeo_fleet_registry_path

    return rodeo_fleet_registry_path()


@dataclass
class LabEntry:
    """One lab of one workshop, as this machine last saw it."""

    workshop: str
    host: str
    inventory: str = ""
    provider: str = ""
    region: str = ""
    public_ip: str = ""
    zone: str = ""          # the lab's own DNS zone (network.dns_domain on the host)
    names: dict[str, str] = field(default_factory=dict)  # public player names
    state: str = ""         # provisioned | deployed | gone
    updated: str = ""

    @property
    def key(self) -> str:
        return f"{self.workshop}/{self.host}"

    def as_dict(self) -> dict[str, Any]:
        out = {k: v for k, v in self.__dict__.items() if v not in ("", {}, None)}
        out.pop("workshop", None)
        out.pop("host", None)
        return out


def load() -> dict[str, LabEntry]:
    """Every lab this machine has recorded, keyed ``<workshop>/<host id>``.

    A registry that is missing, empty or unreadable is an empty index: an index
    nothing depends on must never be the reason a fleet command fails."""
    path = registry_path()
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, LabEntry] = {}
    for key, value in (raw.get("labs") or {}).items():
        if not isinstance(value, dict):
            continue
        workshop, _, host = str(key).partition("/")
        if not workshop or not host:
            continue
        fields = {k: v for k, v in value.items() if k in LabEntry.__dataclass_fields__}
        fields.pop("workshop", None)
        fields.pop("host", None)
        out[str(key)] = LabEntry(workshop=workshop, host=host, **fields)
    return out


def _write(entries: dict[str, LabEntry]) -> Path:
    path = registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "version": VERSION,
        "labs": {k: entries[k].as_dict() for k in sorted(entries)},
    }
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(yaml.safe_dump(body, sort_keys=False, default_flow_style=False))
    os.chmod(tmp, MODE)
    os.replace(tmp, path)
    return path


def record(workshop: str, host: str, **facts: Any) -> Path:
    """Merge what a command just learned into this lab's entry.

    Only the facts given are touched, so ``dns`` naming a lab does not erase the
    region ``provision`` recorded. Unknown keys are ignored rather than raising:
    the index must not be able to break a deploy."""
    if not workshop or not host:
        return registry_path()
    entries = load()
    key = f"{workshop}/{host}"
    entry = entries.get(key) or LabEntry(workshop=workshop, host=host)
    for name, value in facts.items():
        if name in ("workshop", "host") or name not in LabEntry.__dataclass_fields__:
            continue
        if value in ("", None, {}):
            continue
        if name == "names" and isinstance(value, dict):
            entry.names = {**entry.names, **{str(k): str(v) for k, v in value.items()}}
        else:
            entry.__dict__[name] = str(value)
    entry.updated = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entries[key] = entry
    return _write(entries)


def forget(workshop: str, hosts: list[str] | None = None) -> int:
    """Drop entries for *hosts* of *workshop* (all of them when hosts is None).

    Returns how many were dropped. Called when a lab is destroyed, so the index
    shows what is running rather than everything ever started."""
    entries = load()
    gone = [
        key for key, entry in entries.items()
        if entry.workshop == workshop and (hosts is None or entry.host in hosts)
    ]
    for key in gone:
        entries.pop(key)
    if gone:
        _write(entries)
    return len(gone)


def rows() -> list[dict[str, Any]]:
    """The index as plain rows, workshop then host, ready to print or serialize."""
    entries = load()
    return [
        {"workshop": e.workshop, "host": e.host, "state": e.state, "region": e.region,
         "public_ip": e.public_ip, "zone": e.zone, "player": e.names.get("player", ""),
         "inventory": e.inventory, "updated": e.updated}
        for e in sorted(entries.values(), key=lambda e: (e.workshop, e.host))
    ]
