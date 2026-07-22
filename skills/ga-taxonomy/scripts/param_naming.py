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
    # Added 2026-07-22. Enhanced measurement sends these alongside the entries
    # above, from the same events, and GA4 populates the matching standard
    # dimension directly. Five were confirmed by querying a live property and
    # getting real values back: linkDomain, linkClasses, outbound (outbound
    # click), videoUrl, videoProvider (video events).
    "link_domain": "linkDomain",
    "link_classes": "linkClasses",
    "outbound": "outbound",
    "video_url": "videoUrl",
    "video_provider": "videoProvider",
    # These three came back "(not set)" on that property only because it has no
    # such data — no file_download events at all, and its outbound links carry
    # neither id nor text. The dimensions do exist in its metadata, and each is a
    # documented parameter of the very events whose siblings above are already
    # confirmed (link_url/file_name). Weaker evidence than the five above, so
    # recorded as such rather than presented as measured.
    "link_id": "linkId",
    "link_text": "linkText",
    "file_extension": "fileExtension",
}

# Deliberately NOT in the table above, though each has a standard dimension that
# exists — and two of them return real data on a live property, which is exactly
# what makes them tempting:
#   language -> language     the device/browser language GA4 derives itself. A
#                            taxonomy parameter that happens to be named
#                            `language` is a different value entirely.
#   visible  -> visible      returns true/false live, but which event parameter
#                            feeds it could not be established. Unattributed.
#   achievement_id, character, group_id
#                            gaming recommended-event parameters, which require
#                            registration like any other custom parameter.
# This is the same trap the source/medium/campaign block below describes: a
# matching name is not evidence of a matching source.

# items array field name -> standard item-scoped dimension. Consulted ONLY when
# scope == "item". Applying it to an event-scoped parameter would reproduce the
# exact error the comment block below warns about: a bare `item_name` sent as a
# direct event parameter is a different value from itemName in the items array.
#
# Verified on 2026-07-21 against a live property's metadata: all 18 entries are
# real, and they cover every item-scoped dimension the property exposes.
# When adding an entry, always confirm it appears in the metadata first (no guessing).
ITEM_STANDARD_DIMENSIONS = {
    "item_id": "itemId",
    "item_name": "itemName",
    "item_brand": "itemBrand",
    "item_variant": "itemVariant",
    "item_category": "itemCategory",
    "item_category2": "itemCategory2",
    "item_category3": "itemCategory3",
    "item_category4": "itemCategory4",
    "item_category5": "itemCategory5",
    "item_list_id": "itemListId",
    "item_list_name": "itemListName",
    "index": "itemListPosition",
    "affiliation": "itemAffiliation",
    "location_id": "itemLocationID",
    "promotion_id": "itemPromotionId",
    "promotion_name": "itemPromotionName",
    "creative_name": "itemPromotionCreativeName",
    "creative_slot": "itemPromotionCreativeSlot",
}

# items array fields that have NO equivalent dimension — only an aggregate
# metric. Registration is neither required nor possible, so these count as
# standard_equivalent, but the value is an aggregate rather than the raw
# per-item figure. The note carries that caveat.
ITEM_STANDARD_METRICS = {
    "price": "itemRevenue",
    "quantity": "itemsPurchased",
    "discount": "itemDiscountAmount",
}

ITEM_METRIC_NOTE = ("Queryable without registration, but this is an aggregate "
                    "metric over the items array, not the raw per-item value.")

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


def _validate_scope(scope):
    """Raises ValueError with the shared, user-facing message if scope is invalid.

    Shared by describe_parameter and resolve_scope so the error text can't
    drift between the two call sites — a report surfaces whichever one
    validated first, so the wording has to stay identical.
    """
    if scope not in VALID_SCOPES:
        raise ValueError(f"scope must be one of {VALID_SCOPES}: {scope!r}")


def registry_entries(registry, name):
    """Entries for one parameter from custom_definitions.json, defensively.

    taxonomy_diff degrades a registry that fails to parse or isn't an object,
    but never checked the shape INSIDE it — so a `by_parameter` that is a
    string, an entry that isn't a list, or a null element all reached
    `e.get(...)` and crashed with a raw AttributeError. This repo defends
    corrupt config.json and taxonomy.json explicitly (load_config,
    _event_names, _defined_parameters all degrade); custom_definitions.json
    was the one cache file left without that treatment, and a marketer must
    never be shown a stack trace.

    Found by enumerating dict-reading sites mechanically, the same way the
    ga-use sweep was finally done.
    """
    if not isinstance(registry, dict):
        return []
    by_param = registry.get("by_parameter")
    if not isinstance(by_param, dict):
        return []
    entries = by_param.get(name)
    if not isinstance(entries, list):
        return []
    return [e for e in entries if isinstance(e, dict)]


def describe_parameter(name, scope, registry):
    """Pull lookup info for a parameter from the registry (does not decide classification).

    -> {"parameter", "scope", "kind", "api_names", "unit"}
    If unregistered, kind/unit are None and api_names is an empty list.
    """
    _validate_scope(scope)

    entries = [e for e in registry_entries(registry, name) if e.get("scope") == scope]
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


def resolve_scope(name, declared_scope, registry):
    """Decide a parameter's scope. -> (scope, ambiguous)

    The taxonomy states the scope when it can (an `items.` prefix or a scope
    column); that statement always wins. When it can't, we do NOT guess from
    the name — we look up what is actually registered, which is a fact rather
    than an inference. Only when the registry is silent too do we fall back to
    'event' and flag the result as ambiguous, so the report can ask the user to
    make the scope explicit instead of quietly asserting one.

    `declared_scope` must be `None` (the parser looked and found nothing
    stated) or a member of VALID_SCOPES. Anything else is corrupt data, not
    "unstated" — raising here (like describe_parameter/classify_parameter)
    keeps a typo'd scope from being silently swallowed into a false
    ambiguous-event classification.
    """
    if declared_scope is not None:
        _validate_scope(declared_scope)
        return declared_scope, False
    scopes = {e.get("scope") for e in registry_entries(registry, name)}
    # GA4 permits registering the same name under both event and item scope at
    # once. When both are present this check order intentionally settles the
    # conflict in favor of event scope rather than flagging it ambiguous.
    if "event" in scopes:
        return "event", False
    if "item" in scopes:
        return "item", False
    return "event", True


def classify_parameter(name, scope, registry):
    """Classify a single parameter.

    -> {"parameter", "scope", "classification", "kind", "api_names",
       "standard_dimension", "standard_metric", "note", "ambiguous", "unit"}

    classification is one of three values:
      - defined_and_registered:  exists in the registry under the same scope
      - standard_equivalent:     unregistered but queryable as a standard
                                 dimension (or, for item metrics, as an
                                 aggregate metric)
      - defined_not_registered:  neither of the above -> a candidate for a
                                 registration request to the administrator
    """
    described = describe_parameter(name, scope, registry)
    standard = None
    standard_metric = None
    note = None
    if scope == "item":
        standard = ITEM_STANDARD_DIMENSIONS.get(name)
        if standard is None:
            standard_metric = ITEM_STANDARD_METRICS.get(name)
            if standard_metric:
                note = ITEM_METRIC_NOTE
    elif scope == "event":
        standard = STANDARD_EQUIVALENTS.get(name)
    # else: scope == "user" — STANDARD_EQUIVALENTS is an event-scope table
    # (GA4's automatic collection/enhanced measurement receives these exact
    # parameters at event scope). A user-scoped parameter that merely shares a
    # name with an entry (e.g. "method") must not be matched against it.

    if described["api_names"]:
        classification = "defined_and_registered"
    elif standard or standard_metric:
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
        "standard_metric": standard_metric,
        "note": note,
        "ambiguous": False,
        "unit": described["unit"],
    }
