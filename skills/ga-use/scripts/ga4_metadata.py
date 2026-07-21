"""GA4 metadata lookup. (requires venv)

- get-metadata: query available dimensions/metrics via the Data API getMetadata.
  Credentials come from token.json (get_data_client) — no ADC dependency.
"""
import argparse
import json
import sys

from ga4_common import format_api_error, get_data_client, load_config


def get_metadata(property_id, client=None):
    from google.analytics.data_v1beta.types import GetMetadataRequest

    if client is None:
        client = get_data_client()
    md = client.get_metadata(
        GetMetadataRequest(name=f"properties/{property_id}/metadata")
    )
    return {
        "dimensions": [
            {"api_name": d.api_name, "ui_name": d.ui_name} for d in md.dimensions
        ],
        "metrics": [
            {"api_name": m.api_name, "ui_name": m.ui_name} for m in md.metrics
        ],
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="GA4 metadata")
    sub = ap.add_subparsers(dest="cmd", required=True)
    mp = sub.add_parser("get-metadata", help="Available dimensions/metrics")
    mp.add_argument("--property")
    args = ap.parse_args(argv)

    if args.cmd == "get-metadata":
        pid = args.property or (load_config() or {}).get("property_id")
        if not pid:
            print(json.dumps({
                "ok": False,
                "error": "No property_id found",
                "hint": "Connect a GA4 property first using the ga-auth skill.",
            }, ensure_ascii=False))
            sys.exit(1)
        try:
            print(json.dumps(get_metadata(pid), ensure_ascii=False, indent=2))
        except Exception as e:  # noqa: BLE001 - CLI converts this into a friendly JSON error
            print(json.dumps(format_api_error(e), ensure_ascii=False, indent=2))
            sys.exit(1)


if __name__ == "__main__":
    main()
