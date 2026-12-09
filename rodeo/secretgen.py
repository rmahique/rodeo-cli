"""Shared secret generation for init / generate / up.

One place that knows how to make a Rancher-valid password, a cluster join
token, and how to write (or reuse) ~/.rodeo/secrets.yaml. Commands import these
helpers instead of each rolling their own, so the rules stay in sync.
"""
from __future__ import annotations

import re
import secrets
import stat
import string
from pathlib import Path

from .paths import rodeo_secrets_path


def secrets_path() -> Path:
    """Default secrets location (invoking user's ~/.rodeo, sudo-safe)."""
    return rodeo_secrets_path()


def random_password(length: int = 16) -> str:
    """Random password that satisfies Rancher complexity (upper+lower+digit, 12+ chars)."""
    alphabet = string.ascii_letters + string.digits
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        if (any(c.isdigit() for c in pw) and any(c.isupper() for c in pw)
                and any(c.islower() for c in pw)):
            return pw


STRONG_PASSWORD_MIN_LENGTH = 16


def is_strong_password(pw: str) -> bool:
    """Strong enough to sit on an internet-facing login (``student_access: open``).

    16+ characters with upper, lower and digit. Every password
    :func:`random_password` generates passes; the check exists for hand-set
    ones (``rodeo set-password``).
    """
    return (
        len(pw) >= STRONG_PASSWORD_MIN_LENGTH
        and any(c.isupper() for c in pw)
        and any(c.islower() for c in pw)
        and any(c.isdigit() for c in pw)
    )


def gen_token() -> str:
    """Random Harvester cluster join token."""
    return secrets.token_urlsafe(24)


def write_secrets_file(path: Path, password: str, token: str,
                       gitea_password: str | None = None) -> None:
    """Write ~/.rodeo/secrets.yaml (chmod 600) with explicit per-service passwords + token.

    One shared ``password`` covers every VM-console/admin credential across all
    profiles (harvester-* and suse-edge alike) — same convention as
    ``harvester_os_password``/``harvester_admin_password``/``rancher_admin_password``.
    ``rancher_vm_password`` is suse-edge's OS console password for the Rancher/EIB
    VMs; without it here, ``??rancher_vm_password`` in that profile's plan never
    resolves and the deploy fails closed on a missing secret.
    ``gitea_admin_password`` is always distinct: Gitea is player-reachable.
    """
    from .redact import register_secret

    gitea = gitea_password or random_password()
    while gitea == password:
        gitea = random_password()
    register_secret(password)
    register_secret(gitea)
    register_secret(token)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# ~/.rodeo/secrets.yaml — kept out of version control\n"
        "#\n"
        "# harvester_os_password    — OS console (rancher user SSH/TTY)\n"
        "# harvester_admin_password — Harvester web UI admin account\n"
        "# rancher_admin_password   — Rancher web UI admin account\n"
        "# rancher_vm_password      — OS console for suse-edge's Rancher/EIB VMs\n"
        "# gitea_admin_password     — Gitea admin (must differ from Rancher)\n"
        "# harvester_token          — cluster join token (shared by all nodes)\n"
        f'harvester_os_password: "{password}"\n'
        f'harvester_admin_password: "{password}"\n'
        f'rancher_admin_password: "{password}"\n'
        f'rancher_vm_password: "{password}"\n'
        f'gitea_admin_password: "{gitea}"\n'
        f'harvester_token: "{token}"\n'
    )
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 0600


def update_admin_passwords(path: Path, new_password: str, keys: set[str]) -> None:
    """Rewrite only the given service-password keys in an existing secrets.yaml.

    Used by 'rodeo set-password' to rotate the Harvester/Rancher dashboard
    passwords without touching harvester_os_password, rancher_vm_password,
    harvester_token, gitea_admin_password, or any comments/custom lines —
    write_secrets_file() rewrites the whole file to one shared password and
    would silently drop fields like gitea_admin_password that it doesn't know
    about.
    """
    from .redact import register_secret

    register_secret(new_password)
    lines = path.read_text().splitlines(keepends=True)
    out = []
    for line in lines:
        key = line.split(":", 1)[0].strip()
        if key in keys:
            out.append(f'{key}: "{new_password}"\n')
        else:
            out.append(line if line.endswith("\n") else line + "\n")
    path.write_text("".join(out))
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 0600


def read_secrets_file(path: Path | None = None) -> tuple[str | None, str | None]:
    """Return (password, token) parsed from an existing secrets file, or (None, None)."""
    path = path or secrets_path()
    password = token = None
    try:
        for line in path.read_text().splitlines():
            if line.startswith("harvester_os_password:"):
                password = line.split(":", 1)[1].strip().strip("\"'")
            elif line.startswith("harvester_token:"):
                token = line.split(":", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return password, token


def ensure_secrets_file(path: Path | None = None, force: bool = False) -> tuple[str, str, bool]:
    """Make sure a usable secrets file exists. Return (password, token, created).

    Reuses existing values unless ``force``. Generates and writes fresh ones when
    missing (or unparseable). This is the silent, file-based path that lets deploy
    read ``??key`` placeholders with no env vars and no ``sudo -E``.
    """
    path = path or secrets_path()
    if path.exists() and not force:
        password, token = read_secrets_file(path)
        if password and token:
            _ensure_gitea_admin_password(path)
            return password, token, False
    password = random_password()
    token = gen_token()
    write_secrets_file(path, password, token)
    return password, token, True


def _ensure_gitea_admin_password(path: Path) -> None:
    """Append a distinct gitea_admin_password when an older secrets file lacks one."""
    have = _read_secrets(path)
    if have.get("gitea_admin_password") not in (None, ""):
        return
    rancher = str(have.get("rancher_admin_password") or have.get("harvester_os_password") or "")
    gitea = random_password()
    while rancher and gitea == rancher:
        gitea = random_password()
    append_secret(path, "gitea_admin_password", gitea)


def plan_secret_keys(obj: object) -> set[str]:
    """Every plain ``??key`` placeholder in a plan (not the ??env:/??file:/??cmd: forms)."""
    keys: set[str] = set()
    if isinstance(obj, str):
        spec = obj[2:] if obj.startswith("??") else ""
        if spec and ":" not in spec:
            keys.add(spec)
    elif isinstance(obj, dict):
        for value in obj.values():
            keys |= plan_secret_keys(value)
    elif isinstance(obj, list):
        for value in obj:
            keys |= plan_secret_keys(value)
    return keys


def operator_plan_secrets(plan: dict) -> list[str]:
    """The plan's ``??key`` secrets only the operator can provide, sorted.

    The same rule :func:`ensure_plan_secrets` applies when it refuses to invent one, with
    nothing written: a lab-in-a-box variant that is not selected is left out, and cloud
    credentials always count as the operator's. Used by ``rodeo fleet preflight`` to name
    them before a workshop is built, instead of each host failing on its own."""
    from .labinabox import apply_variant
    from .labinabox_host import cloud_secret_keys

    plan = apply_variant(plan)
    operator = {str(k) for k in plan.get("operator_secrets") or []} | cloud_secret_keys(plan)
    return sorted(plan_secret_keys(plan) & operator)


def _read_secrets(path: Path) -> dict:
    import yaml

    try:
        return yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return {}


def append_secret(path: Path, key: str, value: str) -> None:
    """Add one key to secrets.yaml (0600), keeping every existing line and comment."""
    import json

    from .redact import register_secret

    register_secret(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text() if path.exists() else ""
    sep = "" if not existing or existing.endswith("\n") else "\n"
    # JSON string quoting is valid YAML and safe for any character.
    path.write_text(f"{existing}{sep}{key}: {json.dumps(value)}\n")
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 0600


_KEY_RE = re.compile(r"^[A-Za-z0-9_]+$")


def append_lab_secret(lab: Path, key: str, value: str) -> Path:
    """Add one key to the lab's own .rodeo-secrets.yaml (0600) through labfs; return its path."""
    import json

    from .config import LAB_SECRETS_FILE, ConfigError, checked_lab_secrets
    from .labfs import read_lab_file, write_lab_file
    from .redact import register_secret

    if not _KEY_RE.fullmatch(key):
        raise ConfigError(f"secret names may only use letters, digits and _: {key!r}")
    register_secret(value)
    checked_lab_secrets(lab)  # no symlink or hard link: refuse before any write
    text = read_lab_file(lab, LAB_SECRETS_FILE) or ""
    sep = "" if not text or text.endswith("\n") else "\n"
    return write_lab_file(lab, LAB_SECRETS_FILE, f"{text}{sep}{key}: {json.dumps(value)}\n", 0o600)


def ensure_plan_secrets(
    plan: dict, path: Path | None = None, lab_path: Path | None = None,
) -> tuple[list[str], list[str]]:
    """Generate the plan's missing ``??key`` secrets. Return (generated, missing_operator).

    Keys listed in the plan's ``operator_secrets:`` are never generated — they
    are values only the operator has (an SCC regcode, the admin password a
    pre-built image was made with) and are returned as missing instead.
    Generated ones go to ``lab_path`` (the lab's own .rodeo-secrets.yaml, so
    every lab instance gets its own) when given, else to the global file.
    """
    from .labinabox import apply_variant

    import json

    from .config import ConfigError, checked_lab_secrets
    from .labfs import read_lab_file, write_lab_file

    # Both read the plan as written: apply_variant collapses the overlay, and a collapsed
    # plan no longer knows which variants it had.
    operator = set(operator_plan_secrets(plan))
    plan = apply_variant(plan)  # secrets of unselected lab-in-a-box variants aren't needed
    path = path or secrets_path()
    keys = sorted(plan_secret_keys(plan))
    bad = [k for k in keys if not _KEY_RE.fullmatch(k)]
    if bad:
        # A key is written into a YAML file as is: `??$(cmd)` must never get that far.
        raise ConfigError(f"secret names may only use letters, digits and _: {', '.join(map(repr, bad))}")
    lab_text = ""
    if lab_path is not None:
        lab_path.parent.mkdir(parents=True, exist_ok=True)
        checked_lab_secrets(lab_path.parent)  # no symlink or hard link: refuse before any write
        lab_text = read_lab_file(lab_path.parent, lab_path.name) or ""
    import yaml

    try:
        lab_have = (yaml.safe_load(lab_text) or {}) if lab_text else {}
    except yaml.YAMLError:
        lab_have = {}
    have = {**_read_secrets(path), **(lab_have if isinstance(lab_have, dict) else {})}
    generated, missing = [], []
    for key in keys:
        if have.get(key) not in (None, ""):
            continue
        if key in operator:
            missing.append(key)
            continue
        if lab_path is None:
            append_secret(path, key, random_password())
        else:
            sep = "" if not lab_text or lab_text.endswith("\n") else "\n"
            lab_text += f"{sep}{key}: {json.dumps(random_password())}\n"
        generated.append(key)
    if lab_path is not None and generated:
        # Through labfs: never written via a symlink, even one swapped in now.
        write_lab_file(lab_path.parent, lab_path.name, lab_text, 0o600)
    return generated, missing


# A ``key: value`` line, with its leading list dash, trailing comment and spacing kept.
_PLAIN_LINE_RE = re.compile(
    r"^(?P<lead>\s*(?:-\s+)?)(?P<key>[A-Za-z0-9_.-]+)(?P<sep>:[ \t]+)"
    r"(?P<value>[^#]*?)(?P<tail>[ \t]*(?:#.*)?)$")
# A value that names nothing: no credential to replace.
_NO_VALUE = frozenset({"", "null", "~", "{}", "[]", "true", "false", '""', "''"})
# ``key: |`` / ``key: >-`` opens a block scalar whose body is not YAML keys.
_BLOCK_OPEN_RE = re.compile(r":[ \t]*[|>][+-]?[0-9]*[ \t]*(#.*)?$")


def shareable_plan_text(text: str) -> str:
    """*text*, a plan as written, with every credential written into it replaced by a
    ``??key`` reference naming the key it would be read from.

    For a plan that leaves this host: a custom profile's own plan may hold a real
    credential, and a reference is what a plan is meant to carry (``??key`` →
    ``~/.rodeo/secrets.yaml``), so the plan stays usable as a base with nothing secret in
    it. Only a ``key: value`` line whose key names a credential (``*_password``,
    ``*token``, ``*_regcode``, ...) is rewritten; the body of a block scalar is left
    alone. A literal that survives that pass is masked instead
    (:func:`rodeo.redact.mask`), so the value is gone either way.
    """
    import yaml

    from .redact import _SECRET_KEY_RE, config_secret_values, mask

    out: list[str] = []
    inside: list[str] = []
    block_indent = -1
    for line in text.splitlines():
        indent = len(line) - len(line.lstrip())
        if block_indent >= 0 and (not line.strip() or indent > block_indent):
            inside.append(line)
            out.append(line)
            continue
        block_indent = indent if _BLOCK_OPEN_RE.search(line) else -1
        match = _PLAIN_LINE_RE.match(line)
        if match and _SECRET_KEY_RE.search(match["key"]):
            value = match["value"].strip()
            if value not in _NO_VALUE and not value.strip("\"'").startswith("??"):
                line = f'{match["lead"]}{match["key"]}{match["sep"]}"??{match["key"]}"{match["tail"]}'
        out.append(line)
    shared = "\n".join(out) + ("\n" if text.endswith("\n") else "")

    try:
        cfg = yaml.safe_load(text)
    except yaml.YAMLError:
        return mask(shared, config_secret_values({}))
    left = {v for v in config_secret_values(cfg) | _inline_literals(inside) if v in shared}
    return mask(shared, left) if left else shared


# ``password: x`` or ``PASSWORD=x`` in the body of a block scalar (a cloud-init, a script).
_INLINE_RE = re.compile(r"(?P<key>[A-Za-z0-9_.-]+)[ \t]*[:=][ \t]*(?P<value>[^\s#]+)")


def _inline_literals(lines: list[str]) -> set[str]:
    """Credential values in the body of a block scalar, which is not YAML to rewrite.

    They are masked rather than referenced: a ``??key`` inside a script or a cloud-init
    would be written to the guest as it stands."""
    from .redact import _SECRET_KEY_RE

    out = set()
    for line in lines:
        for match in _INLINE_RE.finditer(line.split("#")[0]):
            value = match["value"].strip("\"'")
            if _SECRET_KEY_RE.search(match["key"]) and value and not value.startswith("??"):
                out.add(value)
    return out
