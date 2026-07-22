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
# days/countries is counted once per row. Measured on a live property over one
# month: summing daily activeUsers came out 13% above the true monthly total.
# Count metrics like eventCount, by contrast, matched it exactly.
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
NON_ADDITIVE_NAME_HINTS = ("Rate", "Percent", "Average")
NON_ADDITIVE_PREFIXES = ("average", "percent")

# "PerUser"/"PerSession" used to be literal hints, which meant the rule only
# knew the two denominators someone had thought of. Every "per <something>"
# metric is a ratio, and summing a ratio across rows is meaningless whatever
# the denominator is, so match the shape instead.
#
# Found by measuring all 86 metrics a live property exposes, summed across a
# date split versus the true total. Two ratio metrics slipped through the
# literal hints, and both are ecommerce ones:
#   transactionsPerPurchaser        true 1.07  vs  daily sum 29.31
#   firstTimePurchasersPerNewUser   true 0.005 vs  daily sum 0.157
# "PerPurchaser" and "PerNewUser" simply were not in the list, and neither name
# ends in "Users" either — firstTimePurchasersPerNewUser ends in "User".
#
# Per[A-Z] rather than "Per": in camelCase an inner word always starts
# uppercase, so this matches "per <noun>" without matching a custom metric that
# merely contains the letters (e.g. a parameter named "temperature").
_PER_RATIO = _re.compile(r"Per[A-Z]")


def _is_non_additive(name):
    return (
        name in NON_ADDITIVE_METRICS
        or name.endswith("Users")
        or name.startswith(NON_ADDITIVE_PREFIXES)
        or any(hint in name for hint in NON_ADDITIVE_NAME_HINTS)
        or bool(_PER_RATIO.search(name))
    )


def non_additive_metrics(metric_headers):
    """Pick out metric names whose rows must not be summed."""
    return [name for name in metric_headers if _is_non_additive(name)]


def prepend_note(out, text):
    """Puts text at the front of out["note"], keeping anything already there.

    Every producer of "note" goes through this. They used to each assign the key
    directly, which is how one of them silently overwrote another; the ordering
    rule (most answer-changing message first) only works if adding is uniform.
    Mutates out, like the other _add_* helpers on this path.
    """
    existing = out.get("note")
    out["note"] = f"{text} Also: {existing}" if existing else text
    return out


# ---- what GA4 says about the response itself --------------------------------
#
# RunReportResponse.metadata carries seven signals and this skill read none of
# them. Two of them decide whether the numbers can be quoted at all:
#
#   sampling_metadatas       the report is an ESTIMATE from a sample, not a count
#   subject_to_thresholding  rows were withheld for privacy, so totals are short
#
# and data_loss_from_other_row means high-cardinality values were collapsed into
# an "(other)" bucket, so a "top N" is missing an unknown amount of tail.
#
# currency_code matters more than it looks. The property measured here runs on
# Asia/Seoul time and reports revenue in USD — a Korean marketer reading a dollar
# figure as won is off by roughly 1300x, and nothing in the response says
# otherwise. So the currency travels with the numbers, always.
#
# Realtime responses have no metadata field at all (checked against the type),
# hence the getattr guard rather than a try/except.
METADATA_ALERTS = (
    ("sampling", "These numbers are estimates from a sampled subset, not exact "
                 "counts. Say so when reporting them, and do not present small "
                 "differences between them as real."),
    ("subject_to_thresholding",
     "GA4 withheld some rows to protect user privacy, so the totals here are "
     "short by an unknown amount. Treat them as a lower bound."),
    ("data_loss_from_other_row",
     "Some dimension values were collapsed into a single \"(other)\" row because "
     "the dimension has too many distinct values. The breakdown is incomplete and "
     "its long tail is unrecoverable at this cardinality — narrow the query "
     "(filter, or a shorter period) if the tail matters."),
)


def _add_response_metadata(out, resp):
    meta = getattr(resp, "metadata", None)
    if meta is None:
        return out
    info = {}
    for field in ("currency_code", "time_zone", "empty_reason"):
        value = getattr(meta, field, None)
        if value:
            info[field] = value
    flags = {
        "sampling": bool(getattr(meta, "sampling_metadatas", ())),
        "subject_to_thresholding": bool(getattr(meta, "subject_to_thresholding", False)),
        "data_loss_from_other_row": bool(getattr(meta, "data_loss_from_other_row", False)),
    }
    info.update({k: v for k, v in flags.items() if v})
    if info:
        out["metadata"] = info
    # Reverse order so the most answer-changing alert ends up first.
    for key, text in reversed(METADATA_ALERTS):
        if flags.get(key):
            prepend_note(out, text)
    return out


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
    prepend_note(out, (
        "The following metrics are deduplicated values, so summing rows overstates the true total: "
        f"{', '.join(found)}. "
        "If you need a true total, query again for the same period with no dimensions."
    ))
    # NOTE: "note" now has EIGHT producers. Keep this list current — it named only
    # two for a while, and producers kept being added without updating it, which
    # is how a comment that reads as a completed survey becomes wrong. It has
    # now been corrected in three consecutive sessions; assume the next producer
    # will be added by someone who does not read this line, and check the count
    # against the code rather than trusting it.
    #   0. _add_response_metadata (sampled / withheld / "(other)" collapsed)
    #   1. this one (non-additive metrics)
    #   2. shape_report_response's empty-response note (headers and rows all empty)
    #   3. shape_funnel_response's missing-steps note
    #   4. add_empty_filter_note (zero rows behind a filter) — run_cli
    #   5. add_unset_dimension_note ("(not set)" rows) — run_cli
    #   6. add_missing_date_note (days GA4 dropped) — run_cli
    #   7. add_uninstrumented_metric_note (zero because untracked) — run_cli
    # 0 runs first inside shape_report_response, so 1 and 2 land after it and
    # keep its text via prepend_note — that is fine, because 0 is about whether
    # the numbers can be quoted at all and the later ones then read as detail.
    # 1 and 2 cannot both fire: this one needs dim_headers, that one needs them
    # empty. 3 is reachable only through the funnel path, which never runs 1 or 2.
    # 4-7 run in run_cli in that order, and each prepends rather than replaces
    # — the earlier text survives after "Also:". The ordering is ranked by how
    # much each changes the answer, so the last applied leads: 7 says the number
    # does not mean what it appears to mean at all; 6 says rows are missing from
    # what looks like a complete series; 5 says a breakdown row is not a
    # category; 4 says the number may be an artifact of the filter; 1-3 explain
    # a number that is real. None of 4-7 can fire on
    # funnel — funnel rejects top-level dimension_filter/metric_filter, reads no
    # `metrics` key, and keeps its rows inside funnel_table rather than at the
    # top level, so each guard misses independently.
    # Every producer must go through prepend_note rather than assigning "note"
    # directly; direct assignment is what let one silently overwrite another.
    # Adding a ninth producer, or a non-additive check to funnel, breaks this —
    # check here first, then either split the key or merge the messages.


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
    _add_response_metadata(out, resp)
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
        prepend_note(out, (
            "GA4 returned no headers or rows at all. This usually means zero matching data "
            "rather than a broken request — GA4 omits the totals row entirely instead of "
            "returning one with value 0. Check request.spec (below) for what was actually asked."
        ))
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


# ---- incompatible dimension/metric diagnosis ---------------------------------
#
# GA4 refuses certain dimension/metric combinations, and its own message is often
# unusable. Asking for totalRevenue together with itemRevenue returns, verbatim
# (observed on a live property):
#
#     "Please remove  to make the request compatible for example."
#
# The slot naming the field to remove is **empty**. That is worse than no message
# for our audience: format_api_error's generic hint says the error above usually
# states the cause directly, so it points the marketer at a blank. And this is not
# an exotic request — "show me total revenue and revenue per product" is a normal
# ecommerce question, because item-scoped revenue and event-scoped revenue simply
# cannot be summed in one report.
#
# Do NOT try to "simplify" this by parsing the field name out of GA4's message.
# It is unusable for two independently measured reasons. First, the name is
# empty for a whole set of metrics (totalRevenue, purchaseRevenue, itemRevenue,
# averagePurchaseRevenue — 12 of 33 observed failures carried no name at all).
# Second, when it *is* populated it names whichever conflicting field came first
# in the request, not the one at fault: [grossItemRevenue, eventCount] blames
# grossItemRevenue and [eventCount, grossItemRevenue] blames eventCount — same
# conflict, opposite verdict. It is *a* fix, never *the* fix.
#
# The Data API has a checkCompatibility RPC, but it cannot be handed the failing
# request: given an incompatible set it raises the same error instead of
# explaining it. What it *does* answer, for a request it accepts, is "which fields
# would break this one if you added them". So we ask it once per requested field
# in isolation, then intersect each answer with what the user actually asked for.
# A field appearing on both sides is a real conflict we can name.
#
# Verified on a live property: {totalRevenue, itemRevenue} -> names that pair;
# {itemName, sessions, totalRevenue} -> names (itemName, totalRevenue); and the
# compatible {sessions, itemRevenue} -> names nothing. Reporting no pair when
# there is no conflict matters as much as naming one when there is: a diagnosis
# that invents culprits would be another confident-but-wrong answer.

INCOMPATIBILITY_SIGNALS = (
    "dimensions & metrics are incompatible",    # runReport, observed
    "dimensions and metrics are incompatible",  # checkCompatibility, observed
)

# Each field costs one API call, all on an already-failing path. A spec this wide
# is not the ecommerce scope-mixing case this diagnosis exists for, and burning
# 30 calls to explain one error helps nobody.
MAX_DIAGNOSED_FIELDS = 12


def is_incompatibility_error(message) -> bool:
    low = str(message).lower()
    return any(sig in low for sig in INCOMPATIBILITY_SIGNALS)


def diagnosable_field_names(spec):
    """(dimensions, metrics) reduced to plain API names, for compatibility checks.

    Metrics may be given as objects; a {"expression": ...} metric is computed
    rather than named, so there is nothing to look up and it is dropped. Dropping
    it only costs us a diagnosis, whereas passing it on would make the RPC fail
    and cost us the whole diagnosis.
    """
    def names(value):
        out = []
        for item in value if isinstance(value, (list, tuple)) else []:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict) and isinstance(item.get("name"), str):
                out.append(item["name"])
        return out

    return names(spec.get("dimensions")), names(spec.get("metrics"))


def find_incompatible_pairs(property_id, spec, client=None):
    """Names the conflicting (field, field) pairs behind an incompatibility error.

    Returns a sorted list of pairs, or [] when nothing could be pinned down —
    including when the diagnosis itself fails. This runs while we are already
    reporting an error, so it must never raise: a broken diagnosis would replace
    a bad error message with no error message at all.
    """
    from google.analytics.data_v1beta.types import (
        CheckCompatibilityRequest,
        Compatibility,
        Dimension,
        Metric,
    )

    dims, mets = diagnosable_field_names(spec)
    fields = [(d, True) for d in dims] + [(m, False) for m in mets]
    if not fields or len(fields) > MAX_DIAGNOSED_FIELDS:
        return []

    if client is None:
        from ga4_common import get_data_client
        client = get_data_client()

    requested = {name for name, _ in fields}
    pairs = set()
    for name, is_dimension in fields:
        try:
            resp = client.check_compatibility(CheckCompatibilityRequest(
                property=f"properties/{property_id}",
                dimensions=[Dimension(name=name)] if is_dimension else [],
                metrics=[] if is_dimension else [Metric(name=name)],
                compatibility_filter=Compatibility.INCOMPATIBLE,
            ))
        except Exception:  # noqa: BLE001 - see docstring: diagnosis must not raise
            continue
        blocked = (
            {x.dimension_metadata.api_name for x in resp.dimension_compatibilities}
            | {x.metric_metadata.api_name for x in resp.metric_compatibilities}
        )
        for other in requested & blocked:
            pairs.add(tuple(sorted((name, other))))
    return sorted(pairs)


def incompatibility_hint(pairs):
    """Turns conflicting pairs into an instruction, or None if there are none."""
    if not pairs:
        return None
    listed = "; ".join(f"{a} + {b}" for a, b in pairs)
    return (
        f"GA4 cannot combine these in one report: {listed}. "
        "Item-level fields (itemName/itemCategory/itemId, itemRevenue, "
        "grossItemRevenue) cannot share a report with order-level ones "
        "(totalRevenue, purchaseRevenue, averagePurchaseRevenue, transactions, "
        "ecommercePurchases, eventCount) — one order covers several items, so the "
        "two cannot be summed in one table. "
        "Session/user metrics (sessions, totalUsers, purchaserRate) and item "
        "*count* metrics (itemsPurchased, itemsViewed, itemsAddedToCart, "
        "cartToViewRate) are unaffected and can stay in either half. "
        "Re-run the conflicting half as a second query and report the numbers "
        "side by side; do not reconcile them into one row."
    )


# ---- zero rows behind a filter ----------------------------------------------
#
# A filtered query that matches nothing returns row_count 0 with headers present
# and no error — a confident, wrong-looking-like-right zero. Measured live: the
# same property answers 0 rows for itemCategory = "Kpop & Kdrama" and 1 row for
# "Kpop &amp; Kdrama", because GA4 stores whatever the site's ecommerce code
# sent, entities and all. Nothing in the response distinguishes "this category
# earned nothing" from "your filter never matched", so the marketer gets told
# revenue is zero for a category that in fact sells.
#
# The existing empty-response note cannot cover this: it only fires when headers
# AND rows are both empty, which is the no-dimension shape. Here the headers are
# present.
#
# Deliberately phrased as a possibility, never as a verdict. Zero really is zero
# often enough that asserting "your filter is wrong" would just be a new
# confident error pointing the other way.

FILTER_KEYS = ("dimension_filter", "metric_filter")

EMPTY_FILTER_NOTE = (
    "Zero rows, and a filter was applied — so this is either a genuine zero or a "
    "filter that never matched. Before reporting it as zero, re-run without the "
    "filter and compare the value exactly as GA4 returns it: stored values keep "
    "whatever the site sent, including HTML entities (\"Tours &amp; Tickets\" "
    "where a person would write \"Tours & Tickets\"), original casing, and stray "
    "whitespace."
)


def add_empty_filter_note(result, spec):
    """Adds a note when a filtered report came back with no rows.

    Returns a new dict; never mutates.

    This note goes FIRST when another note is already present. That was not the
    original design — the first version deferred to any existing note, reasoning
    that the others describe rows that exist and are therefore more specific.
    Measured against the live API, that reasoning was wrong in both directions.
    The non-additive note fires at zero rows too, where "don't sum these rows" is
    advice about rows that aren't there. And the empty-response note says the
    empty shape "usually means zero matching data rather than a broken request" —
    which, with a filter in play, actively reassures the reader in the wrong
    direction. Neither is worth suppressing the one message that is actionable
    here, so they are kept but demoted.
    """
    if not isinstance(result, dict):
        return result
    if result.get("row_count") != 0:
        return result
    if not isinstance(spec, dict) or not any(spec.get(k) for k in FILTER_KEYS):
        return result
    existing = result.get("note")
    return {**result, "note": (
        f"{EMPTY_FILTER_NOTE} Also: {existing}" if existing else EMPTY_FILTER_NOTE
    )}


# ---- zero because it was never instrumented ---------------------------------
#
# "How much did we refund?" answered with "0" is the worst kind of wrong answer
# this project produces, because it is not an error and not even an implausible
# number. GA4 only records a refund if the site sends a `refund` event, so a
# property that never implemented refund tracking reports refundAmount = 0
# forever — indistinguishable from a shop that genuinely refunded nothing. The
# marketer hears "no refunds" and stops asking.
#
# ga-taxonomy already writes .ga4/collected_events.json: every event name the
# property has actually recorded, over a stated lookback window. That answers
# the question directly — if `refund` has never been seen in 365 days, the zero
# is a tracking gap, not a business result.
#
# The mapping below was checked against a live property rather than assembled
# from the docs alone: for all 22 entries the prediction held exactly — every
# metric whose backing event was missing measured 0, and every metric whose
# event was present measured non-zero. That is the whole basis for stating the
# cause rather than hedging.
#
# Only event-backed metrics are listed. shippingAmount, taxAmount and
# itemDiscountAmount also read 0 on that property, but they depend on
# *parameters inside* the purchase event, which collected_events.json cannot
# see. Guessing at those would put a confident wrong cause on the screen, which
# is the failure this whole note exists to prevent.
EVENT_BACKED_METRICS = {
    "refundAmount": "refund",
    "itemRefundAmount": "refund",
    "promotionViews": "view_promotion",
    "itemsViewedInPromotion": "view_promotion",
    "promotionClicks": "select_promotion",
    "itemsClickedInPromotion": "select_promotion",
    "itemListViewEvents": "view_item_list",
    "itemsViewedInList": "view_item_list",
    "itemListClickEvents": "select_item",
    "itemsClickedInList": "select_item",
    "addToCarts": "add_to_cart",
    "itemsAddedToCart": "add_to_cart",
    "checkouts": "begin_checkout",
    "itemsCheckedOut": "begin_checkout",
    "itemViewEvents": "view_item",
    "itemsViewed": "view_item",
    "transactions": "purchase",
    "ecommercePurchases": "purchase",
    "purchaseRevenue": "purchase",
    "itemRevenue": "purchase",
    "itemsPurchased": "purchase",
    "totalPurchasers": "purchase",
}


def add_property_metadata(result, property_id):
    """Fills in currency/timezone from the saved property when the response omits them.

    Realtime responses carry no metadata block at all, so without this the
    currency is simply unknowable on that path — and an unlabelled revenue figure
    is the one thing this must never produce. ga-auth stores both at property
    selection (ga4_admin.py get-property), so the answer is already on disk.

    Only used when the saved config is for **this** property: run_cli accepts
    --property, so the config can easily describe a different one, and labelling
    a figure with another property's currency is worse than not labelling it.
    Values already present in the response win — those came from the report
    itself and are current, whereas the config is a snapshot from selection time.
    """
    from ga4_common import load_config

    if not isinstance(result, dict):
        return result
    cfg = load_config() or {}
    if str(cfg.get("property_id")) != str(property_id):
        return result
    known = {k: cfg[k] for k in ("currency_code", "time_zone")
             if cfg.get(k) and k not in result.get("metadata", {})}
    if not known:
        return result
    return {**result, "metadata": {**result.get("metadata", {}), **known}}


def read_collected_events(property_id):
    """(event names, lookback days) from ga-taxonomy's collected_events.json.

    Returns (None, None) whenever the answer would be a guess: no file, corrupt
    file, or a file describing a *different* property. The property check
    matters — .ga4 can be pointed elsewhere with GA4_DIR, and reporting "this
    event was never collected" from another property's inventory would be a
    confident lie.
    """
    import json
    from ga4_common import ga4_dir

    try:
        data = json.loads((ga4_dir() / "collected_events.json").read_text(encoding="utf-8"))
        if str(data.get("property_id")) != str(property_id):
            return None, None
        names = {e["name"] for e in data["events"] if isinstance(e, dict) and "name" in e}
    except (OSError, ValueError, KeyError, TypeError):
        return None, None
    return (names or None), data.get("days")


def _metric_names(spec):
    out = []
    for item in (spec.get("metrics") if isinstance(spec, dict) else None) or []:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and isinstance(item.get("name"), str):
            out.append(item["name"])
    return out


def _is_all_zero(result, metric):
    """True when the report carries no non-zero value for this metric."""
    rows = result.get("rows")
    if not isinstance(rows, list):
        return False
    for row in rows:
        if not isinstance(row, dict) or metric not in row:
            continue
        try:
            if float(row[metric]) != 0:
                return False
        except (TypeError, ValueError):
            return False        # unparseable: say nothing rather than guess
    return True


def add_uninstrumented_metric_note(result, spec, property_id):
    """Explains a zero that comes from missing tracking rather than no activity."""
    if not isinstance(result, dict) or not isinstance(spec, dict):
        return result
    wanted = {m: EVENT_BACKED_METRICS[m] for m in _metric_names(spec)
              if m in EVENT_BACKED_METRICS}
    if not wanted:
        return result
    collected, days = read_collected_events(property_id)
    if not collected:
        return result
    missing = {m: ev for m, ev in wanted.items()
               if ev not in collected and _is_all_zero(result, m)}
    if not missing:
        return result

    pairs = ", ".join(f"{m} (needs the {ev} event)" for m, ev in sorted(missing.items()))
    window = f"the last {days} days" if days else "the collected history"
    note = (
        f"Zero here means not tracked, not zero activity: {pairs}. "
        f"Those events have never been recorded on this property over {window}, "
        "so GA4 has nothing to report for these metrics and never will until the "
        "site starts sending them. Say this is a tracking gap — reporting it as a "
        "business result (\"no refunds\", \"no promotion views\") would be wrong."
    )
    existing = result.get("note")
    return {**result,
            "uninstrumented_metrics": dict(sorted(missing.items())),
            "note": f"{note} Also: {existing}" if existing else note}


# ---- dimensions GA4 never received a value for -------------------------------
#
# GA4 fills a dimension it got no value for with the literal string "(not set)"
# — a normal-looking row that sorts and ranks like any other. Measured on a live
# property: "top coupons by revenue" put `(not set)` first at 87% of all
# revenue, which simply means "no coupon", and `shippingTier` came back 100%
# unset across every purchase. Reporting either as a finding ("our best coupon
# is (not set)", "most orders use the (not set) shipping tier") is nonsense the
# marketer has no way to catch.
#
# A fully unset dimension is the parameter-level twin of an uninstrumented
# metric: the purchase event fires, but the site never attaches that parameter.
# collected_events.json cannot see inside events, which is why the metric-level
# check deliberately skips parameter-backed metrics — but the response itself
# gives it away when no row anywhere carries a value.
#
# Deliberately NOT computed: how large a share "(not set)" holds. Getting that
# means summing rows, which is exactly the mistake _add_non_additive_note exists
# to prevent — correct for revenue, wrong for sessions or users. Report presence
# and let the reader run a proper total if they need the split.
UNSET_DIMENSION_VALUES = frozenset({"(not set)", "(not provided)", ""})


def find_unset_dimensions(result):
    """(fully unset dimensions, partly unset dimensions, {dim: (unset, total)}).

    The row counts come along because "some rows are unset" spans two very
    different situations, both measured on the same property: orderCoupon had 2
    unset rows out of 53 and those two held most of the revenue, while
    pagePathPlusQueryString had a single unset row out of tens of thousands and was immaterial. Suppressing
    the second with a threshold would eventually suppress the first, since row
    share and value share are not the same thing — and computing value share
    here would mean summing rows, which is wrong for the non-additive metrics
    this module already warns about. So report the counts and let the reader
    decide whether to look.
    """
    headers = result.get("dimension_headers")
    rows = result.get("rows")
    if not isinstance(headers, list) or not isinstance(rows, list) or not rows:
        return [], [], {}
    full, partial, counts = [], [], {}
    for dim in headers:
        seen = [row.get(dim) for row in rows
                if isinstance(row, dict) and dim in row]
        if not seen:
            continue
        unset = [v for v in seen if v in UNSET_DIMENSION_VALUES]
        if not unset:
            continue
        counts[dim] = (len(unset), len(seen))
        (full if len(unset) == len(seen) else partial).append(dim)
    return full, partial, counts


def add_unset_dimension_note(result):
    """Flags "(not set)" rows so they are not read as a category."""
    if not isinstance(result, dict):
        return result
    full, partial, counts = find_unset_dimensions(result)
    if not full and not partial:
        return result
    parts = []
    if full:
        parts.append(
            f"No row has a value for {', '.join(full)} — GA4 received nothing for "
            "this on any of these rows, so the breakdown carries no information. "
            "The event is firing but the site is not attaching the parameter; "
            "report it as a tracking gap, not as a result."
        )
    if partial:
        listed = ", ".join(f"{dim} ({counts[dim][0]} of {counts[dim][1]} rows)"
                           for dim in partial)
        parts.append(
            f"\"(not set)\" appears in {listed}. It is not a category — it means "
            "GA4 got no value for those rows (for a coupon, \"no coupon was "
            "used\"). Never present it as the top item; exclude it or name it "
            "separately. Check the row counts before deciding it is negligible: "
            "a handful of unset rows can still hold most of the revenue."
        )
    note = " ".join(parts)
    return prepend_note(
        {**result, "unset_dimensions": {
            "fully_unset": full,
            "partly_unset": partial,
            "row_counts": {d: {"unset": u, "total": t} for d, (u, t) in counts.items()},
        }},
        note)


# ---- days GA4 dropped from a daily breakdown --------------------------------
#
# GA4 omits a row entirely when every requested metric is zero for it. In a
# daily revenue trend that means a day with no sales simply is not there.
# Measured on a live property: a 7-day purchaseRevenue-by-date query returned
# six rows, silently missing one — a day with over a thousand sessions and no orders.
#
# Nothing about the response looks wrong, and the damage is arithmetic: a daily
# average taken over the returned rows divides by 6 instead of 7 and comes out
# ~17% high. A trend line joins the days on either side and hides the zero.
#
# Gaps are found from the returned dates themselves rather than by resolving the
# requested range. The spec's dates are usually relative ("6daysAgo", "today")
# and resolve in the *property's* timezone, which this process does not know —
# working them out here would trade a real detection for an off-by-one-day claim
# near midnight. The tradeoff is that a missing day at either end of the range is
# invisible; that limitation is documented rather than papered over.
_YYYYMMDD = _re.compile(r"^\d{8}$")


def find_missing_dates(result):
    """Dates absent between the first and last date present, as YYYYMMDD."""
    from datetime import date, timedelta

    headers = result.get("dimension_headers")
    rows = result.get("rows")
    if not isinstance(headers, list) or "date" not in headers:
        return []
    if not isinstance(rows, list) or len(rows) < 2:
        return []
    seen = set()
    for row in rows:
        value = row.get("date") if isinstance(row, dict) else None
        if isinstance(value, str) and _YYYYMMDD.match(value):
            try:
                seen.add(date(int(value[:4]), int(value[4:6]), int(value[6:])))
            except ValueError:
                return []          # unparseable: say nothing rather than guess
    if len(seen) < 2:
        return []
    day, last, missing = min(seen), max(seen), []
    while day < last:
        day += timedelta(days=1)
        if day not in seen and day != last:
            missing.append(day.strftime("%Y%m%d"))
    return missing


def add_missing_date_note(result):
    """Names the days GA4 dropped, so an average is not taken over the gaps."""
    if not isinstance(result, dict):
        return result
    missing = find_missing_dates(result)
    if not missing:
        return result
    shown = ", ".join(missing[:5]) + (f" and {len(missing) - 5} more" if len(missing) > 5 else "")
    note = (
        f"{len(missing)} day(s) inside this range have no row at all: {shown}. "
        "GA4 drops a row when every requested metric is zero for it, so these are "
        "days with a real zero, not missing data. Count them in: an average over "
        "the returned rows alone divides by too few days and comes out high, and "
        "a trend that joins the surrounding days hides the zero entirely."
    )
    existing = result.get("note")
    return {**result,
            "missing_dates": missing,
            "note": f"{note} Also: {existing}" if existing else note}


# ---- shared CLI helper -------------------------------------------------------

def run_cli(runner, description, argv=None, diagnose_compatibility=False):
    """Read stdin/--input JSON, run runner(property_id, spec), and print friendly JSON.

    Shared by the query, realtime, and pivot CLIs. On success it prints the
    result dict with indent=2; JSON parse failures, a missing property, and
    runner exceptions are all converted into a friendly JSON error plus
    sys.exit(1). (Since the audience is non-technical marketers, a raw
    traceback must never be shown.)

    diagnose_compatibility: on an "incompatible dimensions & metrics" error, ask
    the v1beta checkCompatibility RPC which fields actually conflict and say so.
    Off by default because it is only correct for the standard Data API report:
    realtime and funnel (v1alpha) have their own field schemas, so naming a
    v1beta conflict for one of those would be a confident wrong answer — the
    exact failure this diagnosis exists to prevent. The three v1beta report
    scripts (query, pivot, cohort) opt in.
    """
    import argparse
    import json
    import sys
    from pathlib import Path

    from ga4_common import format_api_error, ga4_dir, load_config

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
            # Say which folder was searched. .ga4 is resolved against the current
            # working directory, so an already-connected user who runs this from
            # a subdirectory lands here — and "connect a property first" would
            # send them to redo a setup that is already done.
            "hint": (
                f"Looked in {ga4_dir()}. If you have not connected yet, do that "
                "with the ga-auth skill. If you already have, you are running "
                "from the wrong folder: change to the project directory, or set "
                "GA4_DIR to point at the existing .ga4."
            ),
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
            result = add_empty_filter_note(result, spec)
            # Applied last so it leads the note: "this metric is not tracked at
            # all" changes what the number means, which outranks advice about
            # how to read a number that is real.
            result = add_property_metadata(result, pid)
            result = add_unset_dimension_note(result)
            result = add_missing_date_note(result)
            # Applied last so it leads the note: "this metric is not tracked at
            # all" changes what the number means, which outranks advice about
            # how to read a number that is real.
            result = add_uninstrumented_metric_note(result, spec, pid)
            result = {**result, "request": {"property_id": pid, "spec": spec}}
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except Exception as e:  # noqa: BLE001 - CLI converts this into a friendly JSON error
        # What was attempted matters even more on failure (same provenance as
        # the success path). format_api_error is a shared function duplicated
        # per skill, so it's appended here without touching its contract.
        # Mind the spread order: ok/error/hint must come first so a larger spec
        # doesn't push hint further down. Flipping it to
        # {"request": ..., **format_api_error(e)} would silently break readability.
        err = format_api_error(e)
        # GA4's own incompatibility message frequently names no field at all
        # (see the diagnosis block above), so replace the hint only when we can
        # actually name the conflict. If we can't, format_api_error's hint is
        # still the better of the two — never trade a real hint for a vague one.
        if diagnose_compatibility and is_incompatibility_error(e):
            hint = incompatibility_hint(find_incompatible_pairs(pid, spec))
            if hint:
                err["hint"] = hint
        err = {**err, "request": {"property_id": pid, "spec": spec}}
        print(json.dumps(err, ensure_ascii=False, indent=2))
        sys.exit(1)
