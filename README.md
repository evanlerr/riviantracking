# R1T listing alerts

Watches for used Gen 2 Rivian R1T Tri and Quad listings. Discord gets every
match. ntfy pushes to your phone only when the truck's exterior **and** interior
are both `true` in `config.json`.

Listings come from [Roamer's](https://evroamer.com/inventory) Atom feed: one
request per check, plus up to 24 color lookups when a new match appears. Nothing
is requested from Rivian.

## Choose colors

Edit `config.json` (GitHub's website works). Changes apply from the next check.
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
