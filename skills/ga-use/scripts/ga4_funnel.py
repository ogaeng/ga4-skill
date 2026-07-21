"""Run the GA4 Data API runFunnelReport. (v1alpha, requires venv)

Funnel (conversion/drop-off) report. Extended JSON spec (stdin or --input):
{
  "steps": [
    {"name": "Page view", "event_name": "page_view"},
    {"name": "Add to cart", "event_name": "add_to_cart", "within_duration_seconds": 3600},
    {"name": "Purchase", "event_name": "purchase"}
  ],
  "is_open_funnel": false,
  "date_ranges": [{"start_date": "28daysAgo", "end_date": "today"}],
  "funnel_visualization_type": "STANDARD_FUNNEL",   // or TRENDED_FUNNEL
  "funnel_breakdown": {"dimension": "deviceCategory", "limit": 5},
  "limit": 250
}

Each step is defined by exactly one of event_name / field(+value|in_list) /
filter_expression (full control). Shaping the two sub-reports
(funnel_table, funnel_visualization) and the CLI live in the shared module.
runFunnelReport is v1alpha, so it uses AlphaAnalyticsDataClient (get_alpha_data_client).
"""
from ga4_common import get_alpha_data_client
from ga4_reporting import check_spec_keys, run_cli, shape_funnel_response

DEFAULT_RANGE = {"start_date": "7daysAgo", "end_date": "today"}
VIZ_TYPES = ("STANDARD_FUNNEL", "TRENDED_FUNNEL")

# The top-level keys build_funnel_request actually reads. Other keys
# (dimension_filter, segments, funnel_next_action, metric_filter, etc.) used
# to be silently ignored — you'd think you set a filter, but got unfiltered
# data with no warning, so the numbers were silently wrong. Even where GA4
# itself supports these, this script doesn't (see "Unsupported (excluded)
# features" in references/analysis-guide.md), so instead of silently
# swallowing them, we explain why and block before the API call.
KNOWN_SPEC_KEYS = {
    "steps", "is_open_funnel", "date_ranges",
    "funnel_visualization_type", "funnel_breakdown", "limit",
}
UNSUPPORTED_KEY_REASONS = {
    "dimension_filter": "Request-level filters are unsupported here — only per-step filters via steps[].field/value.",
    "metric_filter": "Funnel does not support metric filters.",
    "segments": "Segment comparison is unsupported in this script.",
    "funnel_next_action": "Next-action analysis is unsupported in this script.",
}


def _check_known_keys(spec):
    # Delegate to the shared function so all five scripts follow the same rule
    # (including camelCase guidance).
    check_spec_keys(spec, KNOWN_SPEC_KEYS, UNSUPPORTED_KEY_REASONS, "ga4_funnel.py")


# ---- step filter leaves -----------------------------------------------------

def _field_leaf(node):
    from google.analytics.data_v1alpha.types import (
        FunnelFieldFilter,
        FunnelFilterExpression,
        InListFilter,
        StringFilter,
    )

    field = node["field"]
    case_sensitive = bool(node.get("case_sensitive", False))
    if "in_list" in node:
        values = node["in_list"]
        if not isinstance(values, (list, tuple)):
            raise ValueError(f"in_list must be a list of values: {values!r}")
        ff = FunnelFieldFilter(
            field_name=field,
            in_list_filter=InListFilter(
                values=[str(v) for v in values], case_sensitive=case_sensitive
            ),
        )
        return FunnelFilterExpression(funnel_field_filter=ff)
    if "value" not in node:
        raise ValueError(f"field definition requires value or in_list: {node!r}")
    match = node.get("match_type", "EXACT")
    try:
        match_type = StringFilter.MatchType[match]
    except KeyError:
        raise ValueError(
            f"Unknown match_type: {match!r}. "
            "Must be one of EXACT, CONTAINS, BEGINS_WITH, ENDS_WITH, FULL_REGEXP, PARTIAL_REGEXP."
        )
    ff = FunnelFieldFilter(
        field_name=field,
        string_filter=StringFilter(
            match_type=match_type, value=str(node["value"]), case_sensitive=case_sensitive
        ),
    )
    return FunnelFilterExpression(funnel_field_filter=ff)


def _event_leaf(node):
    from google.analytics.data_v1alpha.types import FunnelEventFilter, FunnelFilterExpression

    return FunnelFilterExpression(
        funnel_event_filter=FunnelEventFilter(event_name=node["event_name"])
    )


def build_funnel_filter_expression(node):
    """Recursively convert a dict node into a FunnelFilterExpression (step filter_expression, full control)."""
    from google.analytics.data_v1alpha.types import (
        FunnelFilterExpression,
        FunnelFilterExpressionList,
    )

    if "and" in node:
        return FunnelFilterExpression(and_group=FunnelFilterExpressionList(
            expressions=[build_funnel_filter_expression(n) for n in node["and"]]))
    if "or" in node:
        return FunnelFilterExpression(or_group=FunnelFilterExpressionList(
            expressions=[build_funnel_filter_expression(n) for n in node["or"]]))
    if "not" in node:
        return FunnelFilterExpression(not_expression=build_funnel_filter_expression(node["not"]))
    if "event_name" in node:
        return _event_leaf(node)
    if "field" in node:
        return _field_leaf(node)
    raise ValueError(f"Unknown filter shape: {node!r}")


# ---- step assembly ----------------------------------------------------------

def _step(s):
    from google.analytics.data_v1alpha.types import FunnelStep

    if not isinstance(s, dict):
        raise ValueError(f"steps item must be an object: {s!r}")
    name = s.get("name")
    if not name:
        raise ValueError(f"step requires name: {s!r}")
    modes = [k for k in ("event_name", "field", "filter_expression") if k in s]
    if len(modes) != 1:
        raise ValueError(
            f"step '{name}' must be defined with exactly one of event_name, field, filter_expression. "
            f"Found: {modes}"
        )
    mode = modes[0]
    if mode == "event_name":
        expr = _event_leaf(s)
    elif mode == "field":
        expr = _field_leaf(s)
    else:
        fx = s["filter_expression"]
        if not isinstance(fx, dict):
            raise ValueError(f"filter_expression must be an object: {fx!r}")
        expr = build_funnel_filter_expression(fx)

    kw = {"name": name, "filter_expression": expr}
    if "is_directly_followed_by" in s:
        kw["is_directly_followed_by"] = bool(s["is_directly_followed_by"])
    if "within_duration_seconds" in s:
        secs = s["within_duration_seconds"]
        if not isinstance(secs, int) or isinstance(secs, bool):
            raise ValueError(f"within_duration_seconds must be an integer (seconds): {secs!r}")
        from google.protobuf.duration_pb2 import Duration

        kw["within_duration_from_prior_step"] = Duration(seconds=secs)
    return FunnelStep(**kw)


# ---- request assembly ----------------------------------------------------

def build_funnel_request(property_id, spec):
    from google.analytics.data_v1alpha.types import (
        DateRange,
        Dimension,
        Funnel,
        FunnelBreakdown,
        RunFunnelReportRequest,
    )

    _check_known_keys(spec)
    steps = spec.get("steps")
    # Check the list type first: a non-list value like a dict gets an accurate
    # message (distinct from empty/single-item cases).
    if steps is not None and not isinstance(steps, list):
        raise ValueError(f"steps must be a list: {steps!r}")
    if not steps:
        raise ValueError("steps is required: specify at least 2 funnel steps.")
    if len(steps) < 2:
        raise ValueError("A funnel requires at least 2 steps.")

    funnel = Funnel(
        is_open_funnel=bool(spec.get("is_open_funnel", False)),
        steps=[_step(s) for s in steps],
    )

    viz = spec.get("funnel_visualization_type", "STANDARD_FUNNEL")
    if viz not in VIZ_TYPES:
        raise ValueError(
            f"Unknown funnel_visualization_type: {viz!r}. "
            "Must be one of STANDARD_FUNNEL, TRENDED_FUNNEL."
        )

    ranges = spec.get("date_ranges") or [DEFAULT_RANGE]
    kwargs = {
        "property": f"properties/{property_id}",
        "date_ranges": [
            DateRange(start_date=r["start_date"], end_date=r["end_date"]) for r in ranges
        ],
        "funnel": funnel,
        "funnel_visualization_type": RunFunnelReportRequest.FunnelVisualizationType[viz],
    }

    bd = spec.get("funnel_breakdown")
    if bd is not None:
        if not isinstance(bd, dict):
            raise ValueError(f"funnel_breakdown must be an object: {bd!r}")
        dim = bd.get("dimension")
        if not dim:
            raise ValueError("funnel_breakdown requires dimension.")
        fb_kwargs = {"breakdown_dimension": Dimension(name=dim)}
        if "limit" in bd:
            fb_kwargs["limit"] = bd["limit"]
        kwargs["funnel_breakdown"] = FunnelBreakdown(**fb_kwargs)

    if "limit" in spec:
        kwargs["limit"] = spec["limit"]

    return RunFunnelReportRequest(**kwargs)


# ---- execution --------------------------------------------------------------

def run_funnel_report(property_id, spec, client=None):
    if client is None:
        client = get_alpha_data_client()
    resp = client.run_funnel_report(build_funnel_request(property_id, spec))
    # With breakdown, rows expand to step x breakdown value, so missing-step
    # detection no longer applies.
    step_names = None
    if not spec.get("funnel_breakdown"):
        step_names = [s.get("name") for s in spec.get("steps", []) if isinstance(s, dict)]
    return shape_funnel_response(resp, step_names=step_names)


# ---- CLI ----------------------------------------------------------------

def main(argv=None):
    run_cli(run_funnel_report, "GA4 Data API runFunnelReport(v1alpha)", argv)


if __name__ == "__main__":
    main()
