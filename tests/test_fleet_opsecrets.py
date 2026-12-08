"""What a workshop needs from the operator, named before the machines are built."""
from __future__ import annotations

import yaml

from rodeo.fleet import opsecrets
from rodeo.fleet.inventory import load_inventory


def _inv(tmp_path, **lab):
    p = tmp_path / "workshop.yaml"
    p.write_text(yaml.safe_dump({
        "name": "ws",
        "lab": {"dir": "/root/lab", **lab},
        "hosts": [{"id": "lab-01", "ssh": "10.0.0.1"}],
    }))
    return load_inventory(p)


def test_a_lab_that_needs_nothing_from_the_operator_is_clean(tmp_path):
    result = opsecrets.check(_inv(tmp_path, profile="harvester"), secrets={})
    assert result.asked == () and result.ok
    assert opsecrets.lines(result, _inv(tmp_path, profile="harvester")) == []


def test_a_lab_in_a_box_lab_names_what_only_the_operator_has(tmp_path):
    """Image URLs and the admin password its pre-built image was made with: rodeo never
    invents these, and with --yes every host would stop on its own."""
    inv = _inv(tmp_path, profile="smlm-workshop")
    result = opsecrets.check(inv, secrets={})
    assert "smlm_image_url" in result.asked
    assert "smlm_image_admin_pass" in result.asked
    assert not result.ok
    assert result.unlisted == result.asked, "nothing is pushed to the hosts yet"
    said = " ".join(opsecrets.lines(result, inv))
    assert "lab.operator_secrets" in said and "smlm_image_url" in said


def test_listing_them_in_the_workshop_is_not_enough_if_you_do_not_have_them(tmp_path):
    asked = opsecrets.check(_inv(tmp_path, profile="smlm-workshop"), secrets={}).asked
    inv = _inv(tmp_path, profile="smlm-workshop", operator_secrets=list(asked))
    result = opsecrets.check(inv, secrets={})
    assert result.unlisted == ()
    assert result.unset == asked
    said = " ".join(opsecrets.lines(result, inv))
    assert "~/.rodeo/secrets.yaml" in said


def test_listed_and_present_is_what_a_fleet_needs(tmp_path):
    asked = opsecrets.check(_inv(tmp_path, profile="smlm-workshop"), secrets={}).asked
    inv = _inv(tmp_path, profile="smlm-workshop", operator_secrets=list(asked))
    result = opsecrets.check(inv, secrets=dict.fromkeys(asked, "value"))
    assert result.ok and result.unlisted == () and result.unset == ()
    assert opsecrets.lines(result, inv) == []


def test_an_empty_value_counts_as_missing(tmp_path):
    asked = opsecrets.check(_inv(tmp_path, profile="smlm-workshop"), secrets={}).asked
    inv = _inv(tmp_path, profile="smlm-workshop", operator_secrets=list(asked))
    result = opsecrets.check(inv, secrets={**dict.fromkeys(asked, "v"), asked[0]: ""})
    assert result.unset == (asked[0],)


def test_a_lab_from_git_claims_nothing_because_its_plan_is_on_the_hosts(tmp_path):
    inv = _inv(tmp_path, profile="smlm-workshop", source="git:https://example.com/w.git")
    result = opsecrets.check(inv, secrets={})
    assert result.readable is False
    assert result.ok and result.asked == ()
    assert opsecrets.lines(result, inv) == [], "nothing is read, so nothing is claimed"


def test_an_unknown_profile_is_not_an_error_here(tmp_path):
    """Whether a profile exists is doctor's business; this check only reads what it can."""
    result = opsecrets.check(_inv(tmp_path, profile="no-such-profile"), secrets={})
    assert result.readable is False and result.ok


def test_the_check_reads_the_operators_own_secrets_file_by_default(tmp_path, monkeypatch):
    import rodeo.paths

    monkeypatch.setattr(rodeo.paths, "rodeo_dir", lambda: tmp_path / "rodeo")
    asked = opsecrets.check(_inv(tmp_path, profile="smlm-workshop"), secrets={}).asked
    inv = _inv(tmp_path, profile="smlm-workshop", operator_secrets=list(asked))
    assert opsecrets.check(inv).unset == asked, "no secrets file yet: all of them are missing"

    (tmp_path / "rodeo").mkdir(parents=True, exist_ok=True)
    (tmp_path / "rodeo" / "secrets.yaml").write_text(yaml.safe_dump(dict.fromkeys(asked, "v")))
    assert opsecrets.check(inv).ok


def test_a_value_is_never_carried_out_of_the_check(tmp_path):
    asked = opsecrets.check(_inv(tmp_path, profile="smlm-workshop"), secrets={}).asked
    inv = _inv(tmp_path, profile="smlm-workshop", operator_secrets=list(asked))
    result = opsecrets.check(inv, secrets=dict.fromkeys(asked, "hunter2"))
    assert "hunter2" not in repr(result)
    assert "hunter2" not in " ".join(opsecrets.lines(result, inv))


def test_the_rule_is_the_one_the_host_applies(tmp_path):
    """Same keys ensure_plan_secrets refuses to invent, so the check cannot drift from it."""
    from rodeo.labseed import resolve_profile_source
    from rodeo.secretgen import ensure_plan_secrets, operator_plan_secrets

    plan = yaml.safe_load((resolve_profile_source("smlm-workshop") / "rodeo-plan.yaml").read_text())
    _, missing = ensure_plan_secrets(plan, path=tmp_path / "secrets.yaml",
                                     lab_path=tmp_path / "lab" / ".rodeo-secrets.yaml")
    assert sorted(missing) == operator_plan_secrets(plan)


# ── where an operator meets the check ─────────────────────────────────────────


def _aws_inv(tmp_path, **lab):
    p = tmp_path / "aws.yaml"
    p.write_text(yaml.safe_dump({
        "name": "ws",
        "lab": {"dir": "/root/lab", **lab},
        "provider": {"type": "aws", "region": "eu-north-1", "subnet_id": "subnet-1",
                     "instance_type": "m8id.8xlarge"},
        "hosts": [{"id": "lab-01", "ssh": "10.0.0.1"}],
    }))
    return load_inventory(p)


def test_preflight_fails_before_anything_is_created(tmp_path, monkeypatch):
    """The point of the check: a 30-lab fleet is not built and billed to then stop on
    every host for a secret the operator could have been asked for in one line."""
    import rodeo.paths
    from rodeo.fleet.preflight import check_operator_secrets

    monkeypatch.setattr(rodeo.paths, "rodeo_dir", lambda: tmp_path / "rodeo")
    checks = check_operator_secrets(_aws_inv(tmp_path, profile="smlm-workshop"))
    assert [c.state for c in checks] == ["fail"]
    assert checks[0].name == "lab secrets"
    assert "lab.operator_secrets" in checks[0].detail


def test_preflight_passes_when_the_secrets_are_listed_and_set(tmp_path, monkeypatch):
    import rodeo.paths
    from rodeo.fleet.preflight import check_operator_secrets

    monkeypatch.setattr(rodeo.paths, "rodeo_dir", lambda: tmp_path / "rodeo")
    asked = opsecrets.check(_inv(tmp_path, profile="smlm-workshop"), secrets={}).asked
    (tmp_path / "rodeo").mkdir(parents=True, exist_ok=True)
    (tmp_path / "rodeo" / "secrets.yaml").write_text(yaml.safe_dump(dict.fromkeys(asked, "v")))
    checks = check_operator_secrets(_aws_inv(tmp_path, profile="smlm-workshop",
                                             operator_secrets=list(asked)))
    assert [c.state for c in checks] == ["ok"]
    assert "7 from you" in checks[0].detail


def test_preflight_says_so_when_every_lab_makes_its_own(tmp_path):
    from rodeo.fleet.preflight import check_operator_secrets

    checks = check_operator_secrets(_aws_inv(tmp_path, profile="harvester"))
    assert [(c.state, c.detail) for c in checks] == [("ok", "none: every lab makes its own")]


def test_preflight_claims_nothing_for_a_lab_it_cannot_read(tmp_path):
    from rodeo.fleet.preflight import check_operator_secrets

    assert check_operator_secrets(_aws_inv(tmp_path, profile="harvester",
                                           source="git:https://example.com/w.git")) == []


def test_doctor_reports_them_where_an_operator_looks(tmp_path, monkeypatch):
    import json

    from click.testing import CliRunner

    import rodeo.paths
    from rodeo.cli import cli
    from rodeo.fleet import doctor as fdoctor

    monkeypatch.setattr(rodeo.paths, "rodeo_dir", lambda: tmp_path / "rodeo")
    monkeypatch.setattr("rodeo.commands.fleet_cmd.fleet_doctor",
                        lambda inv, hosts, **k: [fdoctor.HostDoctorResult(
                            id=h.id, ok=True, error=None,
                            report={"recommended_profile": "x", "profile_fits": True,
                                    "host": {"cpus": 32}}) for h in hosts])
    inv = _aws_inv(tmp_path, profile="smlm-workshop")
    out = CliRunner().invoke(cli, ["fleet", "doctor", "-f", str(tmp_path / "aws.yaml")])
    assert out.exit_code == 0
    assert "lab.operator_secrets" in out.output

    out = CliRunner().invoke(cli, ["fleet", "doctor", "-f", str(tmp_path / "aws.yaml"),
                                   "--output", "json"])
    payload = json.loads(out.output)
    assert "smlm_image_url" in payload["lab_secrets"]["unlisted"]
    assert payload["lab_secrets"]["readable"] is True
    assert inv.name == "ws"
