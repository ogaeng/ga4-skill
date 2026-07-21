"""GA4 Admin API: lists the properties you have access to. (venv required)

list_properties accepts an injectable client so tests can substitute a mock.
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


def main(argv=None):
    ap = argparse.ArgumentParser(description="GA4 Admin API")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list-properties", help="List accessible properties")
    args = ap.parse_args(argv)

    try:
        if args.cmd == "list-properties":
            print(json.dumps(list_properties(), ensure_ascii=False, indent=2))
    except Exception as e:  # noqa: BLE001 - the CLI turns this into a friendly JSON error
        print(json.dumps(format_api_error(e), ensure_ascii=False, indent=2))
        sys.exit(1)


if __name__ == "__main__":
    main()
