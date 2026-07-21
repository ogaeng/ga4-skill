"""Shared builder for GA4 report requests. (some functions require venv)

Filter expressions, ordering, and numeric conversion are shared by runReport /
runRealtimeReport / runPivotReport (and any future report with the same filter
syntax). Response shaping is shared too, since the rows structure is identical:
shape_report_response is shared by all three reports, and Pivot's
shape_pivot_response reuses it, appending only aggregates on top. CLI execution
(run_cli) is shared by **all five scripts** (query, realtime, pivot, cohort,
funnel), so the request provenance appended here applies to all five reports.
google types are lazily imported inside functions (response shaping is pure Python).
"""

# ---- spec key validation --------------------------------------------------
#
# The five scripts share filter/order syntax, but **which top-level keys each one
# reads differs** (pivot doesn't read top-level order_bys/limit, realtime doesn't
# read date_ranges). Silently dropping an unknown key would produce plausible-looking
# numbers with the user's requested period or filter silently missing, and since the
# provenance run_cli attaches **echoes the user's spec verbatim**, a wrong result would
# look confirmed rather than wrong. So we block this before the call.
#
# In particular, the official GA4 REST docs use camelCase (dateRanges, dimensionFilter,
# orderBys), but these scripts only read snake_case. That's the most common mistake,
# so we call it out separately.
import re as _re

_CAMEL_BOUNDARY = _re.compile(r"(?<!^)(?=[A-Z])")


def to_snake(key):
    return _CAMEL_BOUNDARY.sub("_", key).lower()


def check_spec_keys(spec, known, unsupported=None, script=None):
    """Check whether the spec's top-level keys are ones this script actually reads.

    known: the set of keys actually read. unsupported: {key: reason} — keys to
    explain as unsupported.
    """
    if not isinstance(spec, dict):
        raise ValueError(f"spec must be an object: {spec!r}")
    unknown = [k for k in spec if k not in known]
    if not unknown:
        return

    details = []
    for k in unknown:
        snake = to_snake(k)
        if snake != k and snake in known:
            details.append(f"{k} (use {snake} instead — this script only reads snake_case)")
        elif unsupported and k in unsupported:
            details.append(f"{k} ({unsupported[k]})")
        elif unsupported and snake != k and snake in unsupported:
            # An "unsupported" key written in camelCase. If it were snake_case it would
            # get an explanation; if the explanation disappears just because the name
            # differs, the guidance aimed at exactly this camelCase mistake never surfaces.
            details.append(f"{k} ({unsupported[snake]})")
        else:
            details.append(repr(k))
    where = f"{script} does not " if script else ""
    raise ValueError(
        f"{where}support these keys: {'; '.join(details)}. "
        f"Supported keys: {', '.join(sorted(known))}. "
        "If it's a typo, fix it; if it's an unsupported feature, remove it from the spec and retry."
    )


NUM_OP = {
    ">": "GREATER_THAN",
    ">=": "GREATER_THAN_OR_EQUAL",
    "<": "LESS_THAN",
    "<=": "LESS_THAN_OR_EQUAL",
    "=": "EQUAL",
}


# ---- filter builders -------------------------------------------------------

def numeric_value(v):
    from google.analytics.data_v1beta.types import NumericValue

    # bool is a subtype of int, so exclude it explicitly
    if isinstance(v, int) and not isinstance(v, bool):
        return NumericValue(int64_value=v)
    return NumericValue(double_value=float(v))


def _dimension_leaf(node):
    from google.analytics.data_v1beta.types import Filter, FilterExpression

    field = node["field"]
    case_sensitive = bool(node.get("case_sensitive", False))
    if "in_list" in node:
        values = node["in_list"]
        # A string would silently be split character-by-character into a bogus
        # filter, so reject it explicitly.
        if not isinstance(values, (list, tuple)):
            raise ValueError(f"in_list must be a list of values: {values!r}")
        return FilterExpression(filter=Filter(
            field_name=field,
            in_list_filter=Filter.InListFilter(
                values=[str(v) for v in values],
                case_sensitive=case_sensitive,
            ),
        ))
    if "value" not in node:
        raise ValueError(f"dimension filter requires value: {node!r}")
    match = node.get("match_type", "EXACT")
    try:
        match_type = Filter.StringFilter.MatchType[match]
    except KeyError:
        raise ValueError(
            f"Unknown match_type: {match!r}. "
            "Must be one of EXACT, CONTAINS, BEGINS_WITH, ENDS_WITH, FULL_REGEXP, PARTIAL_REGEXP."
        )
    return FilterExpression(filter=Filter(
        field_name=field,
        string_filter=Filter.StringFilter(
            match_type=match_type,
            value=str(node["value"]),
            case_sensitive=case_sensitive,
        ),
    ))


def _metric_leaf(node):
    from google.analytics.data_v1beta.types import Filter, FilterExpression

    metric = node["metric"]
    op = node.get("op")
    if op == "between":
        if "from" not in node or "to" not in node:
            raise ValueError(f"between filter requires both from and to: {node!r}")
        return FilterExpression(filter=Filter(
            field_name=metric,
            between_filter=Filter.BetweenFilter(
                from_value=numeric_value(node["from"]),
                to_value=numeric_value(node["to"]),
            ),
        ))
    if "value" not in node:
        raise ValueError(f"metric filter requires value: {node!r}")
    if op == "!=":
        eq = FilterExpression(filter=Filter(
            field_name=metric,
            numeric_filter=Filter.NumericFilter(
                operation=Filter.NumericFilter.Operation["EQUAL"],
                value=numeric_value(node["value"]),
            ),
        ))
        return FilterExpression(not_expression=eq)
    if op not in NUM_OP:
        raise ValueError(f"Unknown metric op: {op!r}")
    return FilterExpression(filter=Filter(
        field_name=metric,
        numeric_filter=Filter.NumericFilter(
            operation=Filter.NumericFilter.Operation[NUM_OP[op]],
            value=numeric_value(node["value"]),
        ),
    ))


def _filter_group(node, key, kind):
    """Validate and return the child list of an and/or node.

    If it weren't a list, this used to leak a raw Python error
    ("string indices must be integers") with no clue what was wrong. and/or
    must be **an array of multiple conditions**.
    """
    children = node[key]
    if not isinstance(children, list):
        raise ValueError(
            f"Filter's {key!r} must be an array of conditions: {children!r}. "
            f'If there is only one condition, wrap it in an array — {{"{key}": [{{...}}]}}'
        )
    return [build_filter_expression(n, kind) for n in children]


def build_filter_expression(node, kind):
    """Recursively convert a dict node into a FilterExpression. kind: 'dimension'|'metric'."""
    from google.analytics.data_v1beta.types import FilterExpression, FilterExpressionList

    # If this isn't an object, the `in` checks below either fall through to
    # substring matching on a string or blow up on a bool
    # (observed: {"not": true} -> "argument of type 'bool' is not iterable").
    if not isinstance(node, dict):
        raise ValueError(
            f"Filter condition must be an object: {node!r}. "
            'Example: {"field": "eventName", "value": "purchase"} '
            'or {"metric": "eventCount", "op": ">", "value": 10}'
        )
    if "and" in node:
        return FilterExpression(and_group=FilterExpressionList(
            expressions=_filter_group(node, "and", kind)))
    if "or" in node:
        return FilterExpression(or_group=FilterExpressionList(
            expressions=_filter_group(node, "or", kind)))
    if "not" in node:
        return FilterExpression(not_expression=build_filter_expression(node["not"], kind))
    if kind == "dimension" and "field" in node:
        return _dimension_leaf(node)
    if kind == "metric" and "metric" in node:
        return _metric_leaf(node)
    raise ValueError(f"Unknown filter shape: {node!r}")


# ---- ordering ---------------------------------------------------------------

def build_order_bys(specs):
    if not specs:
        return None
    from google.analytics.data_v1beta.types import OrderBy

    # The list validation that pivots/steps/cohorts have was missing here, so a
    # malformed shape leaked as "'str' object has no attribute 'get'".
    if not isinstance(specs, list):
        raise ValueError(
            f"order_bys must be an array: {specs!r}. "
            'Wrap it in an array even with a single sort key — [{"metric": "eventCount", "desc": true}]'
        )
    out = []
    for o in specs:
        if not isinstance(o, dict):
            raise ValueError(
                f"order_bys item must be an object: {o!r}. "
                'Example: {"metric": "eventCount", "desc": true}'
            )
        desc = bool(o.get("desc", False))
        if "metric" in o:
            out.append(OrderBy(metric=OrderBy.MetricOrderBy(metric_name=o["metric"]), desc=desc))
        elif "dimension" in o:
            out.append(OrderBy(dimension=OrderBy.DimensionOrderBy(dimension_name=o["dimension"]), desc=desc))
        else:
            raise ValueError(f"order_bys item requires a metric or dimension key: {o!r}")
    return out


# ---- response shaping -------------------------------------------------------

def _shape_rows(rows, dim_headers, met_headers):
    """Read a row list by header index and convert it to a list of dicts. (pure Python)"""
    out = []
    for r in rows:
        row = {}
        for i, h in enumerate(dim_headers):
            row[h] = r.dimension_values[i].value
        for i, h in enumerate(met_headers):
            row[h] = r.metric_values[i].value
        out.append(row)
    return out


# ---- non-additive metrics ---------------------------------------------------
#
# User and session counts are **deduplicated** values, so summing rows split by
# dimension inflates them beyond the true total: a user spanning multiple
# days/countries is counted once per row. Observed (production property, 2026-06):
# daily activeUsers summed to 1,000 vs the true monthly total of 900 — 13% too high.
# Count metrics like eventCount, by contrast, match exactly at 10,000.
#
# "How many users this month?" is the single most common question a marketer asks,
# so this mistake fails silently with a plausible-looking number. If a true total is
# needed, query again separately with no dimensions.
NON_ADDITIVE_METRICS = {
    "sessions", "engagedSessions", "dauPerMau", "dauPerWau", "wauPerMau",
}
# Ones detected by name (this also catches custom metrics and cohort metrics):
# - Any metric ending in "Users" is a deduplicated user count in GA4
#   (activeUsers, totalUsers, newUsers, active7DayUsers, cohortActiveUsers, ...).
# - Rates and averages are meaningless to sum in the first place.
#
# Hints are matched **case-sensitively**. Matching lowercase too would catch
# letters that happen to appear inside a custom metric name — e.g. "generate_lead"
# contains "rate" inside "generate". GA4 metric names are camelCase, so an inner
# word always starts uppercase, which is enough here; only the leading word is
# lowercase (averageSessionDuration), so prefixes are checked separately.
NON_ADDITIVE_NAME_HINTS = ("Rate", "Percent", "Average", "PerUser", "PerSession")
NON_ADDITIVE_PREFIXES = ("average", "percent")


def _is_non_additive(name):
    return (
        name in NON_ADDITIVE_METRICS
        or name.endswith("Users")
        or name.startswith(NON_ADDITIVE_PREFIXES)
        or any(hint in name for hint in NON_ADDITIVE_NAME_HINTS)
    )


def non_additive_metrics(metric_headers):
    """Pick out metric names whose rows must not be summed."""
    return [name for name in metric_headers if _is_non_additive(name)]


def _add_non_additive_note(out, dim_headers, met_headers):
    """Attach a warning when a dimension-split result contains non-additive metrics.

    With no dimensions (a single total row), there's nothing to sum, so this
    is skipped.
    """
    if not dim_headers:
        return
    found = non_additive_metrics(met_headers)
    if not found:
        return
    out["non_additive_metrics"] = found
    out["note"] = (
        "The following metrics are deduplicated values, so summing rows overstates the true total: "
        f"{', '.join(found)}. "
        "If you need a true total, query again for the same period with no dimensions."
    )
    # NOTE: "note" is shared with shape_funnel_response (which uses it for missing
    # steps). Right now the two paths never collide (funnel only goes through
    # shape_funnel_response, everything else only through shape_report_response),
    # but the moment a non-additive check is added to funnel, one message will
    # silently overwrite the other. At that point, split the key or merge the
    # two messages — check here first.


def shape_report_response(resp):
    """Shape a RunReportResponse/RunRealtimeReportResponse into a common dict.

    Both response types share the same dimension_headers/metric_headers/rows
    structure, so reading by header index works for both. (pure Python — no
    google types needed)

    The response's row_count is 'the total number of matching rows', which
    differs from the row count actually returned once limit truncates rows.
    Dropping this value would make it impossible to tell whether a Top-N result
    is the whole dataset or a slice, silently leading to wrong conclusions — so
    total_row_count/truncated are appended only when truncation happened
    (the shape is unchanged when nothing was truncated).
    """
    dim_headers = [h.name for h in resp.dimension_headers]
    met_headers = [h.name for h in resp.metric_headers]
    rows = _shape_rows(resp.rows, dim_headers, met_headers)
    out = {
        "dimension_headers": dim_headers,
        "metric_headers": met_headers,
        "row_count": len(rows),
        "rows": rows,
    }
    # Some response types have no row_count, so guard with getattr.
    total = getattr(resp, "row_count", None)
    if total is not None and total > len(rows):
        out["total_row_count"] = total
        out["truncated"] = True
    _add_non_additive_note(out, dim_headers, met_headers)
    return out


def shape_pivot_response(resp):
    """Shape a RunPivotReportResponse. (pure Python)

    rows has the same structure as shape_report_response, so it's reused; when
    metric_aggregations was requested, the resulting aggregates are filled in
    under a separate key in the same shape. The pivot axis dimension values
    themselves are already present in rows, so they're omitted from pivot_headers.

    Truncation is determined differently than for runReport-style responses.
    RunPivotReportResponse has **no** top-level row_count, so there's no single
    overall row count to report (hence total_row_count is not attached at the
    top level). Instead, cardinality is tracked per axis (observed):
    pivot_headers[i].row_count is the total number of values for that axis, and
    len(pivot_headers[i].pivot_dimension_headers) is the number actually
    returned. Comparing the two tells us whether each axis was truncated, so
    this is exposed as pivot_axes, and if any axis was truncated, a top-level
    truncated=True is attached (the shape is unchanged when nothing was
    truncated).

    Why the key is returned_values rather than returned: the top-level
    row_count in this same output counts the cross-product **rows** (axis 3 x
    axis 3 = 9), while this value counts that axis's **values** (3) — they
    count different things. Calling it returned would be misread as "3 rows
    returned", which would look like a contradiction between the two numbers.

    pivot_axes is in **request order** — axis i corresponds to
    request.spec.pivots[i]. Since run_cli always attaches request provenance to
    CLI output, each axis's field_names can be recovered from there, so its
    name isn't duplicated here.
    """
    out = shape_report_response(resp)
    aggregates = getattr(resp, "aggregates", None)
    if aggregates:
        out["aggregates"] = _shape_rows(aggregates, out["dimension_headers"], out["metric_headers"])

    axes = []
    for ph in getattr(resp, "pivot_headers", None) or []:
        returned = len(ph.pivot_dimension_headers)
        total = ph.row_count
        axes.append({
            "returned_values": returned,
            "total_row_count": total,
            "truncated": total > returned,
        })
    if axes:
        out["pivot_axes"] = axes
        if any(a["truncated"] for a in axes):
            out["truncated"] = True
    return out


def _shape_funnel_sub(sub):
    """Shape one funnel sub-report (FunnelSubReport) into a dict. (pure Python)

    Unlike runReport-style responses, GA4 funnel sub-reports return more
    metric_headers than a row's actual metric_values (observed: duplicated 2x).
    Indexing values by header count would raise IndexError, so each row's
    values are mapped only up to its actual value count (the duplicated tail is
    dropped), and the output headers are likewise trimmed to that effective
    count so they line up with the row keys. shape_report_response's strict
    mapping is left as-is for report/realtime/pivot; only funnel gets this
    lenient handling.
    """
    dim_headers = [h.name for h in sub.dimension_headers]
    met_headers = [h.name for h in sub.metric_headers]
    rows = list(sub.rows)
    # Effective header count = the number of values a row actually carries
    # (observed to be uniform). With no rows, keep the headers as-is.
    n_dim = min(len(dim_headers), max((len(r.dimension_values) for r in rows), default=len(dim_headers)))
    n_met = min(len(met_headers), max((len(r.metric_values) for r in rows), default=len(met_headers)))
    eff_dim = dim_headers[:n_dim]
    eff_met = met_headers[:n_met]
    # Safe per-row mapping: even if some row has fewer values (non-uniform),
    # zip stops at the shorter side, so only the values present are captured,
    # with no IndexError.
    shaped = []
    for r in rows:
        row = {}
        for h, v in zip(eff_dim, r.dimension_values):
            row[h] = v.value
        for h, v in zip(eff_met, r.metric_values):
            row[h] = v.value
        shaped.append(row)
    return {
        "dimension_headers": eff_dim,
        "metric_headers": eff_met,
        "row_count": len(shaped),
        "rows": shaped,
    }


def shape_funnel_response(resp, step_names=None):
    """Shape a RunFunnelReportResponse. (pure Python)

    The two FunnelSubReports, funnel_table and funnel_visualization, are each
    shaped with _shape_funnel_sub. Only sub-reports with content (headers or
    rows present) are added to the output (STANDARD only fills table, TRENDED
    also fills visualization).

    When step_names is given, missing steps are reported: GA4 omits the row for
    any step that zero users reached, so the response alone can't distinguish
    "the step is missing" from "the step had zero users". Rather than
    fabricating a zero-value row (which would mix API-provided values with
    inferred ones), we only report which step was absent.

    Do not assume missing steps form a trailing suffix — an open funnel can have
    zeros in the middle only (observed: with 2 of 3 steps present, rows "1. "
    and "3. " arrive). So the "N. " prefix (1-based step number) in each row
    label is parsed to identify which steps actually arrived. If even one label
    fails to parse, the whole determination is abandoned — better to say
    nothing than to confidently name the wrong step.
    (Callers don't pass step_names when using breakdown, since rows then expand
    to step x breakdown value and this no longer applies.)
    """
    out = {}
    table = getattr(resp, "funnel_table", None)
    if table is not None and (table.dimension_headers or table.metric_headers or table.rows):
        out["funnel_table"] = _shape_funnel_sub(table)
    viz = getattr(resp, "funnel_visualization", None)
    if viz is not None and (viz.dimension_headers or viz.metric_headers or viz.rows):
        out["funnel_visualization"] = _shape_funnel_sub(viz)

    table_out = out.get("funnel_table")
    if step_names and table_out is not None:
        rows = table_out.get("rows", [])
        seen = set()
        for r in rows:
            idx = str(r.get("funnelStepName", "")).partition(".")[0].strip()
            if idx.isdigit():
                seen.add(int(idx) - 1)
        # Trust this only when every label was successfully parsed (abandon the
        # determination on a parse failure or duplicate index).
        if len(seen) == len(rows):
            missing = [n for i, n in enumerate(step_names) if i not in seen]
            if missing:
                out["steps_without_data"] = missing
                # NOTE: "note" is also used by _add_non_additive_note. See the
                # comment above — adding a non-additive check to funnel would
                # cause one of the two to overwrite the other.
                out["note"] = (
                    f"Only {len(seen)} of the {len(step_names)} requested steps are in the response. "
                    f"The rest ({', '.join(missing)}) have no row in the response — GA4 omits the row "
                    "for any step that zero users reached, so this usually means zero users."
                )
    return out


# ---- shared CLI helper -------------------------------------------------------

def run_cli(runner, description, argv=None):
    """Read stdin/--input JSON, run runner(property_id, spec), and print friendly JSON.

    Shared by the query, realtime, and pivot CLIs. On success it prints the
    result dict with indent=2; JSON parse failures, a missing property, and
    runner exceptions are all converted into a friendly JSON error plus
    sys.exit(1). (Since the audience is non-technical marketers, a raw
    traceback must never be shown.)
    """
    import argparse
    import json
    import sys
    from pathlib import Path

    from ga4_common import format_api_error, load_config

    ap = argparse.ArgumentParser(description=description)
    ap.add_argument("--property")
    ap.add_argument("--input", help="Path to a request JSON file (defaults to stdin)")
    args = ap.parse_args(argv)

    try:
        raw = (
            Path(args.input).read_text(encoding="utf-8")
            if args.input
            else sys.stdin.read()
        )
        spec = json.loads(raw)
    except (OSError, json.JSONDecodeError) as e:
        print(json.dumps({
            "ok": False,
            "error": f"Failed to read request JSON: {e}",
            "hint": "Pass a valid JSON spec via stdin or --input.",
        }, ensure_ascii=False))
        sys.exit(1)

    pid = args.property or (load_config() or {}).get("property_id")
    if not pid:
        print(json.dumps({
            "ok": False,
            "error": "No property_id found",
            "hint": "Connect a GA4 property first using the ga-auth skill.",
        }, ensure_ascii=False))
        sys.exit(1)
    try:
        result = runner(pid, spec)
        # Attach request context so results can be traced back when recombined.
        # When running several queries and combining them, the output alone
        # should reveal which period/filter each result came from. The
        # original dict is not mutated (the caller may reuse the runner's
        # return value).
        if isinstance(result, dict):
            result = {**result, "request": {"property_id": pid, "spec": spec}}
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except Exception as e:  # noqa: BLE001 - CLI converts this into a friendly JSON error
        # What was attempted matters even more on failure (same provenance as
        # the success path). format_api_error is a shared function duplicated
        # per skill, so it's appended here without touching its contract.
        # Mind the spread order: ok/error/hint must come first so a larger spec
        # doesn't push hint further down. Flipping it to
        # {"request": ..., **format_api_error(e)} would silently break readability.
        err = {**format_api_error(e), "request": {"property_id": pid, "spec": spec}}
        print(json.dumps(err, ensure_ascii=False, indent=2))
        sys.exit(1)
