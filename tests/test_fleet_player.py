"""rodeo fleet player-setup and the player port in open-access (on by default)."""
from __future__ import annotations

import json

import pytest
import yaml

from rodeo.config import ConfigError
from rodeo.fleet import player as fpl
from rodeo.fleet.inventory import PLAYER_PORT, load_inventory
from rodeo.fleet.ssh_exec import RemoteResult
from rodeo.fleet.student_access import player_ports

SHA = "77022fd51ab5797cd201b9512fe44af3dc2ae9f6"
LINK = "https://1-2-3-4.sslip.io/enter?t=SECRETSECRETSECRETSECRET"


def _inv(tmp_path, *, player: bool, hosts=2, profile="virt-rodeo", source=""):
    lab = {"dir": "/root/lab", "profile": profile}
    if source:
        lab["source"] = source
    data = {
        "name": "ws", "lab": lab,
        "provider": {"type": "aws", "region": "eu-north-1", "subnet_id": "subnet-1",
                     "instance_type": "m8id.8xlarge", "student_access": "open"},
        "portal": {"enabled": True},
        "hosts": [{"id": f"lab-{i}", "ssh": f"10.0.0.{i}", "public_ip": f"10.0.0.{i}"} for i in range(1, hosts + 1)],
    }
    if not player:
        data["player"] = False
    p = tmp_path / "workshop.yaml"
    p.write_text(yaml.safe_dump(data))
    return load_inventory(p)


def test_player_port_unless_the_fleet_opts_out(tmp_path):
    assert player_ports(_inv(tmp_path, player=False)) == ()
    assert player_ports(_inv(tmp_path, player=True)) == (PLAYER_PORT,) == (443,)


def test_aws_allows_the_player_port_but_still_never_22():
    from rodeo.providers import aws

    src = open(aws.__file__).read()
    assert "(*MANAGED_SG_PORTS, STUDENT_SSH_PORT, PLAYER_PORT)" in src  # 2222 kept only to close it
    assert 22 in aws.MANAGED_SG_PORTS and 443 not in aws.MANAGED_SG_PORTS


def test_player_setup_runs_on_every_host_and_never_returns_the_link(tmp_path, monkeypatch):
    inv = _inv(tmp_path, player=True)
    seen = []

    def fake_remote(inventory, host, argv, *, timeout=120.0, as_root=True, stdin=None):
        seen.append((host.id, argv))
        out = json.dumps({"access_url": LINK, "player": f"https://{host.id}.example/", "chapters": 8})
        return RemoteResult(host.id, 0, out + "\n", "")

    monkeypatch.setattr(fpl, "run_remote", fake_remote)
    rows = fpl.fleet_player_setup(inv, track_ref=SHA)
    assert [r.id for r in rows] == ["lab-1", "lab-2"] and all(r.ok and r.chapters == 8 for r in rows)
    assert all(argv == ["rodeo", "player", "setup", "--json", "--track-ref", SHA] for _, argv in seen)
    assert "SECRET" not in json.dumps([r.__dict__ for r in rows])


def test_player_setup_reports_failures(tmp_path, monkeypatch):
    inv = _inv(tmp_path, player=True, hosts=1)
    monkeypatch.setattr(fpl, "run_remote",
                        lambda *a, **k: RemoteResult("lab-1", 1, "", "harvester-kubeconfig missing"))
    row = fpl.fleet_player_setup(inv, track_ref=SHA)[0]
    assert not row.ok and "kubeconfig" in row.error


@pytest.mark.parametrize("ref", [None, "main"])
def test_player_setup_with_a_track_needs_a_pinned_sha(tmp_path, ref):
    with pytest.raises(ConfigError, match="--track-ref"):
        fpl.fleet_player_setup(_inv(tmp_path, player=True), track_ref=ref)


def test_player_setup_without_a_track_needs_no_ref_and_names_the_profile(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(fpl, "run_remote", lambda inventory, host, argv, **k: seen.append(argv) or RemoteResult(
        host.id, 0, json.dumps({"player": "https://x/", "chapters": 0}) + "\n", ""))
    rows = fpl.fleet_player_setup(_inv(tmp_path, player=True, hosts=1, profile="virt-workshop"))
    assert rows[0].ok and rows[0].chapters == 0
    assert seen == [["rodeo", "player", "setup", "--json", "--profile", "virt-workshop"]]


def test_a_profile_without_player_yaml_is_read_from_the_lab_on_each_host(tmp_path, monkeypatch):
    """A lab-in-a-box lab (or a rodeo from the Builder) has no bundled player.yaml: the host
    is handed the lab instead of a profile name, so it shows that lab's own UIs rather than
    the default profile's."""
    seen = []
    monkeypatch.setattr(fpl, "run_remote", lambda inventory, host, argv, **k: seen.append(argv) or RemoteResult(
        host.id, 0, json.dumps({"player": "https://x/", "chapters": 3}) + "\n", ""))
    inv = _inv(tmp_path, player=True, hosts=1, profile="smlm-workshop")
    assert fpl.reads_its_own_lab(inv) is True
    rows = fpl.fleet_player_setup(inv)
    assert rows[0].ok
    assert seen == [["rodeo", "player", "setup", "--json", "--chapters", "/root/lab"]]


def test_a_lab_from_git_is_read_from_the_clone_not_from_the_sizing_profile(tmp_path, monkeypatch):
    """lab.profile may be there only to size the hosts, and it may well have a player.yaml
    of its own; naming it would show the wrong lab's UIs."""
    seen = []
    monkeypatch.setattr(fpl, "run_remote", lambda inventory, host, argv, **k: seen.append(argv) or RemoteResult(
        host.id, 0, json.dumps({"player": "https://x/", "chapters": 3}) + "\n", ""))
    inv = _inv(tmp_path, player=True, hosts=1, profile="harvester",
               source="https://github.com/me/my-rodeo.git")
    from rodeo.player.profile import has_profile

    assert has_profile("harvester"), "the sizing profile does have a player.yaml"
    fpl.fleet_player_setup(inv)
    assert seen == [["rodeo", "player", "setup", "--json", "--chapters", "/root/lab"]]
    assert "--profile" not in seen[0]


def test_a_lab_in_a_box_lab_shows_its_own_ui(tmp_path, monkeypatch):
    """What the host derives from the lab it was handed: smlm-workshop's web UI, not
    Harvester and Rancher."""
    monkeypatch.setenv("HOME", str(tmp_path))
    from rodeo.labseed import seed_lab
    from rodeo.player import fromplan

    lab = seed_lab("smlm-workshop", tmp_path / "lab")
    assert [u.key for u in fromplan.derive(lab).uis] == ["smlmweb"]


def test_a_lab_from_git_asks_for_neither_a_track_pin_nor_a_bundled_player_yaml(tmp_path):
    """Its chapters and its UIs come with the lab, so neither a track pin nor a player.yaml
    for lab.profile is asked for here: each host derives the player from what it cloned."""
    inv = _inv(tmp_path, player=True, profile="smlm-workshop",
               source="https://github.com/me/my-rodeo.git")
    assert fpl.from_git(inv) is True
    assert fpl.require_track_ref(inv, None) is None
    fpl.require_safe_student_access(inv)


def test_a_lab_seeded_from_a_profile_with_a_track_still_needs_the_pin(tmp_path):
    inv = _inv(tmp_path, player=True, profile="virt-rodeo")
    assert fpl.from_git(inv) is False
    with pytest.raises(ConfigError, match="give --track-ref"):
        fpl.require_track_ref(inv, None)
    assert fpl.require_track_ref(inv, "b" * 40) == "b" * 40


def test_open_access_with_the_player_opens_443_only(tmp_path):
    from rodeo.fleet.student_access import open_access_ports
    assert open_access_ports(_inv(tmp_path, player=True)) == (443,)


def test_open_access_without_the_player_opens_the_ui_ports_never_ssh(tmp_path):
    from rodeo.fleet.student_access import open_access_ports
    ports = open_access_ports(_inv(tmp_path, player=False))
    assert ports == (8443, 30002) and 22 not in ports and 2222 not in ports


def test_a_libvirt_profile_needs_one_root_key_per_host(tmp_path, monkeypatch):
    from rodeo.player import profile as pp

    real = pp.load
    monkeypatch.setattr(pp, "load", lambda name=None, examples=pp.EXAMPLES: replace_libvirt(real(name, examples)))
    inv = _inv(tmp_path, player=True, profile="virt-workshop")
    with pytest.raises(ConfigError, match="per_host_ssh_key"):
        fpl.require_safe_student_access(inv)
    from dataclasses import replace
    inv = replace(inv, provider={**inv.provider, "per_host_ssh_key": True})
    fpl.require_safe_student_access(inv)  # fine now


def replace_libvirt(prof):
    from dataclasses import replace
    return replace(prof, student_libvirt=True)


@pytest.fixture
def no_cert_needed(monkeypatch):
    """The wildcard certificate `fleet cert` makes: these tests are about the names."""
    from rodeo.fleet import cert as fcert

    monkeypatch.setattr(fcert, "bundle_for_push", lambda domain, staging=False: "PEM")


def _inv_with_zone(tmp_path, **lab):
    """An inventory with a real player zone, so the published names matter."""
    data = {
        "name": "ws", "lab": {"dir": "/root/lab", **lab},
        "player": {"domain": "labs.example.com"},
        "hosts": [{"id": "lab-1", "ssh": "10.0.0.1", "public_ip": "10.0.0.1",
                   "labels": {"player_id": "af32xyz1"}}],
    }
    p = tmp_path / "zone.yaml"
    p.write_text(yaml.safe_dump(data))
    return load_inventory(p)


def test_the_keys_a_host_reports_are_the_ones_still_to_publish(tmp_path, monkeypatch, no_cert_needed):
    """A lab read on its host says what it serves only once it is up: those keys are what
    the pass after player-setup has to name."""
    monkeypatch.setattr(fpl, "run_remote", lambda inventory, host, argv, **k: RemoteResult(
        host.id, 0, json.dumps({"player": "https://x/", "chapters": 2,
                                "uis": [{"key": "smlmweb", "label": "SMLM", "url": "https://u/"}]}) + "\n", ""))
    inv = _inv_with_zone(tmp_path, profile="harvester", source="https://github.com/me/my-rodeo.git")
    rows = fpl.fleet_player_setup(inv)
    assert rows[0].ui_keys == ("smlmweb",)
    assert fpl.unpublished_ui_keys(inv, rows) == ("smlmweb",)


def test_keys_already_named_before_the_deploy_need_no_second_pass(tmp_path, monkeypatch, no_cert_needed):
    monkeypatch.setattr(fpl, "run_remote", lambda inventory, host, argv, **k: RemoteResult(
        host.id, 0, json.dumps({"player": "https://x/", "chapters": 0,
                                "uis": [{"key": "hv", "label": "Harvester", "url": "https://u/"}]}) + "\n", ""))
    inv = _inv_with_zone(tmp_path, profile="harvester")
    rows = fpl.fleet_player_setup(inv, track_ref=SHA)
    assert rows[0].ui_keys == ("hv",)
    assert fpl.unpublished_ui_keys(inv, rows) == (), "fleet dns published hv before the deploy"


def test_a_fleet_without_a_player_zone_publishes_nothing(tmp_path):
    inv = _inv(tmp_path, player=False, hosts=1, profile="smlm-workshop")
    assert fpl.unpublished_ui_keys(inv, [fpl.PlayerSetupRow("lab-1", True, ui_keys=("smlmweb",))]) == ()


def test_an_older_host_that_reports_no_uis_is_not_an_error(tmp_path, monkeypatch, no_cert_needed):
    monkeypatch.setattr(fpl, "run_remote", lambda inventory, host, argv, **k: RemoteResult(
        host.id, 0, json.dumps({"player": "https://x/", "chapters": 0}) + "\n", ""))
    inv = _inv_with_zone(tmp_path, profile="smlm-workshop")
    rows = fpl.fleet_player_setup(inv)
    assert rows[0].ok and rows[0].ui_keys == ()
    assert fpl.unpublished_ui_keys(inv, rows) == ()
