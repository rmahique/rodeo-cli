"""`rodeo fleet player-setup`: install the rodeo player on every lab host.

Runs ``rodeo player setup`` on each host over the fleet's SSH (as root, like
every fleet step). The access links never come back to the terminal: they
stay root-only on each host and reach students through
``rodeo fleet portal publish``.

What the player shows comes from the lab profile's ``player.yaml``. A profile
with a track needs ``--track-ref`` (the commit to pin); one without a track
(instructions on a web guide, or none) needs nothing more. Labs that come from
git (``lab.source``) are read on each host instead, so they need neither.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from ..config import ConfigError
from ..player.runner import check_timeout_ok
from .fanout import fanout
from .inventory import FleetHost, FleetInventory, player_id
from .ssh_exec import run_remote

_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SETUP_TIMEOUT = 1200.0


@dataclass(frozen=True)
class PlayerSetupRow:
    id: str
    ok: bool
    player: str = ""        # https://<name>/ (no token)
    chapters: int = 0
    error: str = ""         # last lines of stderr, never stdout (it holds the link)
    # The UI keys this host ended up serving. A lab read on the host (lab-in-a-box, or one
    # cloned from git) only says what it serves once it is up, so these are what
    # `rodeo fleet up` publishes names for after the player is installed.
    ui_keys: tuple[str, ...] = ()


def player_profile(inventory: FleetInventory):  # -> PlayerProfile
    """The lab profile's player.yaml, or a ConfigError that says what to do."""
    from ..player.profile import ProfileError, has_profile, load

    name = inventory.lab_profile or ""
    if not has_profile(name):
        raise ConfigError(
            f"lab profile {name or '(none)'!r} has no player.yaml, so the student UI does not know "
            "what to show. Add rodeo/data/examples/<profile>/player.yaml, or set `player: false` "
            "in workshop.yaml for a fleet without the student UI.")
    try:
        return load(name)
    except ProfileError as exc:
        raise ConfigError(str(exc)) from exc


def setup_argv(inventory: FleetInventory, host: FleetHost, track_ref: str | None,
               check_timeout: int | None = None) -> list[str]:
    argv = ["rodeo", "player", "setup", "--json"]
    if track_ref:
        argv += ["--track-ref", track_ref]
    from ..player.profile import DEFAULT_PROFILE

    if reads_its_own_lab(inventory):
        # The lab says what it shows. Naming a profile here would show that profile's UIs
        # instead: rodeo player setup reads the lab only when no profile with a player.yaml
        # is named (rodeo.commands.player_cmd), and lab.profile may be there just to size
        # the hosts.
        argv += ["--chapters", str(inventory.lab_dir)]
    elif inventory.lab_profile != DEFAULT_PROFILE:
        # Only a non-default profile is named, so a host on an older rodeo keeps
        # working for virt-rodeo.
        argv += ["--profile", str(inventory.lab_profile)]
    if check_timeout is not None:
        argv += ["--check-timeout", str(check_timeout_ok(check_timeout))]
    if inventory.player is not None:
        pid = player_id(host)
        if not pid:
            raise ConfigError(f"{host.id}: no labels.player_id (run `rodeo fleet dns` first)")
        argv += ["--domain", inventory.player.domain, "--label", pid, "--tls-stdin"]
    return argv


def _one(inventory: FleetInventory, host: FleetHost, track_ref: str | None, tls_pem: str | None,
         check_timeout: int | None = None) -> PlayerSetupRow:
    try:
        argv = setup_argv(inventory, host, track_ref, check_timeout)
    except ConfigError as exc:
        return PlayerSetupRow(host.id, False, error=str(exc))
    # The certificate key goes over the SSH session's stdin, never argv or a file.
    res = run_remote(inventory, host, argv, timeout=SETUP_TIMEOUT, stdin=tls_pem)
    if not res.ok:
        return PlayerSetupRow(host.id, False, error=(res.stderr or "").strip()[-300:] or f"exit {res.rc}")
    try:
        out = json.loads(res.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return PlayerSetupRow(host.id, False, error="setup printed no result")
    uis = out.get("uis") or []
    keys = tuple(str(u.get("key", "")) for u in uis if isinstance(u, dict) and u.get("key"))
    return PlayerSetupRow(host.id, True, player=str(out.get("player", "")),
                          chapters=int(out.get("chapters", 0)), ui_keys=keys)


def from_git(inventory: FleetInventory) -> bool:
    """Whether the labs clone their content (``lab.source``) instead of being seeded from
    ``lab.profile``. Each host then reads its own lab for what the player shows
    (:mod:`rodeo.player.fromplan`), so the profile's ``player.yaml`` does not describe it and
    is not required here; the profile only sizes the instances."""
    return bool(inventory.lab_source)


def reads_its_own_lab(inventory: FleetInventory) -> bool:
    """Whether each host reads the lab itself for what the player shows, rather than a
    bundled profile's ``player.yaml``.

    Two cases: a lab that comes from git (:func:`from_git`), and a profile that has no
    ``player.yaml`` at all — a lab-in-a-box lab, or a rodeo built in the Rodeo Builder.
    The host then prefers the lab's own ``player.yaml`` and otherwise derives one from
    its plan (:mod:`rodeo.player.fromplan`), which is why :func:`setup_argv` hands it the
    lab directory instead of naming a profile."""
    from ..player.profile import has_profile

    return from_git(inventory) or not has_profile(inventory.lab_profile or "")


def unpublished_ui_keys(inventory: FleetInventory, rows: list[PlayerSetupRow]) -> tuple[str, ...]:
    """The UI keys the hosts reported that the names already published do not cover.

    Empty when the workshop has no player zone, when no host answered, or when the keys
    were known before the deploy (a profile with a ``player.yaml``, or one whose own files
    were derived from). Only a lab read on its host reaches here with something to add."""
    from .dns import ui_keys

    if inventory.player is None:
        return ()
    known = set(ui_keys(inventory))
    found = {k for row in rows if row.ok for k in row.ui_keys}
    return tuple(sorted(found - known))


def require_track_ref(inventory: FleetInventory, track_ref: str | None) -> str | None:
    """The pin a track needs, checked; None for a profile without a track, and for a lab
    the host reads itself: its chapters come with the lab, not from a track."""
    if reads_its_own_lab(inventory):
        return None
    prof = player_profile(inventory)
    if not prof.track_repo:
        return None
    if not (track_ref and _SHA_RE.match(track_ref)):
        raise ConfigError(f"lab profile {prof.name} has a track: give --track-ref <commit SHA, "
                          "40 hex> to pin it")
    return track_ref


def require_safe_student_access(inventory: FleetInventory) -> None:
    """A profile that gives the student libvirt gives them root on their host in
    practice: refuse unless every host has its own root key (per_host_ssh_key),
    so that root on one lab opens no other.

    A lab the host reads itself is not described by a bundled player.yaml, and a player
    derived from the lab never gives the student libvirt (:mod:`rodeo.player.fromplan`), so
    there is nothing to check."""
    from ..ssh_key import per_host_ssh_key

    if reads_its_own_lab(inventory):
        return
    prof = player_profile(inventory)
    if prof.student_libvirt and inventory.provider and not per_host_ssh_key(inventory.provider):
        raise ConfigError(
            f"lab profile {prof.name} gives students libvirt (root-equivalent on their host): "
            "set provider.per_host_ssh_key: true before provisioning, so root on one lab "
            "opens no other")


def fleet_player_setup(inventory: FleetInventory, *, track_ref: str | None = None, concurrency: int = 8,
                       check_timeout: int | None = None) -> list[PlayerSetupRow]:
    track_ref = require_track_ref(inventory, track_ref)
    require_safe_student_access(inventory)
    if check_timeout is not None:
        try:
            check_timeout_ok(check_timeout)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
    if not inventory.hosts:
        raise ConfigError("no hosts in the inventory (run `rodeo fleet provision` first)")
    tls_pem = None
    if inventory.player is not None:
        from .cert import bundle_for_push

        tls_pem = bundle_for_push(inventory.player.domain, inventory.player.staging)
    return fanout(inventory.hosts, lambda h: _one(inventory, h, track_ref, tls_pem, check_timeout),
                  concurrency=concurrency)
