"""Whether a deploy installs the lab player, and with which command (rodeo/player/deploy.py)."""
from __future__ import annotations

import shlex

import pytest

from rodeo.config import ConfigError
from rodeo.player import deploy


def _chapter_lab(tmp_path, name="lab"):
    lab = tmp_path / name
    (lab / "story").mkdir(parents=True)
    (lab / "story" / "01-hello.md").write_text("# Hello\n")
    return lab


def test_a_lab_with_its_own_chapters_gets_the_player(tmp_path):
    lab = _chapter_lab(tmp_path)
    command = deploy.command({"name": "ride"}, "/srv/lab", lab)
    assert shlex.split(command) == ["rodeo", "player", "setup", "--chapters", "/srv/lab"]


def test_a_lab_with_no_chapters_gets_no_player(tmp_path):
    bare = tmp_path / "bare"
    bare.mkdir()
    assert deploy.command({"name": "ride"}, "/srv/lab", bare) == ""


def test_a_machine_that_has_no_copy_of_the_lab_installs_nothing(tmp_path):
    # A deploy to a host this machine only drives, with no plan dir to read: there is
    # nothing here to say whether the lab has chapters.
    assert deploy.command({"name": "ride"}, "/srv/lab", None) == ""


def test_a_plan_can_ask_for_no_player(tmp_path):
    lab = _chapter_lab(tmp_path)
    assert deploy.wanted({"player": False}) is False
    assert deploy.command({"player": False}, "/srv/lab", lab) == ""
    # Anything else, block or not, leaves the player wanted.
    assert deploy.wanted({}) is True
    assert deploy.wanted({"player": {"domain": "a1.instruqt.io"}}) is True


def test_the_player_is_named_in_the_zone_a_proxy_serves(tmp_path):
    # Flat names behind a proxy that terminates TLS: an Instruqt track's service tabs
    # cannot answer for a subdomain of another tab.
    lab = _chapter_lab(tmp_path)
    cfg = {"player": {"domain": "a1b2c3d4.instruqt.io", "label": "ride"}}
    assert shlex.split(deploy.command(cfg, "/srv/lab", lab)) == [
        "rodeo", "player", "setup", "--domain", "a1b2c3d4.instruqt.io", "--label", "ride",
        "--behind-proxy", "--chapters", "/srv/lab",
    ]


def test_a_zone_without_a_label_names_the_lab_player(tmp_path):
    lab = _chapter_lab(tmp_path)
    command = deploy.command({"player": {"domain": "a1.instruqt.io"}}, "/srv/lab", lab)
    assert "--label player" in command
    assert deploy.block({"player": {"domain": "a1.instruqt.io"}})["label"] == deploy.DEFAULT_LABEL


def test_the_zone_is_read_as_a_dns_name():
    # A zone copied from a browser keeps its case and its trailing dot; a name does not.
    assert deploy.block({"player": {"domain": "A1B2.Instruqt.IO.", "label": "Ride"}}) == {
        "domain": "a1b2.instruqt.io", "label": "ride",
    }


def test_a_plan_with_no_player_block_names_nothing():
    assert deploy.block({"name": "ride"}) == {}
    # player: false is the absence of names too; wanted() is what says it gets no player.
    assert deploy.block({"player": False}) == {}
    assert deploy.block({"player": True}) == {}


@pytest.mark.parametrize(("block", "says"), [
    ({"player": "a1.instruqt.io"}, "must be a block"),
    ({"player": ["a1.instruqt.io"]}, "must be a block"),
    ({"player": {"domian": "a1.instruqt.io"}}, "unknown key"),
    ({"player": {"label": "ride"}}, "player.domain"),
    ({"player": {"domain": "instruqt"}}, "not a DNS zone"),
    ({"player": {"domain": "a1.instruqt.io", "label": "ride_1"}}, "player.label"),
    ({"player": {"domain": "a1.instruqt.io", "label": "-ride"}}, "player.label"),
])
def test_a_player_block_rodeo_cannot_serve_is_refused(block, says):
    with pytest.raises(ConfigError, match=says):
        deploy.block(block)


def test_a_base_profile_is_named_only_when_it_has_an_authored_player_yaml(tmp_path):
    lab = _chapter_lab(tmp_path)
    assert "--profile rancher" in deploy.command({}, "/srv/lab", lab, base="rancher")
    # A base profile without a player.yaml, and no base at all: the lab says what to show
    # (rodeo.player.fromplan), so no profile is named.
    for base in ("", "smlm-workshop"):
        assert "--profile" not in deploy.command({}, "/srv/lab", lab, base=base)


def test_the_command_names_the_binary_the_host_runs(tmp_path):
    lab = _chapter_lab(tmp_path)
    command = deploy.command({}, "/srv/my lab", lab, rodeo="/usr/local/bin/rodeo")
    assert shlex.split(command)[0] == "/usr/local/bin/rodeo"
    # A path with a space survives the shell the deploy runs this in.
    assert shlex.split(command)[-1] == "/srv/my lab"


def test_a_plan_whose_player_block_cannot_be_served_does_not_validate():
    """A typo costs a plan load, not a deploy: validate_config reads the block too."""
    from rodeo.config import validate_config

    with pytest.raises(ConfigError, match="unknown key"):
        validate_config({"credentials": {}, "player": {"domian": "a1.instruqt.io"}})
    validate_config({"credentials": {}, "player": {"domain": "a1.instruqt.io"}})
    validate_config({"credentials": {}, "player": False})


# ── a lab whose player.yaml speaks for it, with no chapters of its own ────────


def _profile_lab(tmp_path, name="lab", *, track=False):
    """A lab as seeded from a profile: it carries that profile's authored player.yaml."""
    import yaml

    lab = tmp_path / name
    lab.mkdir(parents=True)
    profile = {
        "title": "Harvester rodeo",
        "uis": [{"key": "hv", "label": "Harvester", "upstream": "192.168.122.10:443",
                 "tab_port": 8443}],
        "guide_url": "https://example.test/guide/",
    }
    if track:
        profile["track_repo"] = "https://github.com/me/track.git"
    (lab / "player.yaml").write_text(yaml.safe_dump(profile))
    return lab


def test_a_lab_that_carries_a_player_yaml_gets_the_player_without_chapters(tmp_path):
    """Five bundled profiles (harvester, virt-workshop, ...) have a complete player.yaml and
    no chapters: the student UI used to be skipped for them on a single host."""
    lab = _profile_lab(tmp_path)
    assert deploy.speaks_for_itself(lab) is True
    command = deploy.command({"name": "ride"}, "/srv/lab", lab)
    assert shlex.split(command) == ["rodeo", "player", "setup", "--chapters", "/srv/lab"]


def test_a_profile_with_a_track_is_left_to_be_installed_by_hand(tmp_path):
    """Its chapters are pinned to a commit with a flag only the fleet passes; a single-host
    plan has nowhere to put that pin."""
    lab = _profile_lab(tmp_path, track=True)
    assert deploy.speaks_for_itself(lab) is False
    assert deploy.command({"name": "ride"}, "/srv/lab", lab) == ""


def test_a_lab_with_neither_chapters_nor_a_player_yaml_still_gets_none(tmp_path):
    bare = tmp_path / "bare"
    bare.mkdir()
    assert deploy.speaks_for_itself(bare) is False
    assert deploy.command({"name": "ride"}, "/srv/lab", bare) == ""


def test_no_player_is_still_no_player(tmp_path):
    lab = _profile_lab(tmp_path)
    assert deploy.command({"player": False}, "/srv/lab", lab) == ""


def test_a_damaged_player_yaml_installs_nothing_rather_than_raising(tmp_path):
    lab = tmp_path / "broken"
    lab.mkdir()
    (lab / "player.yaml").write_text("uis: [{key: 'no label or address'}]\n")
    assert deploy.speaks_for_itself(lab) is False
    assert deploy.command({"name": "ride"}, "/srv/lab", lab) == ""


def test_setup_accepts_a_lab_that_only_describes_its_uis(tmp_path):
    """The other half: `rodeo player setup --chapters` has to take such a lab."""
    from rodeo.player.profile import load_lab
    from rodeo.player.setup import SetupOptions

    lab = _profile_lab(tmp_path)
    SetupOptions(base="1-2-3-4.sslip.io", track_ref="", profile=load_lab(lab),
                 chapters=str(lab)).validate()


def test_setup_still_refuses_a_lab_that_says_nothing(tmp_path):
    from rodeo.player.profile import load
    from rodeo.player.setup import SetupOptions

    bare = tmp_path / "bare"
    bare.mkdir()
    with pytest.raises(ValueError, match="neither chapters .* nor a player.yaml"):
        SetupOptions(base="1-2-3-4.sslip.io", track_ref="", profile=load("harvester"),
                     chapters=str(bare)).validate()
