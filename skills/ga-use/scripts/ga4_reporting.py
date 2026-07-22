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


# Keys each filter leaf actually reads. Anything else is a typo or a
# camelCase spelling, and silently ignoring it changes the result rather than
# merely losing a detail — see the comment in _dimension_leaf.
DIMENSION_LEAF_KEYS = {"field", "value", "in_list", "match_type", "case_sensitive"}
METRIC_LEAF_KEYS = {"metric", "op", "value", "from", "to"}


# ---- filter builders -------------------------------------------------------

def filter_value(v, where):
    """Reject null where a filter comparison value is expected.

    On the string side `str(None)` is the literal text "None", so a null value
    silently became a filter for rows whose value is the word "None" — which
    matches nothing, returning a confident zero. Worse, the empty-response note
    in shape_report_response then reassures the reader that zero is the real
    answer rather than a broken request. On the numeric side it leaked a raw
    `TypeError: float() argument must be a string or a real number`.
    """
    if v is None:
        raise ValueError(
            f"{where} cannot be null. A null comparison value silently becomes the literal "
            'text "None" (matching nothing) instead of erroring. Provide an actual value, '
            "or drop the filter entirely if you did not mean to filter."
        )
    return v


def numeric_value(v):
    from google.analytics.data_v1beta.types import NumericValue

    # bool is a subtype of int, so exclude it explicitly
    if isinstance(v, int) and not isinstance(v, bool):
        return NumericValue(int64_value=v)
    return NumericValue(double_value=float(v))


def _dimension_leaf(node):
    from google.analytics.data_v1beta.types import Filter, FilterExpression

    # camelCase here silently changes WHICH ROWS MATCH rather than erroring:
    # "matchType" leaves match_type at its EXACT default, so a CONTAINS filter
    # quietly becomes an exact-match one and returns a different (usually much
    # smaller) set. The official GA4 REST docs use camelCase, and the guide
    # warns that only snake_case is read — but that protection lived only in
    # the top-level check_spec_keys, never in the filter leaves.
    check_spec_keys(node, DIMENSION_LEAF_KEYS, script="dimension filter condition")
    field = node["field"]
    case_sensitive = as_bool(node.get("case_sensitive"), "case_sensitive")
    if "in_list" in node:
        values = node["in_list"]
        # A string would silently be split character-by-character into a bogus
        # filter, so reject it explicitly.
        if not isinstance(values, (list, tuple)):
            raise ValueError(f"in_list must be a list of values: {values!r}")
        return FilterExpression(filter=Filter(
            field_name=field,
            in_list_filter=Filter.InListFilter(
                values=[str(filter_value(v, "in_list entry")) for v in values],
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
            value=str(filter_value(node["value"], "dimension filter value")),
            case_sensitive=case_sensitive,
        ),
    ))


def _metric_leaf(node):
    from google.analytics.data_v1beta.types import Filter, FilterExpression

    check_spec_keys(node, METRIC_LEAF_KEYS, script="metric filter condition")
    metric = node["metric"]
    op = node.get("op")
    if op == "between":
        if "from" not in node or "to" not in node:
            raise ValueError(f"between filter requires both from and to: {node!r}")
        return FilterExpression(filter=Filter(
            field_name=metric,
            between_filter=Filter.BetweenFilter(
                from_value=numeric_value(filter_value(node["from"], "between's from")),
                to_value=numeric_value(filter_value(node["to"], "between's to")),
            ),
        ))
    if "value" not in node:
        raise ValueError(f"metric filter requires value: {node!r}")
    if op == "!=":
        eq = FilterExpression(filter=Filter(
            field_name=metric,
            numeric_filter=Filter.NumericFilter(
                operation=Filter.NumericFilter.Operation["EQUAL"],
                value=numeric_value(filter_value(node["value"], "metric filter value")),
            ),
        ))
        return FilterExpression(not_expression=eq)
    if op not in NUM_OP:
        raise ValueError(f"Unknown metric op: {op!r}")
    return FilterExpression(filter=Filter(
        field_name=metric,
        numeric_filter=Filter.NumericFilter(
            operation=Filter.NumericFilter.Operation[NUM_OP[op]],
            value=numeric_value(filter_value(node["value"], "metric filter value")),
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


COMBINATOR_KEYS = ("and", "or", "not")


def reject_stray_leaf_keys(node, leaf_keys, where, fix_hint=None,
                           combinator_is_dropped=False):
    """Reject a node that mixes and/or/not with a key that would be dropped.

    Only one of the two can take effect, and the other vanishes with no error —
    silently discarding half of what was asked for, so the request reads as
    "filter applied" when only part of it was, producing a plausible-looking
    wrong number.

    This has surfaced in four separate positions (two filter builders, funnel
    step level, and cross-kind leaf keys), so it lives here as one shared check
    rather than being re-enumerated per call site — a new builder should call
    this instead of hand-rolling the guard and risking a fifth gap.

    leaf_keys: every key that would be ignored, NOT just the one matching this
    node's kind — a cross-wired key (a "field" inside a metric_filter) is
    dropped exactly as silently as a matching one.

    combinator_is_dropped: which side actually loses. The two call sites are
    opposites, and saying the wrong one would send the reader after the wrong
    key. In the filter builders, and/or/not is checked first and wins, so the
    leaf key is dropped (the default). At the funnel step level it inverts:
    the mode key (event_name/field/filter_expression) is what _step reads, and
    the step's own and/or/not is what nothing ever reads.
    """
    if not isinstance(node, dict):
        return
    combinators = [k for k in COMBINATOR_KEYS if k in node]
    if not combinators:
        return
    stray = [k for k in leaf_keys if k in node]
    if not stray:
        return
    dropped, kept = (combinators, stray) if combinator_is_dropped else (stray, combinators)
    # "not" takes a single object, and/or take a list — emitting the list form
    # for "not" hands the reader a spec that fails when they follow it (caught
    # in review).
    first = combinators[0]
    if fix_hint:
        fix = fix_hint
    elif first == "not":
        fix = (
            f'Move it inside {first!r} instead: {{"not": {{"{stray[0]}": ...}}}} '
            "(not takes a single condition, not a list)."
        )
    else:
        fix = (
            f"Move it inside the {first!r} list instead: "
            f'{{"{first}": [{{"{stray[0]}": ...}}, ...]}}'
        )
    raise ValueError(
        f"{where} mixes {combinators} with {stray}, but {dropped} is silently ignored "
        f"— only {kept} takes effect. {fix}"
    )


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
    # Both leaf keys, not just this kind's: a cross-wired key (a "field" in a
    # metric_filter) next to a combinator is dropped just as silently, and the
    # cross-wiring mistake is one people demonstrably make — see the
    # kind-mismatch branches at the end of this function.
    reject_stray_leaf_keys(node, ("field", "metric"), "Filter condition")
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
    # The two shapes are easy to cross-wire (dimension_filter uses "field",
    # metric_filter uses "metric"+"op"), and this is the one place that
    # mistake reaches — it used to fall through to a bare repr with no fix.
    # Name the mismatch instead of leaving Claude to reverse-engineer it from
    # what it already wrote (see "friendly error messages" tests below).
    if kind == "metric" and "field" in node:
        raise ValueError(
            f"Unknown filter shape: {node!r}. This is a metric_filter, so use "
            '{"metric": "...", "op": ">", "value": ...} — "field" belongs to '
            "dimension_filter, not metric_filter."
        )
    if kind == "dimension" and "metric" in node:
        raise ValueError(
            f"Unknown filter shape: {node!r}. This is a dimension_filter, so "
            'use {"field": "...", "value": "..."} — "metric"/"op" belong to '
            "metric_filter, not dimension_filter."
        )
    raise ValueError(
        f"Unknown filter shape: {node!r}. "
        'Example: {"field": "eventName", "value": "purchase"} '
        'or {"metric": "eventCount", "op": ">", "value": 10}'
    )


# ---- ordering ---------------------------------------------------------------

def require_string_list(value, where, allow_objects=False):
    """Reject a bare string where a list of names is expected.

    A Python string is iterable, so `[Dimension(name=d) for d in "eventName"]`
    silently builds NINE dimensions named 'e','v','e','n','t','N','a','m','e'
    instead of failing. GA4 then answers about a field the caller never wrote —
    observed: `metrics: "eventCount"` came back as
    "400 Did you mean date? Field e is not a valid dimension", which is close
    to undebuggable from the message alone.
    """
    if value is None:
        return []
    if isinstance(value, str):
        raise ValueError(
            f"{where} must be an array of names, not a single string: {value!r}. "
            f'Wrap it in an array — ["{value}"]. (A bare string is read '
            "character-by-character, which silently produces one entry per letter.)"
        )
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{where} must be an array of names: {value!r}")
    items = list(value)
    if allow_objects:
        # ga4_query's metrics also accepts {"name", "expression"} objects, and
        # its own _metric() gives a clear message for anything else.
        return items
    # Everywhere else only names are valid, and a non-string element used to
    # reach the protobuf constructor and leak a raw
    # "AttributeError: 'ProtoType' object has no attribute 'DESCRIPTOR'" —
    # meaningless to a marketer, and a hintless error besides.
    bad = [v for v in items if not isinstance(v, str)]
    if bad:
        raise ValueError(
            f"{where} must contain only names (strings): {bad!r}. "
            'Write them as plain strings — ["eventCount", "totalUsers"].'
        )
    return items


def as_bool(value, where, default=False):
    """Read a boolean option, rejecting the truthy-string trap.

    `bool("false")` is True in Python, so a quoted "false" flips the option to
    its opposite with no error. That INVERTS results rather than degrading
    them: order_bys' `desc: "false"` sorts descending (confirmed live: returned
    the top sellers when the caller asked for the bottom), and funnel's
    `is_open_funnel: "false"` silently opens the funnel. JSON has real
    booleans, so a string here is always a mistake worth naming.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raise ValueError(
        f"{where} must be true or false (a JSON boolean), not {value!r}. "
        'Note that the string "false" is not the boolean false — it reads as '
        "true and would silently give you the opposite of what you asked for."
    )


DATE_RANGE_KEYS = {"start_date", "end_date", "name"}


def build_date_ranges(ranges, alpha=False):
    """Build DateRange entries, validating each one's shape first.

    All three period-taking scripts (query, pivot, funnel) built these inline
    and identically, so a missing/typo'd key surfaced as a raw
    `KeyError: 'end_date'` — which reaches the marketer as
    `{"error": "'end_date'"}`, a quoted key name explaining nothing, plus the
    generic "check your auth" hint that actively points the wrong way. An
    unknown key was ignored outright.

    alpha: runFunnelReport is v1alpha and its DateRange is a DISTINCT type from
    v1beta's — passing the wrong one fails with "expected <class 'DateRange'>
    got <class '...v1beta...DateRange'>", so the caller must say which API it
    is building for. (Caught by the funnel tests when this was first shared.)
    """
    if alpha:
        from google.analytics.data_v1alpha.types import DateRange
    else:
        from google.analytics.data_v1beta.types import DateRange

    if not isinstance(ranges, list):
        raise ValueError(
            f"date_ranges must be an array: {ranges!r}. "
            'Wrap it in an array even for a single period — '
            '[{"start_date": "28daysAgo", "end_date": "today"}]'
        )
    out = []
    for r in ranges:
        if not isinstance(r, dict):
            raise ValueError(
                f"date_ranges item must be an object: {r!r}. "
                'Example: {"start_date": "28daysAgo", "end_date": "today"}'
            )
        check_spec_keys(r, DATE_RANGE_KEYS, script="date_ranges item")
        missing = [k for k in ("start_date", "end_date") if k not in r]
        if missing:
            raise ValueError(
                f"date_ranges item is missing {', '.join(missing)}: {r!r}. "
                'Both are required — {"start_date": "28daysAgo", "end_date": "today"}'
            )
        kw = {"start_date": r["start_date"], "end_date": r["end_date"]}
        if r.get("name"):
            kw["name"] = r["name"]
        out.append(DateRange(**kw))
    return out


ORDER_BY_KEYS = {"metric", "dimension", "desc"}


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
        # An unknown key here silently INVERTS the ranking rather than merely
        # dropping a detail: "desc" defaults to False, so {"metric": "...",
        # "descending": true} (the camelCase spelling the official GA4 REST
        # docs use) sorts ASCENDING with no error. Confirmed live: a "top 3
        # items by revenue" query returned the three WORST sellers (37.8 vs
        # the real top of 2269) and read as a perfectly normal result. The
        # top-level spec has had check_spec_keys guarding exactly this class
        # of mistake for a while; nested objects like this one never got it.
        check_spec_keys(o, ORDER_BY_KEYS, script="order_bys item")
        desc = as_bool(o.get("desc"), "order_bys item's desc")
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
    # totalPurchasers is a deduplicated unique-purchaser count, same category
    # as activeUsers/totalUsers, but the name doesn't end in "Users" so the
    # suffix check below never caught it. Confirmed live on a production
    # property (30-day window): summed across a date split, 176 vs a true total of 169
    # (+4%); across deviceCategory, 171 vs 169 — a purchaser active on
    # multiple days/devices counted once per row, same failure mode as the
    # activeUsers example above. firstTimePurchasers was checked too and is
    # NOT included here: summed across the same date split it matched the
    # true total exactly (138 == 138) — a first purchase happens in exactly
    # one row, so it's genuinely safe to sum. Don't add it without re-checking.
    "totalPurchasers",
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
    # A no-dimension metrics-only query over a period/filter with zero
    # matching data comes back with headers AND rows both empty — GA4 omits
    # the usual single "totals" row entirely rather than returning one row
    # with a 0 value. Confirmed live on a production property: both a real
    # metric with a pre-launch date range (itemRevenue, 2020-01-01) and a
    # metric the property has simply never recorded (refundAmount) produced
    # this identical empty shape. Mutually exclusive with the non-additive
    # note above (that one requires dim_headers to be non-empty), so there's
    # no collision. Without this, the bare {"metric_headers": [], "rows": []}
    # reads exactly like something broke, when it usually just means "zero"
    # — a real risk of Claude telling the marketer "couldn't retrieve this"
    # instead of "zero for this period."
    if not dim_headers and not met_headers and not rows:
        # Phrased without asserting the request had no dimensions: this
        # function only ever sees the response, never the spec, so it cannot
        # actually know that. Observed for the metrics-only shape, but state
        # only what's true unconditionally and point at request.spec for the
        # rest.
        out["note"] = (
            "GA4 returned no headers or rows at all. This usually means zero matching data "
            "rather than a broken request — GA4 omits the totals row entirely instead of "
            "returning one with value 0. Check request.spec (below) for what was actually asked."
        )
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
