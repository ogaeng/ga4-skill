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
    # error says what's wrong, hint says what to do — never repeat the same sentence twice.
    if value.upper().startswith("G-"):
        raise _with_hint(
            f"{value!r} is a measurement ID (for web streams) — analysis needs a numeric property ID.",
            "Get the list of accessible properties with ga4_admin.py list-properties "
            "and choose from there. You can also check under GA4 Admin -> Property "
            "Settings.",
        )
    raise _with_hint(
        f"A property ID must be numeric (e.g. 123456789): {value!r}",
        "Check the list of accessible properties with ga4_admin.py list-properties.",
    )


def save_property(property_id, name=None, account=None) -> dict:
    cfg = {
        "property_id": normalize_property_id(property_id),
        "property_name": name,
        "account": account,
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
    args = ap.parse_args(argv)
    if args.cmd == "save-property":
        try:
            cfg = save_property(args.property_id, args.name, args.account)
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
