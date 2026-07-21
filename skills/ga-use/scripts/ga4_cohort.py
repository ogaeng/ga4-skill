"""Run the GA4 Data API runReport (cohort). (requires venv)

Cohort (retention) report. Extended JSON spec (stdin or --input) — two input paths:

Shorthand form (single cohort):
{
  "granularity": "WEEKLY",              // DAILY|WEEKLY|MONTHLY
  "date_range": {"start_date": "2026-06-01", "end_date": "2026-06-28"},
  "offsets": {"start": 0, "end": 4},
  "dimension": "firstSessionDate",       // cohort-defining dimension (default firstSessionDate)
  "accumulate": false,
  "metrics": ["cohortActiveUsers"],      // auto-filled if omitted
  "dimensions": [], ...
}

Full-control form (multiple cohorts):
{
  "cohort_spec": {"cohorts": [...], "cohorts_range": {...}, "cohort_report_settings": {...}},
  "metrics": [...], "dimensions": [], ...
}

The cohort/cohortNthX dimensions and default metric are auto-injected.
Top-level date_ranges is not allowed (cohorts use their own date_range).
Filtering, ordering, response shaping, and CLI live in the shared ga4_reporting module.
"""
import re

from ga4_common import get_data_client
from ga4_reporting import (
    build_filter_expression,
    build_order_bys,
    check_spec_keys,
    run_cli,
    shape_report_response,
)

ABSOLUTE_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

GRANULARITY_NTH = {
    "DAILY": "cohortNthDay",
    "WEEKLY": "cohortNthWeek",
    "MONTHLY": "cohortNthMonth",
}
ALL_NTH = set(GRANULARITY_NTH.values())
DEFAULT_DIMENSION = "firstSessionDate"
DEFAULT_METRIC = "cohortActiveUsers"

# GA4 rejects cohort names starting with "cohort_" ("Names cannot begin with
# cohort_"). The name shows up as-is in the response's cohort column, so keep
# the default human-readable too.
FORBIDDEN_NAME_PREFIX = "cohort_"
DEFAULT_COHORT_NAME = "Cohort"


def _check_cohort_name(name):
    """Catch a name GA4 would reject locally instead of via an API 400."""
    if str(name).startswith(FORBIDDEN_NAME_PREFIX):
        raise ValueError(
            f"Cohort name cannot start with {FORBIDDEN_NAME_PREFIX!r} (GA4 constraint): {name!r}. "
            "Use a recognizable name instead, e.g. 'June signups'."
        )
    return name


# ---- assembly helpers -------------------------------------------------------

def _granularity_enum(name):
    from google.analytics.data_v1beta.types import CohortsRange

    if name not in GRANULARITY_NTH:
        raise ValueError(
            f"Unknown granularity: {name!r}. Must be one of DAILY, WEEKLY, MONTHLY."
        )
    return CohortsRange.Granularity[name]


def _date_range(dr, where):
    from google.analytics.data_v1beta.types import DateRange

    if not isinstance(dr, dict):
        raise ValueError(f"{where} must be an object: {dr!r}")
    if "start_date" not in dr or "end_date" not in dr:
        raise ValueError(f"{where} requires start_date and end_date: {dr!r}")
    # Other reports accept relative dates like "28daysAgo"/"today", but cohort
    # does not. GA4's own error ("the cohort start date format is not
    # correct!") doesn't say what's wrong, so we explain the reason and the
    # fix before the call.
    for key in ("start_date", "end_date"):
        value = str(dr[key])
        if not ABSOLUTE_DATE.fullmatch(value):
            raise ValueError(
                f"Cohort's {where}.{key} must be in YYYY-MM-DD format (GA4 constraint): {value!r}. "
                "Relative dates like '28daysAgo'/'today' cannot be used for cohorts — "
                "use an actual date instead (e.g. 2026-06-01)."
            )
    return DateRange(start_date=dr["start_date"], end_date=dr["end_date"])


def _cohort_spec_from_shorthand(spec):
    from google.analytics.data_v1beta.types import (
        Cohort,
        CohortReportSettings,
        CohortsRange,
        CohortSpec,
    )

    granularity = spec.get("granularity")
    if not granularity:
        raise ValueError("granularity is required: one of DAILY, WEEKLY, MONTHLY.")
    gran_enum = _granularity_enum(granularity)
    if "date_range" not in spec:
        raise ValueError("The shorthand form requires date_range (the cohort acquisition period).")
    offsets = spec.get("offsets")
    if not isinstance(offsets, dict) or "start" not in offsets or "end" not in offsets:
        raise ValueError('offsets requires start and end: e.g. {"start":0,"end":4}.')
    cohort = Cohort(
        name=_check_cohort_name(spec.get("name") or DEFAULT_COHORT_NAME),
        dimension=spec.get("dimension", DEFAULT_DIMENSION),
        date_range=_date_range(spec["date_range"], "date_range"),
    )
    cohorts_range = CohortsRange(
        granularity=gran_enum,
        start_offset=offsets["start"],
        end_offset=offsets["end"],
    )
    settings = CohortReportSettings(accumulate=bool(spec.get("accumulate", False)))
    cohort_spec = CohortSpec(
        cohorts=[cohort],
        cohorts_range=cohorts_range,
        cohort_report_settings=settings,
    )
    return cohort_spec, granularity


def _cohort_spec_from_full(cs):
    from google.analytics.data_v1beta.types import (
        Cohort,
        CohortReportSettings,
        CohortsRange,
        CohortSpec,
    )

    if not isinstance(cs, dict):
        raise ValueError(f"cohort_spec must be an object: {cs!r}")
    cohorts = cs.get("cohorts")
    # Check the list type first: a non-list value like a dict gets an accurate
    # message (distinct from an empty list).
    if cohorts is not None and not isinstance(cohorts, list):
        raise ValueError(f"cohort_spec.cohorts must be a list: {cohorts!r}")
    if not cohorts:
        raise ValueError("cohort_spec.cohorts is required: at least one cohort.")
    cr = cs.get("cohorts_range")
    if cr is None:
        raise ValueError("cohort_spec.cohorts_range is required.")
    if not isinstance(cr, dict):
        raise ValueError(f"cohort_spec.cohorts_range must be an object: {cr!r}")
    granularity = cr.get("granularity")
    if not granularity:
        raise ValueError(
            "cohort_spec.cohorts_range.granularity is required: one of DAILY, WEEKLY, MONTHLY."
        )
    gran_enum = _granularity_enum(granularity)
    if "start_offset" not in cr or "end_offset" not in cr:
        raise ValueError("cohort_spec.cohorts_range requires start_offset and end_offset.")

    built = []
    for c in cohorts:
        if not isinstance(c, dict):
            raise ValueError(f"cohort item must be an object: {c!r}")
        if "date_range" not in c:
            raise ValueError(f"cohort requires date_range: {c!r}")
        built.append(Cohort(
            name=_check_cohort_name(c.get("name", "")),
            dimension=c.get("dimension", DEFAULT_DIMENSION),
            date_range=_date_range(c["date_range"], "cohort.date_range"),
        ))
    cohorts_range = CohortsRange(
        granularity=gran_enum,
        start_offset=cr["start_offset"],
        end_offset=cr["end_offset"],
    )
    kwargs = {"cohorts": built, "cohorts_range": cohorts_range}
    settings = cs.get("cohort_report_settings")
    if settings is not None:
        if not isinstance(settings, dict):
            raise ValueError(f"cohort_report_settings must be an object: {settings!r}")
        kwargs["cohort_report_settings"] = CohortReportSettings(
            accumulate=bool(settings.get("accumulate", False))
        )
    return CohortSpec(**kwargs), granularity


# ---- request assembly ------------------------------------------------------

# Shorthand-only keys (meaningless when cohort_spec is used).
SHORTHAND_KEYS = {"granularity", "offsets", "date_range", "name", "dimension", "accumulate"}
KNOWN_SPEC_KEYS = SHORTHAND_KEYS | {
    "cohort_spec", "metrics", "dimensions", "dimension_filter", "metric_filter",
    "order_bys", "limit", "offset",
}
UNSUPPORTED_KEY_REASONS = {
    "date_ranges": "Cohort does not use date_ranges — use date_range for the shorthand form, "
                   "or each cohort.date_range under cohort_spec for the full-control form.",
    "cohort_report_settings": "Put accumulate directly in the shorthand form, "
                              "or under cohort_spec.cohort_report_settings for the full-control form.",
}


def build_cohort_request(property_id, spec):
    from google.analytics.data_v1beta.types import (
        Dimension,
        Metric,
        RunReportRequest,
    )

    check_spec_keys(spec, KNOWN_SPEC_KEYS, UNSUPPORTED_KEY_REASONS, "ga4_cohort.py")
    # Combining cohort_spec (full-control) with shorthand keys silently ignores
    # the shorthand keys.
    if "cohort_spec" in spec:
        conflicting = sorted(SHORTHAND_KEYS & set(spec))
        if conflicting:
            raise ValueError(
                f"cohort_spec (full-control) and shorthand keys cannot be combined. "
                f"When cohort_spec is given, shorthand keys are ignored. Conflicting keys: {conflicting}. "
                "Keep only one of the two."
            )

    if "cohort_spec" in spec:
        cohort_spec, granularity = _cohort_spec_from_full(spec["cohort_spec"])
    else:
        cohort_spec, granularity = _cohort_spec_from_shorthand(spec)
    nth = GRANULARITY_NTH[granularity]

    # Default metric + cohort-prefix validation
    metrics = list(spec.get("metrics") or [DEFAULT_METRIC])
    bad = [m for m in metrics if not m.startswith("cohort")]
    if bad:
        raise ValueError(
            f"Cohort reports only accept cohort metrics. Invalid metrics: {bad}. "
            "Example: cohortActiveUsers, cohortTotalUsers."
        )

    # Auto-inject dimension + validate a mismatched Nth
    dimensions = list(spec.get("dimensions", []))
    wrong_nth = [d for d in dimensions if d in ALL_NTH and d != nth]
    if wrong_nth:
        raise ValueError(
            f"granularity={granularity} requires the {nth} dimension. Mismatched dimensions: {wrong_nth}."
        )
    if nth not in dimensions:
        dimensions.insert(0, nth)
    if "cohort" not in dimensions:
        dimensions.insert(0, "cohort")

    kwargs = {
        "property": f"properties/{property_id}",
        "dimensions": [Dimension(name=d) for d in dimensions],
        "metrics": [Metric(name=m) for m in metrics],
        "cohort_spec": cohort_spec,
        "limit": spec.get("limit", 250),
        "offset": spec.get("offset", 0),
    }
    if spec.get("dimension_filter"):
        kwargs["dimension_filter"] = build_filter_expression(spec["dimension_filter"], "dimension")
    if spec.get("metric_filter"):
        kwargs["metric_filter"] = build_filter_expression(spec["metric_filter"], "metric")
    order_bys = build_order_bys(spec.get("order_bys"))
    if order_bys:
        kwargs["order_bys"] = order_bys
    return RunReportRequest(**kwargs)


# ---- execution --------------------------------------------------------------

def run_cohort_report(property_id, spec, client=None):
    if client is None:
        client = get_data_client()
    resp = client.run_report(build_cohort_request(property_id, spec))
    return shape_report_response(resp)


# ---- CLI ----------------------------------------------------------------

def main(argv=None):
    run_cli(run_cohort_report, "GA4 Data API runReport(cohort)", argv)


if __name__ == "__main__":
    main()
