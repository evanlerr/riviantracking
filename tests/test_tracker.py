import json
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree.ElementTree import ParseError

import pytest

import tracker

FEED = (Path(__file__).parent / "fixtures/feed.xml").read_bytes()
EMPTY = b'<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
TRI = "bd0544155a50930b74ef55df80aec587"
NOW = datetime(2026, 12, 26, 20, 0, tzinfo=timezone.utc)


def http_error(code):
    return urllib.error.HTTPError("https://secret.example/token", code, "no", {}, None)


class World:
    """Fake network: serves the feed, records notifications."""

    def __init__(self, tmp_path):
        self.config, self.state = tmp_path / "config.json", tmp_path / "state.json"
        self.feed = FEED
        self.colors = {"EXP-FGR", "INT-OCDW", "CA"}
        self.fail = {}
        self.gets, self.ntfy, self.discord, self.beats = [], [], [], []
        self.set_config()

    def set_config(self, **off):
        ext = {n: n != off.get("ext") for n in tracker.EXTERIORS}
        inn = {n: n != off.get("int") for n in tracker.INTERIORS}
        self.config.write_text(json.dumps({"push_exteriors": ext, "push_interiors": inn,
                                           "require_all_terrain_package": off.get("atp", False),
                                           "in_california": off.get("ca", True)}))

    def http(self, url, payload=None):
        kind = "feed" if payload is None else "ntfy" if "ntfy" in url else "discord"
        if kind == "feed":
            self.gets.append(url)
            query = parse_qs(urlsplit(url).query)
            color = (query.get("exterior[]") or query.get("interior[]")
                     or query.get("features[]")
                     or query.get("pre_owned_state") or [None])[0]
            if color and "lookup" in self.fail:
                raise self.fail["lookup"]
            if not color and "feed" in self.fail:
                raise self.fail["feed"]
            return self.feed if not color or color in self.colors else EMPTY
        if kind in self.fail:
            raise self.fail[kind]
        box = self.beats if "content" in payload else getattr(self, kind)
        box.append(payload)
        return b""

    def run(self, minutes=0, **kwargs):
        return tracker.run(self.config, self.state, now=NOW + timedelta(minutes=minutes), **kwargs)

    def counts(self):
        return len(self.ntfy), len(self.discord)


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path)
    monkeypatch.setattr(tracker, "http", w.http)
    monkeypatch.setattr(tracker.time, "sleep", lambda s: None)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.example/hook")
    monkeypatch.setenv("NTFY_TOPIC", "topic")
    monkeypatch.setenv("ZIP_CODE", "00000")
    return w


@pytest.mark.parametrize("title,expected", [
    ("2025 R1T Tri Max", True),
    ("2026 R1T Quad Max", True),
    ("2025 R1T Dual Max", False),
    ("2025 R1T Dual Performance Max", False),
])
def test_motor_filter(title, expected):
    assert bool(tracker.matching({"x": {"title": title}})) is expected


def test_new_match_alerts_both_channels_once(world):
    assert world.run() == []
    assert world.counts() == (1, 1)
    push = world.ntfy[0]
    assert push["priority"] == 5
    assert push["click"] == f"{tracker.SHOP_URL}{TRI}?postal_code=90501"
    assert push["title"] == "2025 R1T Tri Max - $81,500"
    assert "Forest Green" in push["message"] and "Ocean Coast Signature" in push["message"]
    lookups = len(world.gets)
    assert world.run(5) == []
    assert world.counts() == (1, 1)
    assert len(world.gets) == lookups + 1  # No color lookups without a new match.


def test_unchanged_run_leaves_state_file_identical(world):
    world.run()
    before = world.state.read_text()
    world.run(5)
    assert world.state.read_text() == before


@pytest.mark.parametrize("off", [{"ext": "Forest Green"}, {"int": "Ocean Coast Signature"}])
def test_disabled_color_goes_to_discord_only(world, off):
    world.set_config(**off)
    assert world.run() == []
    assert world.counts() == (0, 1)
    world.set_config()
    world.run(5)
    assert world.counts() == (0, 1)  # Enabling later doesn't push old trucks.


@pytest.mark.parametrize("required,has_it,pushes", [
    (True, True, 1), (True, False, 0), (False, True, 1), (False, False, 1),
])
def test_all_terrain_filter(world, required, has_it, pushes):
    world.set_config(atp=required)
    if has_it:
        world.colors.add("ATP-001")
    assert world.run() == []
    assert world.counts() == (pushes, 1)
    text = world.discord[0]["embeds"][0]["description"]
    assert f"All-Terrain Package: {'yes' if has_it else 'no'}" in text


@pytest.mark.parametrize("allowed,state,name,pushes", [
    (True, "CA", "California", 1), (False, "CA", "California", 0),
    (False, "WA", "Washington", 1), (False, None, "unknown", 1),
])
def test_california_filter(world, allowed, state, name, pushes):
    world.set_config(ca=allowed)
    world.colors = {"EXP-FGR", "INT-OCDW", state}
    assert world.run() == []
    assert world.counts() == (pushes, 1)
    assert f"Location: {name}" in world.discord[0]["embeds"][0]["description"]


@pytest.mark.parametrize("state,zip_code", [("CA", "90501"), ("WA", "00000"), (None, "00000")])
def test_link_zip_depends_on_state(world, state, zip_code):
    world.colors = {"EXP-FGR", "INT-OCDW", state}
    world.run()
    link = f"{tracker.SHOP_URL}{TRI}?postal_code={zip_code}"
    assert world.ntfy[0]["click"] == link
    assert world.discord[0]["embeds"][0]["url"] == link


def test_test_notify_uses_saved_listing(world):
    world.run()
    assert tracker.test_notify(world.state) == []
    assert world.ntfy[1]["title"].startswith("TEST 2025 R1T Tri Max")
    assert TRI in world.ntfy[1]["click"]


def test_all_terrain_does_not_override_colors(world):
    world.set_config(atp=True, ext="Forest Green")
    world.colors.add("ATP-001")
    world.run()
    assert world.counts() == (0, 1)


def test_unknown_all_terrain_still_pushes(world):
    world.set_config(atp=True)
    world.fail["lookup"] = http_error(500)
    world.run()
    assert world.counts() == (1, 1)


def test_repo_config_is_valid():
    assert tracker.load_config(tracker.ROOT / "config.json")[-1] is None


def test_unknown_color_still_pushes(world):
    world.colors = set()
    assert world.run() == []
    assert world.counts() == (1, 1)
    assert "Exterior: unknown" in world.ntfy[0]["message"]


def test_failed_lookup_still_pushes_and_reports(world):
    world.fail["lookup"] = http_error(429)
    assert len(world.run()) == 4
    assert world.counts() == (1, 1)
    assert len(world.gets) == 5  # Stops at the first refusal for each kind.


@pytest.mark.parametrize("text", [
    "{not json", "[]", "{}",
    json.dumps({"push_exteriors": {"Forrest Green": False}, "push_interiors": {}}),
])
def test_bad_config_pushes_and_reports(world, text):
    world.config.write_text(text)
    errors = world.run()
    assert len(errors) == 1 and "config.json" in errors[0]
    assert world.counts() == (1, 1)


def test_short_disappearance_does_not_realert(world):
    world.run()
    world.feed = EMPTY
    world.run(5)
    world.feed = FEED
    world.run(50)
    assert world.counts() == (1, 1)
    assert "missing_since" not in world.state.read_text()


@pytest.mark.parametrize("checked_while_gone", [True, False])
def test_relisting_after_an_hour_realerts(world, checked_while_gone):
    world.run()
    world.feed = EMPTY
    world.run(5)
    if checked_while_gone:
        world.run(66)
    world.feed = FEED
    world.run(70)
    assert world.counts() == (2, 2)


@pytest.mark.parametrize("bad", ["ntfy", "discord"])
def test_failed_channel_is_retried_alone(world, bad):
    world.fail[bad] = http_error(500)
    assert any(e.startswith(bad) for e in world.run())
    del world.fail[bad]
    assert world.run(5) == []
    assert world.counts() == (1, 1)


def test_missing_secret_is_reported(world, monkeypatch):
    monkeypatch.delenv("NTFY_TOPIC")
    assert world.run() == ["ntfy: missing secret NTFY_TOPIC"]
    assert world.counts() == (0, 1)


def test_errors_do_not_leak_urls(world):
    world.fail.update(discord=http_error(404), ntfy=http_error(404))
    assert "secret" not in " ".join(world.run())


@pytest.mark.parametrize("body", [b"<html><p>oops", b"<html></html>"])
def test_malformed_feed_leaves_state_alone(world, body):
    world.run()
    before = world.state.read_text()
    world.feed = body
    with pytest.raises((ParseError, ValueError)):
        world.run(5)
    assert world.state.read_text() == before


@pytest.mark.parametrize("code,requests", [(403, 1), (429, 1), (503, 2)])
def test_retry_policy(world, code, requests):
    world.fail["feed"] = http_error(code)
    with pytest.raises(urllib.error.HTTPError):
        world.run()
    assert len(world.gets) == requests


def test_weekly_heartbeat(world):
    world.run()
    world.run(60 * 24 * 6)
    assert len(world.beats) == 1
    world.run(60 * 24 * 7)
    assert len(world.beats) == 2


def test_dry_run_sends_and_saves_nothing(world):
    assert world.run(dry_run=True) == []
    assert world.counts() == (0, 0) and not world.beats
    assert not world.state.exists()
