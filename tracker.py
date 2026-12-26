"""Alert on used Gen 2 Rivian R1T Tri/Quad listings, using Roamer's Atom feed.

Discord gets every match. ntfy gets only matches that pass every filter in
config.json: exterior, interior, All-Terrain Package and California.
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

ROOT = Path(__file__).parent
FEED_URL = "https://evroamer.com/inventory.atom"
FEED_PARAMS = [
    ("condition", "PRE_OWNED_VEHICLE"),
    ("region", "US"),
    ("model[]", "R1T"),
    ("generation[]", "GEN-2"),
    ("sort", "newest"),
]
SHOP_URL = "https://rivian.com/configurations/inventory/pre-owned/"
# Rivian hides California trucks from out-of-state ZIPs, so link with a local one.
CALIFORNIA_ZIP = "90501"
NTFY_URL = "https://ntfy.sh/"
USER_AGENT = "r1t-listing-alerts/1.0 (personal feed reader)"

MOTOR = re.compile(r"\b(Tri|Quad)\b")
LISTING_ID = re.compile(r"/inventory/([0-9a-f]{32})$")
ATOM = {"a": "http://www.w3.org/2005/Atom"}

FORGET_AFTER = timedelta(hours=1)
HEARTBEAT_EVERY = timedelta(days=7)
LOOKUP_PAUSE = 1.0
UNKNOWN = "unknown"
ALL_TERRAIN = ("features[]", "ATP-001")

EXTERIORS = {
    "Glacier White": "EXP-GWT",
    "LA Silver": "EXP-LSV",
    "Esker Silver": "EXP-ESV",
    "Limestone": "EXP-LST",
    "Half Moon Grey": "EXP-HMG",
    "El Cap Granite": "EXP-ELG",
    "Midnight": "EXP-MDN",
    "Forest Green": "EXP-FGR",
    "Launch Green": "EXP-LGR",
    "Storm Blue": "EXP-SBL",
    "Rivian Blue": "EXP-RBL",
    "Catalina Cove": "EXP-CBL",
    "Red Canyon": "EXP-CRD",
    "California Dune": "EXP-CDN",
    "Compass Yellow": "EXP-CYL",
    "Borealis": "EXP-BPR",
}
INTERIORS = {
    "Black Mountain": "INT-BMP",
    "Black Mountain Signature": "INT-PBMP",
    "Forest Edge + Warm Ash Wood": "INT-GRP",
    "Forest Edge + Brown Ash Wood": "INT-GRP2",
    "Ocean Coast": "INT-GYP",
    "Ocean Coast Signature": "INT-OCDW",
    "Slate Sky Signature": "INT-SSWW",
    "Sandstone + Dark Ash Wood": "INT-SND",
}

# Nearby states and those that usually have used R1Ts come first, because the
# lookup stops at the first hit.
STATES = {
    "California": "CA", "Washington": "WA", "Oregon": "OR", "Idaho": "ID",
    "Nevada": "NV", "Utah": "UT", "Arizona": "AZ", "Colorado": "CO",
    "Texas": "TX", "Florida": "FL", "Georgia": "GA", "Illinois": "IL",
    "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN", "Missouri": "MO",
    "New Hampshire": "NH", "Ohio": "OH", "Tennessee": "TN", "Virginia": "VA",
    "New York": "NY", "New Jersey": "NJ", "Pennsylvania": "PA", "Maryland": "MD",
    "North Carolina": "NC", "South Carolina": "SC", "Indiana": "IN",
    "Wisconsin": "WI", "Connecticut": "CT", "Montana": "MT", "New Mexico": "NM",
    "Oklahoma": "OK", "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA",
    "Alabama": "AL", "Arkansas": "AR", "Iowa": "IA", "Nebraska": "NE",
    "Delaware": "DE", "District of Columbia": "DC", "Maine": "ME",
    "Vermont": "VT", "Rhode Island": "RI", "West Virginia": "WV",
    "Mississippi": "MS", "Wyoming": "WY", "North Dakota": "ND",
    "South Dakota": "SD", "Alaska": "AK", "Hawaii": "HI",
}


# --- HTTP -------------------------------------------------------------------


def http(url, payload=None):
    headers = {"User-Agent": USER_AGENT}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read()


def describe(error):
    """Describe an error without its message, which could contain a secret URL."""
    code = getattr(error, "code", None)
    return f"{type(error).__name__}{f' {code}' if code else ''}"


# --- Feed -------------------------------------------------------------------


def parse_feed(xml):
    """Return {listing_id: {title, price, listed}} for every entry."""
    root = ET.fromstring(xml)
    if root.tag != f"{{{ATOM['a']}}}feed":
        raise ValueError("response is not an Atom feed")
    listings = {}
    for entry in root.findall("a:entry", ATOM):
        link = entry.find("a:link", ATOM)
        match = LISTING_ID.search(link.get("href", "") if link is not None else "")
        if not match:
            raise ValueError("feed entry has no recognizable listing ID")
        price = re.search(r"\$[\d,]*\d", entry.findtext("a:content", "", ATOM))
        listings[match[1]] = {
            "title": entry.findtext("a:title", "", ATOM).strip(),
            "price": price[0] if price else "price unknown",
            "listed": entry.findtext("a:published", "", ATOM),
        }
    return listings


def fetch_feed(extra=(), retry=True):
    url = f"{FEED_URL}?{urlencode([*FEED_PARAMS, *extra])}"
    try:
        return parse_feed(http(url))
    except urllib.error.HTTPError as error:
        if not retry or error.code in (403, 429):
            raise
    except OSError:
        if not retry:
            raise
    time.sleep(5)
    return parse_feed(http(url))


def matching(listings):
    return {k: v for k, v in listings.items() if MOTOR.search(v["title"])}


def lookup_option(ids, param, codes, enabled):
    """Find each listing's color or state by asking the feed for one at a time.

    Returns ({listing_id: name}, error or None). Enabled colors go first
    so a truck you want is identified soonest.
    """
    found = {}
    for name in sorted(codes, key=lambda n: not enabled.get(n, True)):
        if len(found) == len(ids):
            break
        time.sleep(LOOKUP_PAUSE)
        try:
            hits = fetch_feed([(param, codes[name])], retry=False)
        except (OSError, ValueError, ET.ParseError) as error:
            return found, f"{param} lookup stopped: {describe(error)}"
        for listing_id in ids & hits.keys():
            found.setdefault(listing_id, name)
    return found, None


def lookup_all_terrain(ids):
    """Return ({listing_id: "yes"/"no"/"unknown"}, error or None)."""
    time.sleep(LOOKUP_PAUSE)
    try:
        hits = fetch_feed([ALL_TERRAIN], retry=False)
    except (OSError, ValueError, ET.ParseError) as error:
        return dict.fromkeys(ids, UNKNOWN), f"All-Terrain lookup stopped: {describe(error)}"
    return {i: "yes" if i in hits else "no" for i in ids}, None


# --- Config and state -------------------------------------------------------


def load_config(path):
    """Return (exteriors, interiors, require_all_terrain, in_california, error).

    Any error turns filtering off.
    """
    try:
        config = json.loads(path.read_text())
        result = []
        for key, codes in (("push_exteriors", EXTERIORS), ("push_interiors", INTERIORS)):
            section = config[key]
            if section.keys() != codes.keys():
                names = ", ".join(sorted(section.keys() ^ codes.keys()))
                raise ValueError(f"{key}: misspelled or missing: {names}")
            if not all(isinstance(v, bool) for v in section.values()):
                raise ValueError(f"{key}: every value must be true or false")
            result.append(section)
        for key in ("require_all_terrain_package", "in_california"):
            if not isinstance(config[key], bool):
                raise ValueError(f"{key} must be true or false")
            result.append(config[key])
        return *result, None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return {}, {}, False, True, f"config.json is invalid, so every match pushes: {error}"


def load_state(path):
    if not path.exists():
        return {"last_heartbeat": None, "listings": {}}
    return json.loads(path.read_text())


def save_state(path, state):
    path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")


def update_presence(known, current, now):
    """Track listings that left the feed; forget them after FORGET_AFTER."""
    for listing_id in list(known):
        item = known[listing_id]
        if listing_id in current:
            since = item.pop("missing_since", None)
        else:
            since = item.setdefault("missing_since", now.isoformat())
        if since and now - datetime.fromisoformat(since) >= FORGET_AFTER:
            del known[listing_id]


# --- Notifications ----------------------------------------------------------


def shop_link(listing_id, item):
    if item.get("state") == "California":
        zip_code = CALIFORNIA_ZIP
    else:
        zip_code = os.environ.get("ZIP_CODE", "").strip()
    return SHOP_URL + listing_id + (f"?postal_code={zip_code}" if zip_code else "")


def listed_time(item):
    try:
        listed = datetime.fromisoformat(item["listed"])
    except ValueError:
        return "time unknown"
    return listed.astimezone(ZoneInfo("America/Los_Angeles")).strftime("%b %d, %I:%M %p PT")


def summary(item):
    return (
        f"Exterior: {item['exterior']}\n"
        f"Interior: {item['interior']}\n"
        f"All-Terrain Package: {item.get('all_terrain', UNKNOWN)}\n"
        f"Location: {item.get('state', UNKNOWN)}\n"
        f"Listed: {listed_time(item)}"
    )


def post_discord(payload):
    url = os.environ["DISCORD_WEBHOOK_URL"].strip()
    http(url, {**payload, "allowed_mentions": {"parse": []}})


def send_discord(listing_id, item):
    post_discord({
        "embeds": [{
            "title": f"{item['title']} - {item['price']}",
            "url": shop_link(listing_id, item),
            "description": summary(item)
            + f"\nPhone push: {'yes' if item['push'] else 'no (filtered by config.json)'}",
        }]
    })


def send_ntfy(listing_id, item):
    http(NTFY_URL, {
        "topic": os.environ["NTFY_TOPIC"].strip(),
        "title": f"{item['title']} - {item['price']}",
        "message": summary(item),
        "priority": 5,
        "tags": ["pickup_truck"],
        "click": shop_link(listing_id, item),
    })


def attempt(label, send, *args):
    """Send one notification. Returns an error string, or None on success."""
    try:
        send(*args)
    except KeyError as error:
        return f"{label}: missing secret {error.args[0]}"
    except (OSError, ValueError) as error:
        return f"{label}: {describe(error)}"


def deliver(known):
    """Send everything still unsent. The urgent channel goes first."""
    errors = []
    sent = {"ntfy": 0, "discord": 0}
    for channel, send in (("ntfy", send_ntfy), ("discord", send_discord)):
        for listing_id, item in known.items():
            if item[f"{channel}_done"]:
                continue
            if channel == "ntfy" and "missing_since" in item:
                continue  # Already gone; not worth waking anyone up.
            error = attempt(channel, send, listing_id, item)
            if error:
                errors.append(error)
            else:
                item[f"{channel}_done"] = True
                sent[channel] += 1
    print(f"Alerts sent: {sent['ntfy']} ntfy, {sent['discord']} Discord")
    return errors


def heartbeat(state, now):
    last = state["last_heartbeat"]
    if last and now - datetime.fromisoformat(last) < HEARTBEAT_EVERY:
        return None
    count = sum("missing_since" not in v for v in state["listings"].values())
    error = attempt("heartbeat", post_discord, {
        "content": f"R1T tracker is still running. Tri/Quad listings right now: {count}.",
        "flags": 4096,  # Discord's "suppress notifications" flag.
    })
    if not error:
        state["last_heartbeat"] = now.isoformat()
    return error


# --- Main -------------------------------------------------------------------


def run(config_path, state_path, dry_run=False, now=None):
    """Check once. Returns a list of errors; an empty list means all is well."""
    now = now or datetime.now(timezone.utc)
    errors = []
    state = load_state(state_path)
    known = state["listings"]
    exteriors, interiors, need_all_terrain, in_california, config_error = (
        load_config(config_path)
    )
    if config_error:
        errors.append(config_error)

    listings = fetch_feed()
    current = matching(listings)
    update_presence(known, current, now)

    new = current.keys() - known.keys()
    if new:
        ext, ext_error = lookup_option(new, "exterior[]", EXTERIORS, exteriors)
        inn, int_error = lookup_option(new, "interior[]", INTERIORS, interiors)
        atp, atp_error = lookup_all_terrain(new)
        states, state_error = lookup_option(new, "pre_owned_state", STATES, {})
        errors += [e for e in (ext_error, int_error, atp_error, state_error) if e]
        for listing_id in new:
            exterior = ext.get(listing_id, UNKNOWN)
            interior = inn.get(listing_id, UNKNOWN)
            location = states.get(listing_id, UNKNOWN)
            push = (
                exteriors.get(exterior, True)
                and interiors.get(interior, True)
                and not (need_all_terrain and atp[listing_id] == "no")
                and (in_california or location != "California")
            )
            known[listing_id] = {
                **current[listing_id],
                "exterior": exterior,
                "interior": interior,
                "all_terrain": atp[listing_id],
                "state": location,
                "push": push,
                "ntfy_done": not push,
                "discord_done": False,
            }
    print(f"{len(listings)} Gen 2 R1Ts, {len(current)} Tri/Quad, {len(new)} new")

    if dry_run:
        for listing_id in new:
            item = known[listing_id]
            print(f"\n{item['title']} - {item['price']}\n{summary(item)}")
            print(f"Phone push: {item['push']}\n{shop_link(listing_id, item)}")
        return errors

    errors += deliver(known)
    heartbeat_error = heartbeat(state, now)
    if heartbeat_error:
        errors.append(heartbeat_error)
    save_state(state_path, state)
    return errors


def test_notify(state_path):
    """Send a test alert, using a real listing if one is saved."""
    item = {
        "title": "2025 R1T Tri Max",
        "price": "$0",
        "listed": datetime.now(timezone.utc).isoformat(),
        "exterior": "Forest Green",
        "interior": "Ocean Coast Signature",
        "all_terrain": "no",
        "state": "California",
        "push": True,
    }
    listing_id = "0" * 32
    for listing_id, saved in load_state(state_path)["listings"].items():
        item.update(saved)
        break
    item.update(title=f"TEST {item['title']}", push=True)
    results = [attempt("ntfy", send_ntfy, listing_id, item),
               attempt("discord", send_discord, listing_id, item)]
    return [e for e in results if e]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="print alerts; send nothing and leave state.json alone")
    parser.add_argument("--test-notify", action="store_true",
                        help="send a test message to both channels")
    args = parser.parse_args()
    if args.test_notify:
        errors = test_notify(ROOT / "state.json")
    else:
        try:
            errors = run(ROOT / "config.json", ROOT / "state.json", args.dry_run)
        except (OSError, ValueError, ET.ParseError) as error:
            errors = [f"check failed: {describe(error)}"]
    for error in errors:
        print(f"ERROR: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
