# Analysis Guide (Data API runReport)

`{SKILLS_DIR}` = the directory these ga skills are installed in (the parent of this skill's
directory; `.claude/skills` in a Claude Code project). Substitute the actual path.

## Request spec format
`ga4_query.py` takes the following JSON via stdin or a `--input` file. All fields are optional; omitted ones use their default behavior.

```json
{
  "dimensions": ["eventName", "date"],
  "metrics": ["eventCount", "totalUsers"],
  "date_ranges": [{"start_date": "7daysAgo", "end_date": "today"}],
  "dimension_filter": { },
  "metric_filter": { },
  "order_bys": [ ],
  "limit": 100,
  "offset": 0
}
```
If `date_ranges` is omitted, the last 7 days are used. **With 2 or more entries, GA4 automatically attaches a `dateRange` dimension to the response** (`date_range_0`, `date_range_1`), comparing results row-by-row per range. Warning: **never put `dateRange` in `dimensions` yourself** — it's only ever attached automatically, and adding it explicitly causes GA4 to return a 400 ("does not need to be listed in the Dimensions"). If you do, this is caught and explained locally before the API call.

## Top-level keys per script (important)

The filter/order **syntax** is the same across all five scripts, but **which keys can go at the top level differs.**
A key not in the table below is caught as an error before the API call, with guidance on where it belongs
(previously it was silently ignored, so plausible-looking numbers came back with the requested period or filter quietly missing).

| Key | query | realtime | pivot | cohort | funnel |
|---|:---:|:---:|:---:|:---:|:---:|
| `dimensions` / `metrics` | Yes | Yes | Yes | Yes | No |
| `date_ranges` | Yes | No — no configurable period | Yes | No — uses `date_range` | Yes |
| `dimension_filter` / `metric_filter` | Yes | Yes | Yes | Yes | No — per-step only |
| `order_bys` | Yes | Yes | No — `pivots[].order_bys` | Yes | No |
| `limit` | Yes | Yes | No — `pivots[].limit` | Yes | Yes |
| `offset` | Yes | No | No — `pivots[].offset` | Yes | No |
| Dedicated key | — | `minute_ranges` | `pivots` | `cohort_spec` or shorthand | `steps`, etc. |

**Warning: only snake_case is read.** The official GA4 REST docs use camelCase (`dateRanges`,
`dimensionFilter`, `orderBys`), but these scripts only recognize snake_case. Using camelCase is
caught as an error with the correct name to use instead — fix it per the guidance and retry.

This applies **inside nested objects too**, not just at the top level: `order_bys[]` entries,
filter conditions, `date_ranges[]`, `pivots[]`, `steps[]`, `funnel_breakdown`, `minute_ranges[]`,
the `metrics[]` object form, the leaves inside a funnel step's `filter_expression`, and every
cohort sub-object (`cohorts[]`, `cohorts_range`, `offsets`, `date_range`, `cohort_report_settings`)
all reject unknown/camelCase keys the same way. That matters because a silently
ignored nested key doesn't merely drop a detail — it can invert the answer. `{"metric": "...",
"descending": true}` in `order_bys` used to sort **ascending** (since `desc` defaults to false),
so a "top 3 by revenue" query returned the three *worst* performers and looked completely normal.

**Cohort dates must be absolute only.** Unlike other reports, which accept relative dates like
`28daysAgo`/`today`, cohort's `date_range` cannot (GA4 constraint). Use `2026-06-01`-style dates.

## Metrics you must not sum across rows (important)

**User and session counts are deduplicated values, so summing rows split by dimension inflates
them beyond the true total.** A user spanning multiple days/countries is counted once per row.
Observed (production property, 2026-06):

| Metric | Summed across daily rows | True monthly total | Error |
|---|---:|---:|---|
| `activeUsers` | 1,000 | 900 | **+13%** |
| `sessions` | 1,100 | 1,100 | +0.7% |
| `eventCount` | 10,000 | 10,000 | None |

Metrics that count events, like `eventCount`, are safe to sum, but **metrics ending in `~Users`,
session counts, rates, and averages must not be.** "How many users this month?" is the most
common question asked, so this mistake fails silently with a plausible-looking number.

If the response carries `non_additive_metrics` and `note`, those metrics fall into this category.
**If you need a true total, don't sum rows — query again for the same period with no `dimensions`.**
(For pivot, `metric_aggregations: ["TOTAL"]` is another way to get an `aggregates` row —
but only with 2 or more `pivots` entries; see the note under "Pivot" below.)

## Commonly used dimensions/metrics
- Dimensions: `date`, `eventName`, `pagePath`, `deviceCategory`, `sessionSource`, `country`
- `dateRange` is a special dimension that only appears in responses. It cannot be put in request `dimensions` (see above).
- Metrics: `eventCount`, `totalUsers`, `activeUsers`, `screenPageViews`, `sessions`, `keyEvents`
- If unsure, look it up with `ga4_metadata.py get-metadata`.

## Custom definitions (custom dimensions and metrics)

Event parameters and user properties from the taxonomy can only be queried **once registered** in GA4.
Registration status is in `.ga4/custom_definitions.json` (generated by ga-taxonomy), under `by_parameter`.

| Scope | Prefix | Example |
|---|---|---|
| Event parameter | `customEvent:` | `customEvent:search_term` |
| User property | `customUser:` | `customUser:newsletter` |
| Item (ecommerce) | `customItem:` | `customItem:size` |

### Always confirm whether it's a dimension or a metric
A parameter can be registered as **either a dimension or a metric**, and the prefix `customEvent:`
is the same either way. Putting a `kind` of `metric` into `dimensions` makes the query fail.
Check the registry's `kind` and put it under the matching `dimensions`/`metrics`.

### Metrics are exposed as 3 aggregation variants

| aggregation | api_name | meaning |
|---|---|---|
| `default` | `customEvent:stay_time` | sum |
| `average` | `averageCustomEvent:stay_time` | average |
| `count` | `countCustomEvent:stay_time` | count |

### Check the unit and convert before describing the result
The registry's `type` is the unit. **If it's `TYPE_MILLISECONDS`, divide by 1000 to convert to
seconds** before describing it. If `stay_time`'s sum comes back as 11,222,333,444, reporting that
number as-is is unreadable to a marketer. Read `type` from the `default` variant — the `count`
variant is always `TYPE_INTEGER`, which loses the unit information.

### Don't assume an empty result means "no data"
An empty result for a custom definition query has three possible causes:
1. It was **never registered** (if it's not in the registry, this is it).
2. **Only data from after the registration date exists** — custom dimensions are not applied
   retroactively, so past periods are empty.
3. The value genuinely doesn't exist.

If it's in the registry but empty, suspect cause 2 first and re-query with a narrower period to confirm.

### Prefer a standard dimension when one exists
`page_location`, `search_term`, `percent_scrolled`, etc. are also queryable as standard dimensions
(`pageLocation`, `searchTerm`, `percentScrolled`). Standard dimensions are safer than custom
dimensions because they **cover the full period**. When both exist, use the standard one; if there's
a reason to use the custom one instead, disclose the period limitation alongside it.

### Other custom definitions
`custom_definitions.json`'s `other` holds custom channel groups (`customChannelGroup:`, etc.) and
calculated metrics (`calcMetric:`). These are unrelated to the taxonomy but can be queried as-is.

## Metric expressions (derived metrics)

A `metrics` entry can be an object instead of a string. Giving `expression` lets the API compute
a derived metric like a ratio directly (more accurate than computing it by hand):

```json
{"metrics": ["sessions", "keyEvents", {"name": "keyEventsPerSession", "expression": "keyEvents/sessions"}]}
```

- `name` (required): the name of this column in the response. `name` must not collide with an
  existing GA4 metric name (causes a 400). `expression` (optional): the metric arithmetic expression.
- Supported only by `ga4_query.py` (runReport). Realtime, pivot, cohort, and funnel only accept string metrics.
- To match the UI's "session conversion rate", it's better to use the built-in metric
  `sessionKeyEventRate` directly.

## dimension_filter (string dimension)
Leaf:
```json
{"field": "eventName", "value": "purchase"}
{"field": "pagePath", "match_type": "CONTAINS", "value": "/blog"}
{"field": "deviceCategory", "in_list": ["mobile", "tablet"]}
```
`match_type`: EXACT (default), CONTAINS, BEGINS_WITH, ENDS_WITH, FULL_REGEXP, PARTIAL_REGEXP. `case_sensitive` (default false). `in_list` must be an array of values (a single string is not allowed).

Compound (recursive combination):
```json
{"and": [ {"field": "eventName", "value": "purchase"}, {"field": "deviceCategory", "in_list": ["mobile"]} ]}
{"or":  [ {"field": "country", "value": "Korea"}, {"field": "country", "value": "Japan"} ]}
{"not": {"field": "eventName", "value": "spam"}}
```

## metric_filter (numeric metric)
```json
{"metric": "eventCount", "op": ">=", "value": 10}
{"metric": "totalUsers", "op": "between", "from": 100, "to": 1000}
```
`op`: `>` `>=` `<` `<=` `=` `!=` `between` (from/to). Can be combined with and/or/not (same as dimension_filter).

## order_bys (sorting / Top-N)
```json
[{"metric": "eventCount", "desc": true}]
[{"dimension": "date", "desc": false}]
```
Ascending order if `desc` is omitted. Top-N = `order_bys` (desc) combined with `limit`.

## Example runs
```bash
# Top 10 events by count
echo '{"dimensions":["eventName"],"metrics":["eventCount"],"order_bys":[{"metric":"eventCount","desc":true}],"limit":10}' \
  | .ga4/venv/bin/python {SKILLS_DIR}/ga-use/scripts/ga4_query.py

# Last 7 days vs previous 7 days event count comparison
echo '{"metrics":["eventCount"],"date_ranges":[{"start_date":"7daysAgo","end_date":"today"},{"start_date":"14daysAgo","end_date":"8daysAgo"}]}' \
  | .ga4/venv/bin/python {SKILLS_DIR}/ga-use/scripts/ga4_query.py
```

## Principles
- Map the natural-language request to events/parameters in `.ga4/taxonomy.md`, then choose dimensions/metrics.
- On an empty result, retry with a relaxed period or filter.

## Realtime report (runRealtimeReport)
`ga4_realtime.py` queries activity from the last 30 minutes. Request spec:
```json
{
  "dimensions": ["country", "eventName"],
  "metrics": ["activeUsers", "eventCount"],
  "minute_ranges": [{"start_minutes_ago": 29, "end_minutes_ago": 0, "name": "last30"}],
  "dimension_filter": { },
  "metric_filter": { },
  "order_bys": [ ],
  "limit": 100
}
```
- `date_ranges`/`offset` don't exist for realtime. Instead, `minute_ranges` (optional, defaults to the last 30 minutes). Each entry has `start_minutes_ago`/`end_minutes_ago` (0-29 for standard properties, 0-59 for GA360) and an optional `name`.
- Filter/order syntax is the same as runReport above.

### Valid realtime dimensions/metrics
- Dimensions: `appVersion`, `audienceId`, `audienceName`, `city`, `cityId`, `country`, `countryId`, `deviceCategory`, `eventName`, `minutesAgo`, `platform`, `streamId`, `streamName`, `unifiedScreenName`
- Metrics: `activeUsers`, `eventCount`, `keyEvents`, `screenPageViews`
- Event-scoped custom metrics are unsupported in realtime.

### Example run
```bash
# Active users by country in the last 30 minutes
echo '{"dimensions":["country"],"metrics":["activeUsers"],"order_bys":[{"metric":"activeUsers","desc":true}]}' \
  | .ga4/venv/bin/python {SKILLS_DIR}/ga-use/scripts/ga4_realtime.py
```

## Pivot (cross-tab) report (runPivotReport)
`ga4_pivot.py` builds a cross-tab aggregation across two or more axes.

> Warning: **filter targets must also be in the requested list.** Unlike runReport, pivot
> rejects a `dimension_filter` dimension not present in `dimensions`, or a `metric_filter`
> metric not present in `metrics`. For example, to filter on `eventName`, also include
> `eventName` in `dimensions`. A mismatch is caught before the API call, explaining which
> field to add and where.

Request spec:
```json
{
  "dimensions": ["country", "deviceCategory"],
  "metrics": ["eventCount", "activeUsers"],
  "date_ranges": [{"start_date": "7daysAgo", "end_date": "today"}],
  "pivots": [
    {"field_names": ["country"], "limit": 10,
     "order_bys": [{"metric": "eventCount", "desc": true}],
     "metric_aggregations": ["TOTAL"]},
    {"field_names": ["deviceCategory"], "limit": 5}
  ],
  "dimension_filter": { },
  "metric_filter": { }
}
```
- Each entry in `pivots` is one axis. The dimension(s) in `field_names` (required) must also be present in top-level `dimensions`.
- Per-pivot optional fields: `limit` (defaults to the API default of 10), `offset`, `order_bys` (same syntax as runReport), `metric_aggregations`.
- `metric_aggregations`: `TOTAL`, `MINIMUM`, `MAXIMUM`, `COUNT`. When requested, an `aggregates` row is added to the response (the axis dimension value there is a special value like `RESERVED_TOTAL`).
  **Confirmed in practice: this requires 2 or more entries in `pivots[]`.** With a single pivot, GA4 silently
  returns zero `aggregates` rows — no error, the `aggregates` key just doesn't appear in the response, which
  reads the same as "nothing requested." Use the 2-pivot shape shown in the example below (a second pivot
  over any dimension, even one you don't otherwise care about, is enough to unlock the total row).
- Filter/order syntax is the same as runReport. The response's `rows` is the cross-tab flattened out over every cell.
- **Period comparison**: give 2 or more `date_ranges` and add `{"field_names": ["dateRange"]}` as the **last** entry in `pivots[]` (GA4 constraint: the date_range axis must be last). Warning: `dateRange` still must never go in top-level `dimensions` here either — that causes a 400. An out-of-order entry, or putting it in dimensions, is caught and explained locally before the API call.

### Example run
```bash
# Country x device cross-tab, top 10 countries by count + country subtotal
echo '{"dimensions":["country","deviceCategory"],"metrics":["eventCount"],"pivots":[{"field_names":["country"],"limit":10,"order_bys":[{"metric":"eventCount","desc":true}],"metric_aggregations":["TOTAL"]},{"field_names":["deviceCategory"],"limit":5}]}' \
  | .ga4/venv/bin/python {SKILLS_DIR}/ga-use/scripts/ga4_pivot.py

# Compare the last two periods per event (dateRange goes only in the last pivot axis, not in dimensions)
echo '{"dimensions":["eventName"],"metrics":["eventCount"],"date_ranges":[{"start_date":"14daysAgo","end_date":"8daysAgo"},{"start_date":"7daysAgo","end_date":"today"}],"pivots":[{"field_names":["eventName"],"limit":10,"order_bys":[{"metric":"eventCount","desc":true}]},{"field_names":["dateRange"],"limit":2}]}' \
  | .ga4/venv/bin/python {SKILLS_DIR}/ga-use/scripts/ga4_pivot.py
```

## Cohort (retention) report (runReport + cohort_spec)
`ga4_cohort.py` tables how a group of users acquired at a given point (a cohort) keeps returning
over the following periods. Each row is a combination of "acquisition group x elapsed offset (Nth)".
For example, a WEEKLY cohort answers "of users who signed up in week 1 of June, how many were
active 0, 1, 2... weeks after signup".

Request spec (shorthand form, single cohort):
```json
{
  "granularity": "WEEKLY",
  "date_range": {"start_date": "2026-06-01", "end_date": "2026-06-28"},
  "offsets": {"start": 0, "end": 4},
  "dimension": "firstSessionDate",
  "accumulate": false,
  "metrics": ["cohortActiveUsers"],
  "dimensions": [],
  "dimension_filter": { },
  "metric_filter": { },
  "order_bys": [ ],
  "limit": 250,
  "offset": 0
}
```
- `granularity` (required): `DAILY`, `WEEKLY`, or `MONTHLY`.
- `date_range` (required): the acquisition period that defines the cohort (e.g. to group everyone who signed up across weeks 1-4 of June, specify the whole month of June).
- `offsets` (required): the elapsed offsets to observe, e.g. `{"start": 0, "end": 4}` (0 = the point of acquisition).
- `dimension` (optional, default `firstSessionDate`): the dimension defining the cohort.
- `accumulate` (optional, default false): see below.
- `metrics` (optional, default `["cohortActiveUsers"]`): only `cohort`-prefixed metrics are allowed.

To compare multiple cohorts side by side (e.g. comparing retention of week-1-of-June vs. week-2-of-June
signups), pass `cohort_spec` directly using the full-control form:
```json
{
  "cohort_spec": {
    "cohorts": [
      {"name": "week1", "dimension": "firstSessionDate", "date_range": {"start_date": "2026-06-01", "end_date": "2026-06-07"}},
      {"name": "week2", "dimension": "firstSessionDate", "date_range": {"start_date": "2026-06-08", "end_date": "2026-06-14"}}
    ],
    "cohorts_range": {"granularity": "WEEKLY", "start_offset": 0, "end_offset": 4},
    "cohort_report_settings": {"accumulate": false}
  },
  "metrics": ["cohortActiveUsers"]
}
```

### granularity <-> elapsed (Nth) dimension mapping
| granularity | Nth dimension | meaning |
|---|---|---|
| `DAILY` | `cohortNthDay` | days since acquisition |
| `WEEKLY` | `cohortNthWeek` | weeks since acquisition |
| `MONTHLY` | `cohortNthMonth` | months since acquisition |

`cohort`, the matching Nth dimension, and the default metric are **auto-injected**, so you don't need to add them yourself. Adding a different (mismatched) Nth dimension in `dimensions` is rejected.

### Metrics
Only `cohort`-prefixed metrics are allowed (a general metric like `eventCount` is rejected). Notably:
- `cohortActiveUsers`: the number of users active during that elapsed offset.
- `cohortTotalUsers`: the total number of users in the cohort (regardless of offset, useful as a denominator).

### accumulate
Must stay `false` (the default). In GA4 the field means "return a **cumulative** value from 0 through
that Nth offset", but **`true` only works via `runPivotReport`, and this script always calls
`runReport`** — so it can never succeed here. Confirmed live: GA4 rejects it 100% of the time with
`400 Accumulate is not supported in report request; use pivot report request.` This is now caught
locally before the API call (both in the shorthand form and in
`cohort_spec.cohort_report_settings`). If you need a cumulative total, request the offsets you care
about and add up `cohortActiveUsers` across them yourself.

### Interpreting the response
`rows` contains `cohort` (the shorthand default is `Cohort`; with `name` given it's that value; with multiple cohorts, each `name`), the Nth dimension (e.g. `cohortNthWeek`), and the metric. Nth=0 is the acquisition point itself (the day/week/month of signup), and Nth=1 is the value for users who returned in the following offset. To get a retention rate, compute `cohortActiveUsers / cohortTotalUsers` (at Nth=0) yourself.

### Common errors
- A cohort `name` cannot start with `cohort_` (GA4 constraint). A violation is caught and explained locally before the API call.
- Passing top-level `date_ranges` is rejected — cohort specifies the acquisition period via `date_range` (shorthand) or `cohort_spec.cohorts[].date_range` (full control).
- A non-`cohort`-prefixed metric like `eventCount` is rejected — only cohort-specific metrics like `cohortActiveUsers`/`cohortTotalUsers` are allowed.
- `accumulate: true` is rejected (see "accumulate" above) — it requires `runPivotReport`, which this script never uses, so it always failed at the API. Sum the offsets yourself instead.

### Example run
```bash
# Users who signed up in weeks 1-4 of June, retention (active users) at 0-4 weeks after signup
echo '{"granularity":"WEEKLY","date_range":{"start_date":"2026-06-01","end_date":"2026-06-28"},"offsets":{"start":0,"end":4}}' \
  | .ga4/venv/bin/python {SKILLS_DIR}/ga-use/scripts/ga4_cohort.py
```

## Funnel (conversion/drop-off) report (runFunnelReport, v1alpha)
`ga4_funnel.py` shows how much users convert or drop off across ordered steps (e.g. page view ->
add to cart -> purchase). `is_open_funnel` (default false) chooses between a closed funnel (steps
must be completed in order starting from step 1) and an open funnel (entering mid-sequence still counts).

Request spec:
```json
{
  "steps": [
    {"name": "Page view", "event_name": "page_view"},
    {"name": "Add to cart", "event_name": "add_to_cart", "within_duration_seconds": 3600},
    {"name": "Purchase", "event_name": "purchase"}
  ],
  "is_open_funnel": false,
  "date_ranges": [{"start_date": "28daysAgo", "end_date": "today"}],
  "funnel_visualization_type": "STANDARD_FUNNEL",
  "funnel_breakdown": {"dimension": "deviceCategory", "limit": 5},
  "limit": 250
}
```
- `steps` (required, at least 2): each step needs `name` (required) plus **exactly one** of 3 definition styles.
- `date_ranges` (optional, defaults to the last 7 days).

> Warning: **do not put a number in a step's `name`.** The API automatically prefixes responses
> with `"1. "`, `"2. "`, etc. If `name` is given as `"1. Visit start"`, the result becomes
> `"1. 1. Visit start"`.

### 3 ways to define a step
- `event_name` (string): defines the step as a specific event occurring. Example: `"event_name": "purchase"`.
- `field` (string) + `value` or `in_list`: based on a dimension value (string/list only, no numeric conditions). Fine-tune with `match_type` (default `EXACT`) and `case_sensitive` (default false). Example: `{"field": "eventName", "value": "add_to_cart"}`. Warning: funnel steps only allow event-based dimensions — a page dimension like `pagePath` causes a 400 error (see the limitations table in `analysis-recipes.md`).
- `filter_expression` (object, full control): recursively combined with `and`/`or` (list) and `not` (single node), with leaves being `event_name` or `field` (same syntax as above). The syntax resembles `dimension_filter` (runReport), but it's a **funnel-specific type**, so it's a separate tree.

### Step options
- `is_directly_followed_by` (bool, optional): if true, the event must be the **immediate next** one after the previous step to count (any other event in between disqualifies it). If omitted/false, only the order needs to hold.
- `within_duration_seconds` (integer, optional): must be reached within this many seconds of the previous step to count. Example: `3600` counts only purchases made within 1 hour of adding to cart.

### funnel_visualization_type
- `STANDARD_FUNNEL` (default): fills the response's `funnel_table` sub-report. An overall per-step aggregation table.
- `TRENDED_FUNNEL`: fills `funnel_visualization` (trend over dates) in addition to `funnel_table`. Use this to see conversion trends over a period.

### funnel_breakdown
Given as `{"dimension": "deviceCategory", "limit": 5}`, this splits per-step conversion/drop-off by that dimension (device, channel, etc.). `dimension` is required, `limit` is optional (uses the API default if omitted).

### Interpreting the response
The two sub-reports `funnel_table` and `funnel_visualization` each consist of `dimension_headers`, `metric_headers`, `row_count`, and `rows`. With `STANDARD_FUNNEL` only `funnel_table` is filled; with `TRENDED_FUNNEL` both are. Each row holds the user count/rate for a step (and breakdown dimension value, if specified).

### Unsupported (excluded) features
Even where the GA4 Data API supports the following, `ga4_funnel.py` does not accept them. Putting
them in the spec gets rejected locally before the API call (previously they were silently ignored,
so a filter that looked applied had no effect and full unfiltered data came back — now the reason
is explained and it's blocked):
- Request-level `dimension_filter` (runReport's overall filter) — only per-step filters are available.
- `segments` (segment comparison).
- `funnel_next_action` (next-action analysis).
- Filtering on event parameter values (e.g. custom parameter value conditions) — `field` only supports standard dimensions.
- Any other unknown key (including typos) is rejected the same way.

### Example run
```bash
# page_view -> add_to_cart -> purchase funnel, broken down by device
echo '{"steps":[{"name":"Page view","event_name":"page_view"},{"name":"Add to cart","event_name":"add_to_cart"},{"name":"Purchase","event_name":"purchase"}],"date_ranges":[{"start_date":"28daysAgo","end_date":"today"}],"funnel_breakdown":{"dimension":"deviceCategory","limit":5}}' \
  | .ga4/venv/bin/python {SKILLS_DIR}/ga-use/scripts/ga4_funnel.py
```

## E-commerce analysis recipes

Patterns below are confirmed against a live production e-commerce property. Each one calls out the
mistake that looks plausible but is wrong, not just the working shape.

### Item revenue / item performance (`ga4_query.py`)
Standard item-scoped dimensions/metrics (`itemCategory`, `itemName`, `itemId`, `itemRevenue`,
`itemsPurchased`, `itemsViewed`, ...) are queryable without any registration — see "Custom
definitions" above for the item-scoped custom ones (`customItem:`).
```bash
echo '{"dimensions":["itemCategory"],"metrics":["itemRevenue","itemsPurchased"],"date_ranges":[{"start_date":"30daysAgo","end_date":"today"}],"order_bys":[{"metric":"itemRevenue","desc":true}]}' \
  | .ga4/venv/bin/python {SKILLS_DIR}/ga-use/scripts/ga4_query.py
```
> Warning: **item-scoped dimension values can carry raw HTML entities** if that's how the site's
> ecommerce implementation set them (observed on a live property: `itemCategory` values like
> `"Tours &amp; Tickets"` — a literal `&amp;`, not a decoded `&`). Filtering by the human-readable
> form (`"Tours & Tickets"`)
> silently returns zero rows — no error, since it's a perfectly valid filter, it just doesn't match
> anything. If a category/name filter unexpectedly returns nothing, re-query without the filter
> first and copy the exact value as GA4 returns it, HTML entities included.

### Cart-to-purchase funnel, filtered to one device (`ga4_funnel.py`)
The natural-looking mistake is mixing a step's `field`/`event_name` mode with a top-level `and` —
that combination is now rejected locally (confirmed live: it used to silently drop the added
condition and report the *unfiltered* number instead, e.g. "mobile purchases" measuring all
purchases). To combine an event with another condition, use `filter_expression` and put **every**
condition inside the `and`/`or`/`not` list — nothing sits alongside it:
```bash
# Correct: everything nested inside filter_expression's and[]
echo '{"steps":[{"name":"Add to cart","event_name":"add_to_cart"},{"name":"Mobile purchase","filter_expression":{"and":[{"event_name":"purchase"},{"field":"deviceCategory","value":"mobile"}]}}],"date_ranges":[{"start_date":"30daysAgo","end_date":"today"}]}' \
  | .ga4/venv/bin/python {SKILLS_DIR}/ga-use/scripts/ga4_funnel.py
```
The same rule applies to `dimension_filter`/`metric_filter` on the other four scripts: don't put a
`field`/`metric` key next to a top-level `and`/`or`/`not` — nest it inside instead. Both shapes are
now caught locally with a message naming the fix if you get it backwards.

### Revenue by category, with a grand total (`ga4_pivot.py`)
`metric_aggregations: ["TOTAL"]` only populates the `aggregates` array when `pivots` has **2 or
more entries** (confirmed live: with a single pivot, GA4 returns an empty `aggregates` with no
error — it silently looks like the option did nothing). Add a second pivot over any dimension —
even one you don't otherwise care about — to unlock it:
```bash
echo '{"dimensions":["itemCategory","deviceCategory"],"metrics":["itemRevenue"],"pivots":[{"field_names":["itemCategory"],"limit":10,"order_bys":[{"metric":"itemRevenue","desc":true}],"metric_aggregations":["TOTAL"]},{"field_names":["deviceCategory"],"limit":5}],"date_ranges":[{"start_date":"30daysAgo","end_date":"today"}]}' \
  | .ga4/venv/bin/python {SKILLS_DIR}/ga-use/scripts/ga4_pivot.py
```

### "How many purchasers?" — additive vs. deduplicated metrics
`transactions`, `itemRevenue`, `purchaseRevenue`, `itemsPurchased` and similar count/sum metrics
are safe to sum across a dimension split. **`totalPurchasers` is not** — like `activeUsers`, it's a
deduplicated unique-person count, so summing it across `date` or `deviceCategory` overstates the
true total (a purchaser active on multiple days/devices is counted once per row; confirmed live,
+4% on a date split). The response carries `non_additive_metrics`/`note` when this applies — if a
true total is needed, re-query the same period with no dimensions instead of summing rows.
`firstTimePurchasers` is the exception that looks similar but isn't: a first purchase happens in
exactly one row, so summing it is safe (also confirmed live).

## Common output keys

Keys common to every report response:

| Key | Meaning |
|---|---|
| `row_count` | The number of rows **returned** (after truncation by `limit`) |
| `total_row_count` | The **total** number of matching rows. Only appears when truncated |
| `truncated` | `true` means `limit` truncated the result — the Top-N is not the whole dataset |
| `request` | The `property_id` and the full request spec that produced this result (for tracing when recombining) |

Describing a result as "the whole dataset" when `truncated` is true is wrong. If the whole dataset
is needed, raise `limit` and re-query, or state explicitly in the report that it's "based on the top N".

> Warning: **pivot reports don't have `total_row_count` at the top level.** GA4's
> `RunPivotReportResponse` has no single value that can be called "the total row count" —
> cardinality exists **separately per axis (pivot)**. Instead, per-axis truncation is reported
> via `pivot_axes`, and **if even one axis was truncated, a top-level `truncated: true` is
> attached.** So for pivot too, the absence of `truncated` correctly means "nothing was truncated".

Keys that appear only in pivot responses:

| Key | Meaning |
|---|---|
| `pivot_axes` | An array of per-axis truncation info. **In request order** — axis *i* corresponds to `request.spec.pivots[i]` |

Each entry in `pivot_axes`:

| Key | Meaning |
|---|---|
| `returned_values` | The number of **values** actually returned for that axis |
| `total_row_count` | The **total** number of values for that axis (cardinality) |
| `truncated` | `true` means that axis was truncated by `limit` |

> Don't read `returned_values` as a row count. The top-level `row_count` is the number of
> **rows** after crossing axes (3 axis values x 3 axis values = 9 rows), while `returned_values`
> is the number of **values for that one axis** (3). They count different things, so the two
> numbers appearing to disagree is expected.

Axis dimension names are not duplicated inside `pivot_axes` — read them from
`request.spec.pivots[i].field_names`, which is always present in the output. When reporting,
name the truncated axis explicitly. For example, if `pivot_axes[0]` is
`{"returned_values": 3, "total_row_count": 63, "truncated": true}` and
`request.spec.pivots[0].field_names` is `["country"]`, that means "only the top 3 of 63 total countries were shown."

> Warning: **a single axis can have multiple dimensions.** Since `field_names` is a list, an axis
> like `["country", "city"]` is possible. In that case `total_row_count` is not the cardinality of
> either single dimension but of the **combination** — observed: a `["country"]` axis had a
> cardinality of 63, while a `["country", "city"]` axis had **420** (the number of country x city
> pairs). So attributing this truncation to a single dimension — saying "3 of 63 countries" — is
> wrong. Name the axis by joining its fields, e.g. `country x city`, and describe it as
> "the **combination** was truncated" — e.g. "top 3 of 420 total country x city combinations."

Keys that appear only in funnel responses:

| Key | Meaning |
|---|---|
| `steps_without_data` | Names of requested steps that **had no row in the response** (usually meaning zero users reached them) |
| `note` | A human-readable explanation of the above |

Don't assert `steps_without_data` means "zero users" as fact — the API didn't say "zero", it simply
had no row. GA4 omits a step with zero reaching users, so that's usually the correct interpretation,
but when reporting, distinguish the observed fact (no row) from the conventional interpretation
(zero users).

> A missing step is **not guaranteed to be a trailing run.** An open funnel (`is_open_funnel: true`)
> can have zeros only in the middle, with data present in later steps (observed). The script
> identifies actual missing steps using the `"N. "` number in each row label, so the names in
> `steps_without_data` can be trusted as-is.

> Warning: **using `funnel_breakdown` disables missing-step detection.** Rows expand to step x
> breakdown value, breaking the 1:1 label-to-step correspondence. So the absence of
> `steps_without_data` on a breakdown funnel means **"not checked"**, not "nothing missing". If you
> need to confirm empty steps, query again without breakdown.
