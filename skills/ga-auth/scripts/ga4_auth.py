"""Saves the selected GA4 property to .ga4/config.json. (stdlib only)

Login itself is handled by ga4_login.py; this script persists the result of
the property selection.
"""
import argparse
import json
import re
import sys
from datetime import datetime, timezone

from ga4_common import save_config

# A GA4 property ID is digits only (e.g. 123456789). Things marketers commonly
# confuse it with:
#  - a measurement ID `G-XXXXXXXXXX` — that's for web streams and doesn't work
#    with the Data API
#  - `properties/123456789` — the API path form. Only the digits are needed.
# Saving it as-is surfaces as a confusing API error much later, at analysis
# time, making the root cause hard to find.
NUMERIC_ID = re.compile(r"\d+")

# Keeps the hint from being empty even if a ValueError that skipped _with_hint
# slips through.
FALLBACK_HINT = (
    "Check the list of accessible properties with ga4_admin.py list-properties, "
    "then try again."
)
PROPERTIES_PREFIX = "properties/"

# The GA4 web UI puts the property ID straight into its own URL as `p<digits>`
# (…/analytics/web/#/p123456789/reports/…). Asked "what's your property ID?",
# pasting that URL is the single most natural thing a marketer does — the
# number is right there in what they pasted, so rejecting it with a generic
# "must be numeric" is a failure to read available input, not a real
# ambiguity. Matches the bare `p123456789` form too.
GA4_URL_PROPERTY = re.compile(r"(?:^|[/#])p(\d+)(?:[/?#]|$)")

# A value copied out of a spreadsheet cell formatted as a number
# ("123,456,789"). Matched as a WHOLE grouped number rather than by stripping
# every separator and re-testing: caught in review, the strip-then-test form
# silently concatenated two pasted IDs ("123456789\n987654321" ->
# "123456789987654321") into one bogus value that failed much later as
# "400 Invalid property ID" — the exact late failure this validation exists
# to prevent. Copying two cells out of a property list is a real thing to do.
_GROUPED_NUMBER = re.compile(r"^\d{1,3}(?:[,\s]\d{3})+$")

# Sanity bound on the grouped form only. "123,456,789 987,654,321" — two cells
# pasted on one line — is a valid group chain by the pattern above, so the
# pattern alone can't tell it from one number. Real GA4 property IDs run 9-10
# digits; two of them concatenated is 18+. This is a plausibility check, not a
# spec: a plain numeric ID never goes through it, so a future longer ID is
# unaffected.
_MAX_GROUPED_DIGITS = 15

# Other Google product IDs a marketer may reach for. Each gets its own
# sentence naming what they actually pasted, rather than the generic
# "must be numeric" — same treatment the G- measurement ID already had.
OTHER_ID_FORMS = (
    ("UA-", "a Universal Analytics property ID (the pre-GA4 product)"),
    ("GTM-", "a Google Tag Manager container ID"),
    ("AW-", "a Google Ads conversion ID"),
    ("DC-", "a Campaign Manager advertiser ID"),
)


def _with_hint(error, hint):
    """A ValueError that carries both error and hint. Follows this repo's shared convention of a hint attribute."""
    exc = ValueError(error)
    exc.hint = hint
    return exc


def normalize_property_id(raw):
    """Validates a property ID and returns it as a digit string. Raises ValueError if unrecognized."""
    value = str(raw).strip()
    if NUMERIC_ID.fullmatch(value):
        return value
    if value.startswith(PROPERTIES_PREFIX):
        rest = value[len(PROPERTIES_PREFIX):]
        if NUMERIC_ID.fullmatch(rest):
            return rest          # 'properties/123' is the API path form — accept it quietly
    # A pasted GA4 UI URL (or the bare p<digits> from it) carries the ID
    # unambiguously — read it rather than making the user hunt for it.
    m = GA4_URL_PROPERTY.search(value)
    if m:
        return m.group(1)
    # A spreadsheet-formatted number: unambiguous once the separators are gone.
    if _GROUPED_NUMBER.fullmatch(value):
        joined = re.sub(r"[,\s]", "", value)
        if len(joined) <= _MAX_GROUPED_DIGITS:
            return joined
    # error says what's wrong, hint says what to do — never repeat the same sentence twice.
    if value.upper().startswith("G-"):
        raise _with_hint(
            f"{value!r} is a measurement ID (for web streams) — analysis needs a numeric property ID.",
            "Get the list of accessible properties with ga4_admin.py list-properties "
            "and choose from there. You can also check under GA4 Admin -> Property "
            "Settings.",
        )
    upper = value.upper()
    for prefix, description in OTHER_ID_FORMS:
        if upper.startswith(prefix):
            raise _with_hint(
                f"{value!r} is {description} — analysis needs a GA4 numeric property ID.",
                "Get the list of accessible properties with ga4_admin.py list-properties "
                "and choose from there. You can also check under GA4 Admin -> Property "
                "Settings.",
            )
    raise _with_hint(
        f"A property ID must be numeric (e.g. 123456789): {value!r}",
        "Check the list of accessible properties with ga4_admin.py list-properties. "
        "If you are looking at the GA4 web UI, the ID is also in its URL, right after "
        "the /p (…/analytics/web/#/p123456789/…) — you can paste that whole URL here.",
    )


def save_property(property_id, name=None, account=None,
                  currency_code=None, time_zone=None) -> dict:
    """Persists the property selection, including its currency and timezone.

    currency_code and time_zone come from ga4_admin.py get-property (this script
    is stdlib-only and cannot call the API itself, hence passing them in). They
    are stored because neither can be inferred and both change what an answer
    means: a property measured here runs on Asia/Seoul time and reports revenue
    in USD, so reading it as won is out by roughly 1300x. Report responses carry
    them too, but only for the runReport family — realtime responses have no
    metadata block, so without this the currency would be unknowable there.

    Written as None when not supplied rather than omitted, so a config saved by
    an older version and one saved without the lookup look the same to readers:
    absent means "not known", never "no currency".
    """
    cfg = {
        "property_id": normalize_property_id(property_id),
        "property_name": name,
        "account": account,
        "currency_code": currency_code,
        "time_zone": time_zone,
        "saved_at": datetime.now(timezone.utc).isoformat(),
    }
    save_config(cfg)
    return cfg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Save GA4 property")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("save-property", help="Save the property ID")
    sp.add_argument("property_id")
    sp.add_argument("--name")
    sp.add_argument("--account")
    # Both come from ga4_admin.py get-property. See save_property's docstring for
    # why they are worth a second call at selection time.
    sp.add_argument("--currency", help="Reporting currency, e.g. USD")
    sp.add_argument("--time-zone", dest="time_zone", help="Property timezone, e.g. Asia/Seoul")
    args = ap.parse_args(argv)
    if args.cmd == "save-property":
        try:
            cfg = save_property(args.property_id, args.name, args.account,
                                args.currency, args.time_zone)
        except ValueError as e:
            # Always a single clean JSON blob for the marketer — never show a
            # stack trace. hint must never be an empty string. An empty hint
            # occupies the "what to do next" slot while saying nothing, which
            # defeats the whole reason this project has a hint field.
            print(json.dumps({
                "ok": False,
                "error": str(e),
                "hint": getattr(e, "hint", None) or FALLBACK_HINT,
            }, ensure_ascii=False, indent=2))
            sys.exit(1)
        except OSError as e:
            print(json.dumps({
                "ok": False,
                "error": f"Failed to save the config: {e}",
                "hint": "Check that the .ga4 directory is writable.",
            }, ensure_ascii=False, indent=2))
            sys.exit(1)
        print(json.dumps(cfg, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
