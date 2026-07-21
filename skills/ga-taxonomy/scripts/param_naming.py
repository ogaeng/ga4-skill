"""[stdlib] Matching rules between taxonomy parameters and GA4 custom definitions. Pure logic — no API access.

This module does not invent lookup names. Whether a parameter is a dimension
or a metric lives only in the API response (custom_definitions.json), so this
module 'looks up' that registry rather than 'guessing' names.
"""

# Parameter name -> standard dimension name. These are queryable without
# registration, so flagging them as 'unregistered' would be a false positive.
# Confirmed on 2026-07-20 against live property metadata: all 11 entries are real.
# When adding an entry, always confirm it appears in the metadata first (no guessing).
STANDARD_EQUIVALENTS = {
    "page_location": "pageLocation",
    "page_path": "pagePath",
    "page_title": "pageTitle",
    "page_referrer": "pageReferrer",
    "search_term": "searchTerm",
    "percent_scrolled": "percentScrolled",
    "link_url": "linkUrl",
    "file_name": "fileName",
    "video_title": "videoTitle",
    "method": "method",
    "content_type": "contentType",
}

# The names below are **deliberately left out. Do not add them back.**
#
# STANDARD_EQUIVALENTS means "queryable as a standard dimension without
# registration." The entries above qualify because GA4's automatic collection
# and enhanced measurement **receive that exact parameter and use it directly
# to populate the matching standard dimension** (confirmed by measurement: the
# taxonomy's `method` value matched the standard `method` lookup result exactly).
#
# By contrast, the names below only look similar but come from a different
# source:
#   source   -> sessionSource        a **session-attribution** value GA4 computes
#   medium   -> sessionMedium        from UTM parameters/referrer
#   campaign -> sessionCampaignName  (unrelated to a directly-sent event parameter)
#   item_name -> itemName            an item-scoped value from the ecommerce
#                                     **items array**
#
# Adding these to the lookup table would tell users "no registration needed,"
# but querying them in practice returns plausible-looking data that belongs to
# something else entirely — not your parameter — and no error is raised.
# If you send these as direct event parameters, a custom dimension
# **registration is actually required**, so classifying them as
# defined_not_registered is the factually correct outcome.

# Reporting order for a metric's aggregation variants. default (the sum) comes first.
_AGGREGATION_ORDER = {"default": 0, "average": 1, "count": 2}

# Valid scopes for a GA4 custom definition. Guarded against literal values so a
# typo'd scope doesn't silently get classified as 'unregistered', which would
# send administrators a bogus registration request.
VALID_SCOPES = ("event", "user", "item")


def describe_parameter(name, scope, registry):
    """Pull lookup info for a parameter from the registry (does not decide classification).

    -> {"parameter", "scope", "kind", "api_names", "unit"}
    If unregistered, kind/unit are None and api_names is an empty list.
    """
    if scope not in VALID_SCOPES:
        raise ValueError(f"scope must be one of {VALID_SCOPES}: {scope!r}")

    by_param = (registry or {}).get("by_parameter") or {}
    entries = [e for e in (by_param.get(name) or []) if e.get("scope") == scope]
    entries.sort(key=lambda e: _AGGREGATION_ORDER.get(e.get("aggregation", "default"),
                                                      len(_AGGREGATION_ORDER)))

    # Confirmed on 2026-07-20: on this property, no name is registered as both
    # a dimension and a metric at once (dimension suffixes ∩ metric suffixes = 0).
    # Whether GA4 forbids this outright is unconfirmed, so if a mixed case is
    # ever observed, kind should become a set instead.
    kind = entries[0].get("kind") if entries else None
    # Unit is only read from the default variant. The count variant is always
    # TYPE_INTEGER, and picking it up would turn a millisecond metric into an integer.
    # The kind guard is a harmless redundancy under the current schema (DimensionMetadata
    # has no type field, so dimension entries are None anyway regardless). Kept in case
    # the schema changes.
    unit = None
    for e in entries:
        if e.get("kind") == "metric" and e.get("aggregation", "default") == "default":
            unit = e.get("type")
            break

    return {
        "parameter": name,
        "scope": scope,
        "kind": kind,
        "api_names": [e["api_name"] for e in entries if e.get("api_name")],
        "unit": unit,
    }


def classify_parameter(name, scope, registry):
    """Classify a single parameter.

    -> {"parameter", "scope", "classification", "kind", "api_names",
       "standard_dimension", "unit"}

    classification is one of three values:
      - defined_and_registered:  exists in the registry under the same scope
      - standard_equivalent:     unregistered but queryable as a standard dimension
      - defined_not_registered:  neither of the above -> a candidate for a registration request to the administrator
    """
    described = describe_parameter(name, scope, registry)
    standard = STANDARD_EQUIVALENTS.get(name)

    if described["api_names"]:
        classification = "defined_and_registered"
    elif standard:
        classification = "standard_equivalent"
    else:
        classification = "defined_not_registered"

    return {
        "parameter": described["parameter"],
        "scope": described["scope"],
        "classification": classification,
        "kind": described["kind"],
        "api_names": described["api_names"],
        "standard_dimension": standard,
        "unit": described["unit"],
    }
