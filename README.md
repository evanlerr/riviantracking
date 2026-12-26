# R1T listing alerts

Watches for used Gen 2 Rivian R1T Tri and Quad listings. Discord gets every
match. ntfy pushes to your phone only when the truck passes every filter in
`config.json`: its exterior **and** interior are both `true`, and it has the
All-Terrain Package if you require it. California trucks can be excluded. Each listing alerts once; price changes
don't alert.

Listings come from [Roamer's](https://evroamer.com/inventory) Atom feed: one
request per check, plus color, package and state lookups (usually under 45, one per second) when a new match appears. Nothing
is requested from Rivian.

## Choose what reaches your phone

Edit `config.json` (GitHub's website works). Changes apply from the next check.
Set `require_all_terrain_package` to `true` to push only trucks with that package.
It means the factory package, not just all-terrain wheels.
Set `in_california` to `false` to keep trucks located in California off your
phone; trucks in other states are unaffected.
Keep every name and only change `true`/`false`. If the file is invalid, every
match pushes and the run fails, so a typo can't hide a truck.

## Setup

1. In Discord: channel settings > Integrations > Webhooks > New Webhook, then
   copy its URL.
2. Make a private ntfy topic name, and subscribe to it in the ntfy app. Anyone
   who knows the name can read it.

       python3 -c "import secrets; print('r1t-' + secrets.token_hex(16))"

3. Store the secrets. Each command prompts for its value.

       gh secret set DISCORD_WEBHOOK_URL
       gh secret set NTFY_TOPIC
       gh secret set ZIP_CODE

4. Send a test message:

       gh workflow run check.yml -f test_notify=true

## Develop

    uv run pytest
    uv run python tracker.py --dry-run

The dry run reads the live feed but sends nothing and doesn't change
`state.json`.

## Limits

- GitHub can delay or drop scheduled runs when it is busy.
- The feed doesn't say which states a truck can be sold in. Check Rivian's page.
