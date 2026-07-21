"""[stdlib] Reconciles the taxonomy (taxonomy.json) against real collected data
(collected_events.json) at the event-name level and reports the result.
Pure logic — no API access.
"""
import difflib
import json
import sys
from datetime import datetime, timezone

import param_naming
from ga4_common import (
    collected_events_path,
    custom_definitions_path,
    sibling_script,
    taxonomy_json_path,
)


# How close two names must be to count as a match. Loose enough to catch
# typos/renames (cosulting <-> consulting), tight enough that unrelated
# events don't get paired up.
NEAR_MISS_CUTOFF = 0.85


def find_near_misses(not_seen, undefined):
    """Try to pair names that are in the taxonomy but weren't seen with names
    that were collected but aren't defined.

    Real-world case: the taxonomy had `click_button_cosulting_group` (a typo),
    while what was actually being collected was `click_button_consulting_group`.
    That's not a "missing implementation" — it's a spelling mismatch. But if you
    just list the two buckets separately, this gets buried among everything else
    and nobody notices.
    """
    pairs = []
    for name in not_seen:
        close = difflib.get_close_matches(name, undefined, n=1, cutoff=NEAR_MISS_CUTOFF)
        if close:
            pairs.append({"defined": name, "collected": close[0]})
    return pairs


def diff_events(defined_names, collected_names):
    defined = set(defined_names)
    collected = set(collected_names)
    not_seen = sorted(defined - collected)
    undefined = sorted(collected - defined)
    out = {
        "defined_and_collected": sorted(defined & collected),
        # Mind the name: this means "wasn't seen within this query window (days)",
        # not "isn't implemented". In real measurements, 9 out of 14 flagged events
        # turned out to be working fine (one even had 474 hits over a 365-day
        # window). A 30-day window catches low-frequency events wholesale. The old
        # name `defined_but_missing` asserted a fact that wasn't true and sent
        # people off to investigate code that was working perfectly.
        "defined_not_seen_recently": not_seen,
        "collected_but_undefined": undefined,
    }
    near = find_near_misses(not_seen, undefined)
    if near:
        out["near_misses"] = near
    return out


# Beyond this age, the diff result is hard to trust. If the whole days=30 window
# has drifted into the past, even events that are collecting fine right now show
# up as "not seen".
STALE_CACHE_DAYS = 7


def _cache_freshness(collected):
    """Reports how old the collected-events cache is.

    If the cache has no collection timestamp (old format), freshness can't be
    determined — rather than guessing, we say "unknown". `days` is the window's
    **width**, not its position, so without a timestamp there's no way to tell
    an 8-month-old 30-day snapshot from one pulled today.
    """
    fetched = collected.get("fetched_at")
    if not fetched:
        return {
            "cache_fetched_at": None,
            "cache_hint": "The collected-events cache has no collection timestamp (old format). "
                          "Since we can't tell how old it is, it's safer to re-fetch it with ga4_events.py list.",
        }
    out = {"cache_fetched_at": fetched}
    try:
        when = datetime.fromisoformat(str(fetched))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - when).days
    except ValueError:
        return out
    out["cache_age_days"] = age
    if age >= STALE_CACHE_DAYS:
        out["cache_hint"] = (
            f"The collected-events cache is {age} day(s) old. Events that started "
            "collecting since then will still show up as 'not seen', so re-fetch "
            "with ga4_events.py list and reconcile again."
        )
    return out


def _event_names(obj):
    events = obj.get("events", [])
    if not isinstance(events, list):
        return []
    names = []
    for e in events:
        if not isinstance(e, dict):
            continue
        name = e.get("ga4_name") or e.get("label") or e.get("name")
        if name:
            names.append(name)
    return names


def _defined_parameters(taxonomy):
    """Returns the taxonomy's (name, scope) pairs, deduplicated while preserving order.

    Custom definitions are property-wide, not per-event, so the same parameter
    appearing in multiple events is only classified once. Common parameters that
    don't belong to any specific event are counted as "defined" the same way.
    Doesn't crash on a corrupt taxonomy (same degrade policy as _event_names).
    """
    seen, out = set(), []

    def _collect(params):
        for p in params if isinstance(params, list) else []:
            if not isinstance(p, dict):
                continue
            name = p.get("name")
            if name and name not in seen:
                seen.add(name)
                out.append((name, p.get("scope") or "event"))

    events = taxonomy.get("events")
    for ev in events if isinstance(events, list) else []:
        if not isinstance(ev, dict):
            continue
        _collect(ev.get("parameters"))
    _collect(taxonomy.get("common_parameters"))
    return out


def _defined_user_properties(taxonomy):
    """Returns the taxonomy's (name, scope) pairs, deduplicated while preserving order.

    Doesn't crash on a corrupt taxonomy (same degrade policy as _event_names).
    """
    seen, out = set(), []
    ups = taxonomy.get("user_properties")
    for up in ups if isinstance(ups, list) else []:
        if not isinstance(up, dict):
            continue
        name = up.get("name")
        if name and name not in seen:
            seen.add(name)
            out.append((name, up.get("scope") or "user"))
    return out


def _classify_section(pairs, registry, scope_filter):
    """Classifies (name, scope) pairs and also reports registered-but-undefined ones."""
    items = [param_naming.classify_parameter(n, s, registry) for n, s in pairs]
    counts = {"defined_and_registered": 0, "defined_not_registered": 0,
              "standard_equivalent": 0}
    for it in items:
        counts[it["classification"]] += 1

    defined_names = {n for n, _ in pairs}
    by_param = (registry or {}).get("by_parameter") or {}
    registered_not_defined = [
        param_naming.describe_parameter(name, scope_filter, registry)
        for name, entries in by_param.items()
        if name not in defined_names
        and any(e.get("scope") == scope_filter for e in entries)
    ]
    registered_not_defined.sort(key=lambda x: x["parameter"])
    return {
        "available": True,
        "items": items,
        "counts": counts,
        "registered_not_defined": registered_not_defined,
    }


_REGISTRY_HINT = {
    "available": False,
    "hint": ("No custom definition status found. Run this first:\n"
             f"  .ga4/venv/bin/python {sibling_script('ga-taxonomy', 'custom_dims.py')} fetch"),
}


def build_report():
    tp = taxonomy_json_path()
    cp = collected_events_path()
    if not tp.exists():
        return {
            "ok": False,
            "error": "The taxonomy (taxonomy.json) doesn't exist.",
            "hint": "Create the taxonomy first with parse_taxonomy.py.",
        }
    if not cp.exists():
        return {
            "ok": False,
            "error": "The collected-events cache (collected_events.json) doesn't exist.",
            "hint": "Fetch real collected data first with ga4_events.py list.",
        }
    try:
        taxonomy = json.loads(tp.read_text(encoding="utf-8"))
        collected = json.loads(cp.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return {
            "ok": False,
            "error": f"A cache file is corrupted: {e}",
            "hint": "Regenerate the file with parse_taxonomy.py or ga4_events.py list.",
        }
    if not isinstance(taxonomy, dict) or not isinstance(collected, dict):
        return {
            "ok": False,
            "error": "A cache file's structure is invalid (top level isn't an object).",
            "hint": "Regenerate the file with parse_taxonomy.py or ga4_events.py list.",
        }
    d = diff_events(_event_names(taxonomy), _event_names(collected))

    registry = None
    rp = custom_definitions_path()
    if rp.exists():
        try:
            loaded = json.loads(rp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                registry = loaded
        except json.JSONDecodeError:
            registry = None  # degrade a corrupted registry to "not available"

    if registry is None:
        # If both sections shared the same dict, mutating one would leak into
        # the other. Give each its own copy.
        parameters = dict(_REGISTRY_HINT)
        user_properties = dict(_REGISTRY_HINT)
    else:
        try:
            parameters = _classify_section(
                _defined_parameters(taxonomy), registry, "event")
            user_properties = _classify_section(
                _defined_user_properties(taxonomy), registry, "user")
        except ValueError as e:
            return {
                "ok": False,
                "error": f"The taxonomy has an invalid scope value: {e}",
                "hint": "Regenerate taxonomy.json with parse_taxonomy.py.",
            }

    days = collected.get("days")
    report = {
        "ok": True,
        "days": days,
        "defined_not_seen_recently": d["defined_not_seen_recently"],
        "collected_but_undefined": d["collected_but_undefined"],
        "defined_and_collected": d["defined_and_collected"],
        "counts": {
            "defined_and_collected": len(d["defined_and_collected"]),
            "defined_not_seen_recently": len(d["defined_not_seen_recently"]),
            "collected_but_undefined": len(d["collected_but_undefined"]),
        },
        "parameters": parameters,
        "user_properties": user_properties,
    }
    if "near_misses" in d:
        report["near_misses"] = d["near_misses"]
    report.update(_cache_freshness(collected))
    if d["defined_not_seen_recently"]:
        window = f"the last {days} days" if days else "this query window"
        report["note"] = (
            f"defined_not_seen_recently means 'wasn't seen during {window}', "
            "not 'isn't implemented'. Low-frequency events get caught by this as-is, "
            "so before concluding an implementation is missing, check over a longer "
            "period (ga4_events.py list --days 365)."
        )
    return report


def main(argv=None):
    report = build_report()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report.get("ok"):
        sys.exit(1)


if __name__ == "__main__":
    main()
