"""GA4 Admin API: lists the properties you have access to. (venv required)

list_properties and get_property accept an injectable client so tests can
substitute a mock.
"""
import argparse
import json
import sys

from ga4_common import format_api_error, get_admin_client


def list_properties(client=None):
    client = client or get_admin_client()
    out = []
    for summary in client.list_account_summaries():
        for ps in summary.property_summaries:
            out.append(
                {
                    "account": summary.display_name,
                    "property_id": ps.property.split("/")[-1],
                    "property_name": ps.display_name,
                }
            )
    return out


# The account summaries above carry only an id and a display name. Two fields a
# marketer cannot infer live on the full Property resource instead:
#
#   currency_code  the currency revenue is reported in. It does NOT follow from
#                  the country or the language: a property measured here runs on
#                  Asia/Seoul time and reports in USD, so reading its revenue as
#                  won is out by roughly 1300x with nothing to hint at it.
#   time_zone      what "today" and "28daysAgo" resolve against — the property's
#                  timezone, not the machine's.
#
# Report responses also carry these, but only runReport-family ones do; a
# realtime response has no metadata block at all. Fetching them once at property
# selection means every skill knows the currency **before** running a query
# rather than discovering it in the output.
def get_property(property_id, client=None):
    """Full property record: currency, timezone, name, account."""
    from google.analytics.admin_v1beta.types import GetPropertyRequest

    client = client or get_admin_client()
    prop = client.get_property(GetPropertyRequest(name=f"properties/{property_id}"))
    return {
        "property_id": str(property_id),
        "property_name": prop.display_name,
        "account": prop.account,
        "currency_code": prop.currency_code,
        "time_zone": prop.time_zone,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="GA4 Admin API")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list-properties", help="List accessible properties")
    gp = sub.add_parser("get-property", help="Currency, timezone and name for one property")
    gp.add_argument("property_id")
    args = ap.parse_args(argv)

    try:
        if args.cmd == "list-properties":
            print(json.dumps(list_properties(), ensure_ascii=False, indent=2))
        elif args.cmd == "get-property":
            print(json.dumps(get_property(args.property_id), ensure_ascii=False, indent=2))
    except Exception as e:  # noqa: BLE001 - the CLI turns this into a friendly JSON error
        print(json.dumps(format_api_error(e), ensure_ascii=False, indent=2))
        sys.exit(1)


if __name__ == "__main__":
    main()
