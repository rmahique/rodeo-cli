"""The machine-wide index of running labs: what fleet writes, and what it never does."""
from __future__ import annotations

import json
import textwrap

import pytest
import yaml
from click.testing import CliRunner

from rodeo.fleet import registry
from rodeo.fleet.inventory import lab_base_zone, load_inventory


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """The index lives under ~/.rodeo; keep it in tmp_path."""
    monkeypatch.setattr("rodeo.paths.rodeo_dir", lambda: tmp_path / "rodeo")
    # An operator's terminal, not click's 80-column default.
    monkeypatch.setenv("COLUMNS", "120")
    return tmp_path


def _inventory(tmp_path, **lab):
    body = {"dir": "/root/lab", **(lab or {"profile": "virt-workshop-2n"})}
    p = tmp_path / "workshop.yaml"
    p.write_text(yaml.safe_dump({
        "name": "emea",
        "lab": body,
        "hosts": [{"id": "lab-01", "ssh": "10.0.0.1", "public_ip": "203.0.113.1"},
                  {"id": "lab-02", "ssh": "10.0.0.2", "public_ip": "203.0.113.2"}],
    }))
    return p


# ── the index itself ──────────────────────────────────────────────────────────


def test_an_empty_machine_has_an_empty_index():
    assert registry.load() == {}
    assert registry.rows() == []


def test_each_command_adds_what_it_learned_without_erasing_the_rest():
    """provision knows the machine, deploy the zone, dns the public name: one entry."""
    registry.record("emea", "lab-01", region="eu-central-1", public_ip="203.0.113.1",
                    state="provisioned")
    registry.record("emea", "lab-01", zone="vertextrust-af32.bank", state="deployed")
    registry.record("emea", "lab-01", names={"player": "af32x.rodeo.example"})
    row = registry.rows()[0]
    assert row["region"] == "eu-central-1"
    assert row["public_ip"] == "203.0.113.1"
    assert row["zone"] == "vertextrust-af32.bank"
    assert row["player"] == "af32x.rodeo.example"
    assert row["state"] == "deployed"
    assert row["updated"].endswith("Z")


def test_two_workshops_on_one_machine_keep_separate_labs():
    registry.record("emea", "lab-01", zone="a-af32.lab")
    registry.record("apac", "lab-01", zone="a-be38.lab")
    assert [(r["workshop"], r["zone"]) for r in registry.rows()] == [
        ("apac", "a-be38.lab"), ("emea", "a-af32.lab")]


def test_a_destroyed_lab_leaves_the_index():
    registry.record("emea", "lab-01", state="deployed")
    registry.record("emea", "lab-02", state="deployed")
    registry.record("apac", "lab-01", state="deployed")
    assert registry.forget("emea", ["lab-01"]) == 1
    assert [(r["workshop"], r["host"]) for r in registry.rows()] == [("apac", "lab-01"), ("emea", "lab-02")]
    assert registry.forget("emea") == 1
    assert [r["workshop"] for r in registry.rows()] == ["apac"]
    assert registry.forget("emea") == 0, "forgetting what is gone is not an error"


def test_the_index_is_private_to_the_operator():
    """It maps a person's running labs, so it is 0600 like everything in ~/.rodeo."""
    registry.record("emea", "lab-01", state="deployed")
    assert registry.registry_path().stat().st_mode & 0o777 == 0o600


def test_a_damaged_index_reads_as_empty_rather_than_failing_a_deploy():
    registry.record("emea", "lab-01", state="deployed")
    registry.registry_path().write_text("{{{ not yaml")
    assert registry.load() == {}
    registry.registry_path().write_text("- a list, not a mapping\n")
    assert registry.load() == {}


def test_facts_the_index_does_not_hold_are_ignored_not_raised():
    """The index must never be able to break the command that writes it."""
    registry.record("emea", "lab-01", nonsense="x", zone="a-af32.lab")
    assert registry.rows()[0]["zone"] == "a-af32.lab"
    assert "nonsense" not in (yaml.safe_load(registry.registry_path().read_text())["labs"]["emea/lab-01"])


def test_a_lab_with_no_workshop_or_no_id_is_not_recorded():
    registry.record("", "lab-01", state="deployed")
    registry.record("emea", "", state="deployed")
    assert registry.rows() == []


# ── what the fleet commands put in it ─────────────────────────────────────────


def test_the_base_zone_comes_from_the_profile_the_workshop_seeds(tmp_path):
    assert lab_base_zone(load_inventory(_inventory(tmp_path, profile="virt-workshop-2n"))) == "vertextrust.bank"
    assert lab_base_zone(load_inventory(_inventory(tmp_path, profile="smlm-workshop"))) == "rodeo.lab"


def test_a_lab_from_git_has_no_base_zone_here_because_its_plan_is_on_the_host(tmp_path):
    inv = load_inventory(_inventory(tmp_path, profile="harvester",
                                    source="git:https://example.com/w.git"))
    assert lab_base_zone(inv) == ""


def test_deploy_records_each_lab_with_the_zone_it_was_given(tmp_path, monkeypatch):
    from rodeo.fleet import deploy as fdeploy
    from rodeo.fleet.deploy import HostDeployResult

    path = _inventory(tmp_path)
    inventory = load_inventory(path)
    monkeypatch.setattr(fdeploy, "_deploy_one", lambda inv, h, **kw: HostDeployResult(
        id=h.id, ok=h.id == "lab-01", state="running" if h.id == "lab-01" else "failed",
        error=None if h.id == "lab-01" else "boom", tmux=None, detail=None))
    fdeploy.fleet_deploy(inventory, list(inventory.hosts), inventory_path=path)

    rows = {r["host"]: r for r in registry.rows()}
    assert rows["lab-01"]["state"] == "deployed" and rows["lab-02"]["state"] == "failed"
    ids = yaml.safe_load(path.read_text())["hosts"]
    zone_ids = {h["id"]: h["labels"]["lab_zone_id"] for h in ids}
    assert rows["lab-01"]["zone"] == f"vertextrust-{zone_ids['lab-01']}.bank"
    assert rows["lab-02"]["zone"] == f"vertextrust-{zone_ids['lab-02']}.bank"
    assert rows["lab-01"]["zone"] != rows["lab-02"]["zone"]
    assert rows["lab-01"]["inventory"] == str(path)
    assert rows["lab-01"]["public_ip"] == "203.0.113.1"


def test_a_registry_that_cannot_be_written_does_not_fail_a_deploy(tmp_path, monkeypatch):
    from rodeo.fleet import deploy as fdeploy
    from rodeo.fleet.deploy import HostDeployResult

    path = _inventory(tmp_path)
    inventory = load_inventory(path)
    monkeypatch.setattr(fdeploy, "_deploy_one", lambda inv, h, **kw: HostDeployResult(
        id=h.id, ok=True, state="running", error=None, tmux=None, detail=None))
    monkeypatch.setattr(registry, "record", lambda *a, **k: (_ for _ in ()).throw(OSError("read-only")))
    results, job, _ = fdeploy.fleet_deploy(inventory, list(inventory.hosts), inventory_path=path)
    assert all(r.ok for r in results)


# ── reading it back ───────────────────────────────────────────────────────────


def _run(*args):
    from rodeo.cli import cli

    return CliRunner().invoke(cli, ["fleet", "registry", *args])


def test_the_command_says_where_the_index_is_when_nothing_runs_yet():
    out = _run()
    assert out.exit_code == 0
    assert "No labs recorded yet" in out.output


def test_the_command_lists_the_labs_and_their_names():
    registry.record("emea", "lab-01", zone="vertextrust-af32.bank", state="deployed",
                    region="eu-central-1", names={"player": "af32x.rodeo.example"})
    out = _run()
    assert out.exit_code == 0
    for piece in ("emea", "lab-01", "deployed", "vertextrust-af32.bank", "af32x.rodeo.example"):
        assert piece in out.output, f"{piece} belongs in the table"
    assert "authoritative" in out.output, "the index never overrules a workshop.yaml"
    assert json.loads(_run("--output", "json").output)[0]["region"] == "eu-central-1", \
        "the table is trimmed to fit; json keeps every field"


def test_json_output_is_the_rows_themselves():
    registry.record("emea", "lab-01", zone="vertextrust-af32.bank", state="deployed")
    out = _run("--output", "json")
    rows = json.loads(out.output)
    assert rows[0]["zone"] == "vertextrust-af32.bank"
    assert rows[0]["workshop"] == "emea"


def test_one_workshop_can_be_asked_for_on_its_own():
    registry.record("emea", "lab-01", state="deployed")
    registry.record("apac", "lab-01", state="deployed")
    rows = json.loads(_run("--workshop", "emea", "--output", "json").output)
    assert [r["workshop"] for r in rows] == ["emea"]


def test_forgetting_a_workshop_touches_only_the_index():
    registry.record("emea", "lab-01", state="deployed")
    out = _run("--forget", "emea")
    assert out.exit_code == 0
    assert "dropped 1 entry" in out.output
    assert registry.rows() == []


def test_the_help_explains_that_destroy_is_what_removes_real_labs():
    out = _run("--help")
    assert "rodeo fleet destroy" in out.output


def test_the_index_is_not_written_by_a_single_lab(tmp_path):
    """rodeo up has nothing to index: only fleet commands write it."""
    import subprocess
    import sys

    src = textwrap.dedent("""
        import rodeo.commands.up_cmd  # noqa: F401
        import sys
        print("registry" in str(sorted(sys.modules)))
    """)
    done = subprocess.run([sys.executable, "-c", src], capture_output=True, text=True)
    assert done.returncode == 0
    assert "rodeo.fleet.registry" not in done.stdout
