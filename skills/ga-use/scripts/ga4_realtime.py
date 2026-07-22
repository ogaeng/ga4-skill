"""Run the GA4 Data API runRealtimeReport. (requires venv)

Queries realtime activity from the last 30 minutes. Extended JSON spec
(stdin or --input):
{
  "dimensions": ["country", "eventName"],
  "metrics": ["activeUsers", "eventCount"],
  "minute_ranges": [{"start_minutes_ago": 29, "end_minutes_ago": 0, "name": "last30"}],
  "dimension_filter": { ... },   // same syntax as ga4_query
  "metric_filter": { ... },
  "order_bys": [ ... ],
  "limit": 100
}
Filtering, ordering, and response shaping live in the shared ga4_reporting module.
Realtime supports only a limited set of dimensions/metrics (see references/analysis-guide.md).
"""
from ga4_common import get_data_client
from ga4_reporting import (
    build_filter_expression,
    require_string_list,
    build_order_bys,
    check_spec_keys,
    run_cli,
    shape_report_response,
)


# ---- request assembly ------------------------------------------------------

# Keys _minute_range actually reads, for the per-entry unknown-key check.
MINUTE_RANGE_KEYS = {"start_minutes_ago", "end_minutes_ago", "name"}


def _minute_range(r):
    from google.analytics.data_v1beta.types import MinuteRange

    if not isinstance(r, dict):
        raise ValueError(f"minute_ranges item must be an object: {r!r}")
    # camelCase ("startMinutesAgo") was silently ignored, leaving the window at
    # its default instead of the requested one — a realtime number for a
    # different period than the one asked about.
    check_spec_keys(r, MINUTE_RANGE_KEYS, script="minute_ranges item")
    kw = {}
    if "start_minutes_ago" in r:
        kw["start_minutes_ago"] = r["start_minutes_ago"]
    if "end_minutes_ago" in r:
        kw["end_minutes_ago"] = r["end_minutes_ago"]
    if r.get("name"):
        kw["name"] = r["name"]
    return MinuteRange(**kw)


KNOWN_SPEC_KEYS = {
    "dimensions", "metrics", "minute_ranges", "dimension_filter", "metric_filter",
    "order_bys", "limit",
}
UNSUPPORTED_KEY_REASONS = {
    "date_ranges": "Realtime has no configurable period (fixed to the last 30 minutes) — "
                   "use minute_ranges to narrow the window, or ga4_query.py for past periods.",
    "offset": "Realtime reports do not support offset (skipping pages).",
}


def build_realtime_request(property_id, spec):
    from google.analytics.data_v1beta.types import (
        Dimension,
        Metric,
        RunRealtimeReportRequest,
    )

    check_spec_keys(spec, KNOWN_SPEC_KEYS, UNSUPPORTED_KEY_REASONS, "ga4_realtime.py")
    kwargs = {
        "property": f"properties/{property_id}",
        "dimensions": [Dimension(name=d)
                       for d in require_string_list(spec.get("dimensions"), "dimensions")],
        "metrics": [Metric(name=m)
                    for m in require_string_list(spec.get("metrics"), "metrics")],
        "limit": spec.get("limit", 100),
    }
    mr = spec.get("minute_ranges")
    if mr:
        if not isinstance(mr, list):
            raise ValueError(f"minute_ranges must be a list: {mr!r}")
        kwargs["minute_ranges"] = [_minute_range(r) for r in mr]
    if spec.get("dimension_filter"):
        kwargs["dimension_filter"] = build_filter_expression(spec["dimension_filter"], "dimension")
    if spec.get("metric_filter"):
        kwargs["metric_filter"] = build_filter_expression(spec["metric_filter"], "metric")
    order_bys = build_order_bys(spec.get("order_bys"))
    if order_bys:
        kwargs["order_bys"] = order_bys
    return RunRealtimeReportRequest(**kwargs)

# ---- execution --------------------------------------------------------------

def run_realtime_report(property_id, spec, client=None):
    if client is None:
        client = get_data_client()
    resp = client.run_realtime_report(build_realtime_request(property_id, spec))
    return shape_report_response(resp)


# ---- CLI ----------------------------------------------------------------

def main(argv=None):
    run_cli(run_realtime_report, "GA4 Data API runRealtimeReport", argv)


if __name__ == "__main__":
    main()
