"""Event taxonomy (xlsx/csv/Google Sheets) -> .ga4/taxonomy.json + taxonomy.md.

Instead of a fixed header, an alias dictionary (taxonomy_schema) maps columns to
canonical fields.
Multiple sheets are classified into event/user-property sheets by header content.
A parameter row (all name columns blank) is attributed to the previous event.
If automatic mapping fails, needs_mapping is emitted, and an explicit mapping is
accepted via --map.
"""
import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

from ga4_common import (
    format_api_error,
    ga4_dir,
    taxonomy_json_path,
    taxonomy_md_path,
)
from taxonomy_schema import (
    EVENT_FIELD_ALIASES,
    USER_PROP_FIELD_ALIASES,
    apply_event_context_rules,
    apply_user_prop_context_rules,
    detect_mapping,
    normalize,
    parse_map_arg,
)

# For validating the right-hand side of --map: the union of both alias dictionaries'
# keys is the full set of known canonical fields.
KNOWN_FIELDS = set(EVENT_FIELD_ALIASES) | set(USER_PROP_FIELD_ALIASES)


# ---- Reading sheets --------------------------------------------------------

# csv has no notion of tabs, so this is an internal-only placeholder key. Never
# shown to the user as-is ("available sheets: (csv)" would be meaningless to a
# marketer) — parse_file rejects --sheet combined with csv input with a separate,
# clear message instead of exposing this key.
CSV_SHEET_KEY = "(csv)"


def read_sheets_from_file(path: Path) -> dict:
    """Local file -> {sheet name: [[cell,...],...]}. All sheets for xlsx, one for csv."""
    ext = path.suffix.lower()
    if ext in (".xlsx", ".xls"):
        return _read_excel_sheets(path)
    if ext == ".csv":
        return {CSV_SHEET_KEY: _read_csv(path)}
    raise ValueError(f"Unsupported file type: {ext} (only xlsx, xls, csv, or a Google Sheets URL)")


def _read_excel_sheets(path: Path) -> dict:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheets = {}
        for ws in wb.worksheets:
            rows = []
            for r in ws.iter_rows(values_only=True):
                rows.append(["" if c is None else str(c).strip() for c in r])
            sheets[ws.title] = rows
        return sheets
    finally:
        wb.close()


def _read_csv(path: Path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [[c.strip() for c in row] for row in csv.reader(f)]


# ---- Mapping / building ----------------------------------------------------

def _cell(row, idx) -> str:
    if idx is None or idx >= len(row):
        return ""
    v = row[idx]
    return "" if v is None else str(v).strip()


def _apply_overrides(header, aliases, overrides, context_rules=None):
    """Overlays an explicit --map on top of the automatic mapping (explicit wins).

    - Context rules (context_rules) are applied right after automatic mapping ->
      --map wins over the rules.
    - If an override's right-hand field isn't in the union of both dictionaries,
      raise ValueError (catch typos early).
    - Only overrides whose key is in this aliases dictionary are applied in this
      pass (fields belonging to the other dictionary are skipped).
    - Resolve field conflicts: before assigning, remove any existing column
      already holding the same field, to keep a 1:1 mapping.
    """
    mapping, unmapped = detect_mapping(header, aliases)
    if context_rules is not None:
        mapping, unmapped = context_rules(header, mapping, unmapped)
    if not overrides:
        return mapping, unmapped
    valid_here = set(aliases)
    overridden_headers = set()  # original headers (normalized) consumed by an override in this pass
    for idx, h in enumerate(header):
        head = "" if h is None else str(h).strip()
        if not head:
            continue
        norm = normalize(head)
        field = overrides.get(norm)
        if not field:
            continue
        if field not in KNOWN_FIELDS:
            raise ValueError(
                f"Unknown field in --map: {field!r}. "
                f"Allowed fields: {', '.join(sorted(KNOWN_FIELDS))}"
            )
        if field not in valid_here:
            # A field that isn't this pass's concern (belongs to the other dictionary) is skipped here.
            continue
        # If this column was already automatically assigned to a different field, undo that assignment.
        for existing_field, existing_idx in list(mapping.items()):
            if existing_idx == idx:
                mapping.pop(existing_field)
        mapping.pop(field, None)  # clear so the same field doesn't remain on a different column
        mapping[field] = idx
        overridden_headers.add(norm)
    unmapped = [h for h in unmapped if normalize(h) not in overridden_headers]
    return mapping, unmapped


def build_events(data_rows, mapping):
    events = []
    index = {}
    last_category = ""
    common_parameters = []
    for row in data_rows:
        category = _cell(row, mapping.get("category"))
        if category:
            last_category = category
        else:
            # A vertically merged cell arrives as an empty string, so it inherits
            # the previous category. Event/description/event-name are NOT
            # forward-filled — a blank value there means "this is a parameter
            # row for the previous event."
            category = last_category
        label = _cell(row, mapping.get("event_label"))
        ga4 = _cell(row, mapping.get("ga4_name"))
        edesc = _cell(row, mapping.get("event_description"))
        pname = _cell(row, mapping.get("param_name"))
        ptype = _cell(row, mapping.get("param_type"))
        pdesc = _cell(row, mapping.get("param_description"))
        pex = _cell(row, mapping.get("param_example"))
        if not any([category, label, ga4, edesc, pname, ptype, pdesc, pex]):
            continue
        if label or ga4:
            ga4_final = ga4 or label
            label_final = label or ga4
            key = (category, ga4_final)
            if key not in index:
                ev = {
                    "category": category,
                    "label": label_final,
                    "ga4_name": ga4_final,
                    "description": edesc,
                    "parameters": [],
                }
                index[key] = ev
                events.append(ev)
            target = index[key]
        else:
            target = events[-1] if events else None
        if pname:
            param = {"name": pname, "type": ptype, "description": pdesc,
                     "example": pex, "scope": "event"}
            if target is None:
                # No event to attach to yet -> a common parameter that doesn't
                # belong to any specific event. The sheet doesn't say which event
                # it belongs to, so we don't make one up — it's kept separately.
                # This is decided purely by position: a common-parameter block
                # must sit above the first event. If it appears between events,
                # it's silently absorbed into the previous event's parameters
                # (no error) — this is not decided by the category string.
                common_parameters.append(param)
            else:
                target["parameters"].append(param)
    return events, common_parameters


def build_user_properties(data_rows, mapping):
    """Collects every row where a user-property column is filled in.

    Some taxonomies mix events and user properties in one sheet, so rows are
    scanned individually. This catches both a user-property block at the top
    and inline notation next to an event.
    Deduplication happens once, after build_from_sheets gathers all sheets.
    """
    props = []
    for row in data_rows:
        name = _cell(row, mapping.get("up_name"))
        if not name:
            continue
        props.append({
            "name": name,
            "type": _cell(row, mapping.get("up_type")),
            "description": _cell(row, mapping.get("up_description")),
            "example": _cell(row, mapping.get("up_example")),
            "scope": "user",
        })
    return props


def _dedupe_by_name(items):
    """Deduplicates by name. Keeps the first-seen item (and its description)."""
    seen, out = set(), []
    for it in items:
        name = it.get("name")
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(it)
    return out


def collect_param_types(sheets, skip=()):
    """Collects (name -> type) from a reference tab that only holds parameter types.

    Some operational taxonomies have no type column on the event tab, and instead
    keep a separate tab collecting parameter types (observed shape: "Custom
    Parameter | Type | (blank) | Default Parameter | Type"). Skipping this tab
    would leave every parameter type in the taxonomy blank, and the "Type" column
    in taxonomy.md would look entirely empty — even though the information exists
    in the same workbook.

    Finds every header pair where **the column right after a name column is a
    type column**, so whether there's one such pair or several (as in the example
    above), they're all read by the same rule. detect_mapping only captures one
    column per field and would miss the second pair, so it isn't used here.
    """
    name_aliases = set(EVENT_FIELD_ALIASES["param_name"])
    type_aliases = set(EVENT_FIELD_ALIASES["param_type"])
    types = {}
    for sheet, rows in sheets.items():
        if sheet in skip or not rows:
            continue
        header = [normalize(h) for h in rows[0]]
        pairs = [
            (i, i + 1)
            for i in range(len(header) - 1)
            if header[i] in name_aliases and header[i + 1] in type_aliases
        ]
        if not pairs:
            continue
        for row in rows[1:]:
            for name_i, type_i in pairs:
                if name_i >= len(row):
                    continue
                name = str(row[name_i]).strip()
                if not name:
                    continue
                value = str(row[type_i]).strip() if type_i < len(row) else ""
                # Keep the first value seen — if the same name appears on
                # multiple tabs, the earlier one wins.
                types.setdefault(name, value)
    return {k: v for k, v in types.items() if v}


def apply_param_types(events, common_parameters, types):
    """Fills in only the empty parameter types, from the reference table's values.

    A type written directly in the taxonomy always wins — the reference table is
    a fallback source only.
    """
    filled = 0
    buckets = [e.get("parameters") or [] for e in events]
    buckets.append(common_parameters)
    for params in buckets:
        for p in params:
            if p.get("type"):
                continue
            value = types.get(p.get("name"))
            if value:
                p["type"] = value
                filled += 1
    return filled


def build_from_sheets(sheets: dict, overrides=None, sheet_name=None) -> dict:
    """Scans the sheets and builds events/common_parameters/user_properties.

    A single sheet can be an event sheet while also holding user properties, so
    the two checks are applied independently (not via elif). If sheet_name is
    given, only that one sheet is treated as the event sheet — the rest are
    ignored as events, but user properties are still collected from every sheet.
    Otherwise, using --sheet on a taxonomy where the event tab and the
    user-property tab are separate would wipe out the user properties entirely.
    """
    if sheet_name is not None and sheet_name not in sheets:
        err = ValueError(
            f"Sheet {sheet_name!r} was not found. "
            f"Available sheets: {', '.join(sheets)}"
        )
        # main() forwards this hint as-is in the JSON response — a typo'd or
        # extra-whitespace tab name is a common mistake, so showing the actual
        # tab list directly helps the retry. At this point we haven't yet
        # classified which tabs look like event sheets (that happens in the loop
        # below), so we can't narrow the list to just the event-looking tabs —
        # instead, the wording makes clear that the user needs to point at "the
        # tab that has the event taxonomy", not just "any one of these" (e.g.
        # naming a tab that only has user properties will bounce back to
        # needs_mapping again).
        err.hint = (
            "Re-specify --sheet with the exact name of the tab that holds the event "
            f"taxonomy (the one with an event name column, etc.): {', '.join(sheets)} "
            "(a tab with only user properties is not a valid target. Also watch for "
            "leading/trailing whitespace and typos)"
        )
        raise err
    events, common_parameters, user_properties, unresolved = [], [], [], []
    event_sheets = []
    found_event_sheet = False
    for name, rows in sheets.items():
        if not rows:
            continue
        header = rows[0]
        emap, _ = _apply_overrides(header, EVENT_FIELD_ALIASES, overrides,
                                   apply_event_context_rules)
        umap, _ = _apply_overrides(header, USER_PROP_FIELD_ALIASES, overrides,
                                   apply_user_prop_context_rules)
        is_event = "event_label" in emap or "ga4_name" in emap
        if sheet_name is not None and name != sheet_name:
            is_event = False  # Only the tab named by --sheet is treated as the event sheet.
        is_up = "up_name" in umap
        if is_event:
            found_event_sheet = True
            event_sheets.append(name)
            evs, commons = build_events(rows[1:], emap)
            events.extend(evs)
            common_parameters.extend(commons)
        if is_up:
            user_properties.extend(build_user_properties(rows[1:], umap))
        if not is_event and not is_up:
            unresolved.append({
                "sheet": name,
                "headers": [str(h).strip() for h in header if str(h).strip()],
                "detected_event": emap,
            })
    # Even if the event tab has no type column, fill it in from a reference tab
    # that only collects types, if one exists. The event tabs themselves are
    # excluded — their types were already read row by row.
    types = collect_param_types(sheets, skip=set(event_sheets))
    typed_count = apply_param_types(events, common_parameters, types)

    return {
        "events": events,
        "common_parameters": common_parameters,
        "user_properties": _dedupe_by_name(user_properties),
        "found_event_sheet": found_event_sheet,
        "unresolved": unresolved,
        "event_sheets": event_sheets,
        "param_types_from_reference": typed_count,
    }


def parse_file(path, overrides=None, sheet_name=None) -> dict:
    sheets = read_sheets_from_file(Path(path))
    if not sheets or all(not r for r in sheets.values()):
        raise ValueError("The file is empty.")
    if sheet_name is not None and set(sheets) == {CSV_SHEET_KEY}:
        # csv only ever has one tab, so --sheet is meaningless. Rather than
        # exposing the placeholder key ("(csv)") in the error as-is, reject it
        # with a clear explanation of why it isn't needed — silently ignoring it
        # could leave the user unsure whether the tab they specified actually
        # took effect.
        err = ValueError("This file has only one tab. Re-run without the --sheet option.")
        err.hint = "A csv file has no separate tabs. Re-run without --sheet."
        raise err
    return build_from_sheets(sheets, overrides, sheet_name)


# ---- Output -----------------------------------------------------------------

def _md_cell(value) -> str:
    """Makes a single table cell safe for markdown.

    Real-world taxonomies have had example values containing `|` (e.g. "...
    consulting | Ogaeng Marketing"), which broke the table. Line breaks are
    handled the same way, since they'd also split a row.
    """
    text = "" if value is None else str(value)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("|", "\\|")
    return text.replace("\n", "<br>")


# taxonomy.md is an interface consumed by ga-use. Writing only the parameter
# name naturally leads to querying it as `customEvent:<name>`, which produced a
# 400 in practice:
#   customEvent:method   -> "Field customEvent:method is not a valid dimension"
#     (method is a GA4 **standard dimension** and must not get a prefix)
#   customEvent:event_id -> unregistered, so it can't be queried at all (a
#     parameter that appeared in 14 of 31 taxonomy events)
# So the table also carries "what is this parameter actually called, and can it
# be queried" for each one. The determination uses only the local file (no API
# call needed) — if custom_definitions.json is absent, it says registration
# status is unknown rather than pretending to know.
QUERY_NAME_UNKNOWN = "Needs confirmation"


def _load_registry():
    """Reads custom_definitions.json if present. Returns None if missing or corrupt."""
    path = ga4_dir() / "custom_definitions.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def query_name(name, scope, registry):
    """Builds a one-line description of the name (and caveats) actually used to query a parameter."""
    import param_naming

    try:
        info = param_naming.classify_parameter(name, scope, registry or {})
    except ValueError:
        return QUERY_NAME_UNKNOWN
    if info["api_names"]:
        label = info["api_names"][0]
        if info["kind"] == "metric":
            return f"{label} (metric)"
        return label
    if info.get("standard_dimension"):
        # A standard dimension is used as-is, without the customEvent: prefix —
        # adding it causes a 400.
        return f"{info['standard_dimension']} (standard)"
    if registry is None:
        return f"customEvent:{name} ({QUERY_NAME_UNKNOWN})"
    return "Not registered — cannot query"


def to_markdown(events, user_properties, common_parameters=None, registry=None):
    lines = ["# Event Taxonomy", ""]
    if registry is None:
        lines.append("> `Needs confirmation` in the Query Name column means this could not "
                     "be determined because custom definition registration status "
                     "(`custom_definitions.json`) isn't available. Fetch it with "
                     "`custom_dims.py fetch` to fill it in.")
    else:
        lines.append("> `(standard)` means a GA4 standard dimension used as-is without a "
                     "prefix, `(metric)` means it's registered as a metric and belongs in "
                     "metrics, and `Not registered — cannot query` means it cannot be "
                     "queried until registered as a custom definition.")
    lines.append("")
    by_cat, order = {}, []
    for ev in events:
        c = ev["category"] or "(Uncategorized)"
        if c not in by_cat:
            by_cat[c] = []
            order.append(c)
        by_cat[c].append(ev)
    for c in order:
        lines.append(f"## Category: {c}")
        lines.append("")
        for ev in by_cat[c]:
            title = ev["ga4_name"]
            if ev["label"] and ev["label"] != ev["ga4_name"]:
                title += f" (label: {ev['label']})"
            lines.append(f"### {title}")
            if ev["description"]:
                lines.append(ev["description"])
            lines.append("")
            if ev["parameters"]:
                lines.append("| Parameter | Query Name | Type | Description | Example Value |")
                lines.append("|---|---|---|---|---|")
                for p in ev["parameters"]:
                    lines.append(
                        f"| {_md_cell(p['name'])} "
                        f"| {_md_cell(query_name(p['name'], 'event', registry))} "
                        f"| {_md_cell(p['type'])} "
                        f"| {_md_cell(p['description'])} | {_md_cell(p['example'])} |"
                    )
                lines.append("")
    if common_parameters:
        lines.append("## Common Parameters")
        lines.append("")
        lines.append("| Parameter | Query Name | Type | Description | Example Value |")
        lines.append("|---|---|---|---|---|")
        for p in common_parameters:
            lines.append(
                f"| {_md_cell(p['name'])} "
                f"| {_md_cell(query_name(p['name'], 'event', registry))} "
                f"| {_md_cell(p['type'])} "
                f"| {_md_cell(p['description'])} | {_md_cell(p['example'])} |"
            )
        lines.append("")
    if user_properties:
        lines.append("## User Properties")
        lines.append("")
        lines.append("| Property | Type | Description | Example Value |")
        lines.append("|---|---|---|---|")
        for up in user_properties:
            lines.append(
                f"| {_md_cell(up['name'])} | {_md_cell(up['type'])} "
                f"| {_md_cell(up['description'])} | {_md_cell(up['example'])} |"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


# Parsing wholesale replaces the existing taxonomy. Parsing the wrong file/sheet
# once wipes out everything accumulated so far, so a copy is kept before
# overwriting. A single backup (taxonomy.json.bak) would get overwritten by a
# second bad parse in a row and become useless, so the last BACKUP_KEEP
# generations are kept.
#
# The backup unit is a timestamped **folder**, not a file. Rolling back only the
# json would leave taxonomy.md (which ga-use reads) broken, so the moment you
# think you've recovered, you'd actually be analyzing against a corrupted
# taxonomy. Both artifacts must be bundled as one generation.
BACKUP_DIR_NAME = "taxonomy_backups"
BACKUP_KEEP = 5
# Only folders matching this shape are cleaned up — a folder a human created
# separately is never deleted.
BACKUP_STAMP_GLOB = "[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9]*"


def _counts_of(data):
    return {
        "event_count": len(data.get("events") or []),
        "common_parameter_count": len(data.get("common_parameters") or []),
        "user_property_count": len(data.get("user_properties") or []),
        "source": data.get("source"),
    }


def backup_existing():
    """Copies the existing outputs into a timestamped folder and returns (folder path, previous counts).

    Returns (None, None) if there was no existing taxonomy.json. Even if the file
    is corrupted and can't be read, a copy is still kept, with counts as None —
    preserving a way to roll back matters more than reporting counts.
    A failed backup doesn't block parsing itself (returns None), but doesn't
    pretend to have succeeded either.
    """
    current = taxonomy_json_path()
    if not current.exists():
        return None, None

    try:
        previous = json.loads(current.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        previous = None
    counts = _counts_of(previous) if isinstance(previous, dict) else None

    try:
        backup_root = ga4_dir() / BACKUP_DIR_NAME
        backup_root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = backup_root / stamp
        # Running twice within the same second collides on the name and
        # overwrites the previous backup. A suffixed name sorts after the plain
        # one (the prefix is shorter), so chronological order is preserved.
        suffix = 1
        while dest.exists():
            dest = backup_root / f"{stamp}-{suffix}"
            suffix += 1
        dest.mkdir(parents=True)

        # json and md are bundled as one generation. md may not exist (an older
        # state), so only copy it if present.
        (dest / current.name).write_bytes(current.read_bytes())
        md = taxonomy_md_path()
        if md.exists():
            (dest / md.name).write_bytes(md.read_bytes())
    except OSError:
        # Disk full, no permission, the backup path exists as a file, etc.
        # Instead of showing the marketer a stack trace, report "no backup" and
        # continue parsing.
        return None, counts

    # Clean up old generations. Folder names are timestamps, so lexical order == chronological order.
    try:
        generations = sorted(p for p in backup_root.glob(BACKUP_STAMP_GLOB) if p.is_dir())
    except OSError:
        generations = []
    for old in generations[:-BACKUP_KEEP]:
        for f in old.glob("*"):
            try:
                f.unlink()
            except OSError:
                pass
        try:
            old.rmdir()
        except OSError:
            pass

    return dest, counts


def write_outputs(source, result):
    """Writes the outputs and returns (data, replaced). replaced describes the previous taxonomy that was replaced."""
    ga4_dir().mkdir(parents=True, exist_ok=True)
    backup_path, previous_counts = backup_existing()
    data = {
        "source": source,
        "events": result["events"],
        "common_parameters": result.get("common_parameters", []),
        "user_properties": result.get("user_properties", []),
    }
    taxonomy_json_path().write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    taxonomy_md_path().write_text(
        to_markdown(
            result["events"],
            result.get("user_properties", []),
            result.get("common_parameters", []),
            # If custom definition registration status is available, write the
            # exact query name. If not, say it's unknown.
            registry=_load_registry(),
        ),
        encoding="utf-8",
    )

    replaced = None
    if previous_counts is not None or backup_path is not None:
        replaced = dict(previous_counts or {})
        # backup is the generation folder path. If None, no backup could be made,
        # which must be read as "there is no way to roll back" (a null path must
        # never be presented as a recovery instruction).
        replaced["backup"] = str(backup_path) if backup_path else None
    return data, replaced


# ---- CLI --------------------------------------------------------------------

def _is_sheets_url(s: str) -> bool:
    return s.startswith("http") and "docs.google.com/spreadsheets" in s


def main(argv=None):
    ap = argparse.ArgumentParser(description="Parse an event taxonomy")
    ap.add_argument("source", help="An xlsx/xls/csv file path or a Google Sheets URL")
    ap.add_argument("--map", dest="map_arg", default="",
                    help='Explicit header mapping. Example: --map "Event Name=event_label,Action Key=ga4_name"')
    ap.add_argument("--sheet", dest="sheet_name", default=None,
                    help="The event-taxonomy tab's name among several tabs. Example: --sheet \"GA4\"")
    args = ap.parse_args(argv)
    overrides = parse_map_arg(args.map_arg)
    try:
        if _is_sheets_url(args.source):
            import sheets_reader
            sheets = sheets_reader.fetch_sheets(args.source)
            result = build_from_sheets(sheets, overrides, sheet_name=args.sheet_name)
        else:
            result = parse_file(args.source, overrides, sheet_name=args.sheet_name)
    except Exception as e:  # noqa: BLE001 - convert parse/read errors into a friendly JSON payload
        # If the exception carries its own .hint (sheet not found, --sheet with
        # csv, etc.), use it as the top priority regardless of path (local/URL) —
        # since build_from_sheets is called from both paths, blanket-classifying
        # the URL path with format_api_error would leak even a local validation
        # failure (like a typo'd tab name) into a nonsensical "check your
        # authentication status" hint (an actual bug that occurred).
        hint = getattr(e, "hint", None)
        if hint is not None:
            payload = {"ok": False, "error": str(e), "hint": hint}
        elif isinstance(e, ModuleNotFoundError):
            # Running with the system python3 instead of the venv (xlsx needs
            # openpyxl, a URL needs googleapiclient). Common to both the
            # local/URL paths, so caught before the branches below — falling
            # through to them would give a nonsensical hint like "check whether
            # the file is corrupted" or "check your authentication status".
            payload = format_api_error(e)
        elif _is_sheets_url(args.source):
            # Only the remaining errors without their own hint (API/auth errors, etc.) go to the generic classifier.
            payload = format_api_error(e)
        else:
            # A hint-less error from a local file (a corrupted file, etc.) still
            # gets a minimal next step — never send the marketer away empty-handed.
            payload = {
                "ok": False,
                "error": str(e),
                "hint": "Check that the file isn't corrupted and that its extension is xlsx/xls/csv, then try again.",
            }
        print(json.dumps(payload, ensure_ascii=False))
        sys.exit(1)

    if args.sheet_name is None and len(result["event_sheets"]) > 1:
        print(json.dumps({
            "ok": False,
            "needs_sheet_choice": True,
            "error": "Several tabs look like an event taxonomy.",
            "candidates": result["event_sheets"],
            "hint": 'Re-run with --sheet specifying which tab is the event taxonomy. '
                    'Example: --sheet "GA4"',
        }, ensure_ascii=False))
        sys.exit(1)

    if not result["found_event_sheet"]:
        print(json.dumps({
            "ok": False,
            "needs_mapping": True,
            "error": "Could not automatically recognize the event sheet.",
            "sheets": result["unresolved"],
            "hint": 'Map each column to a canonical field and re-run with --map. '
                    'Example: --map "Event Name=event_label,GA4 Event Name=ga4_name". '
                    'Canonical fields: category,event_label,ga4_name,event_description,'
                    'param_name,param_type,param_description,param_example',
        }, ensure_ascii=False))
        sys.exit(1)

    _data, replaced = write_outputs(
        args.source if _is_sheets_url(args.source) else Path(args.source).name, result
    )
    payload = {
        "ok": True,
        "event_count": len(result["events"]),
        "common_parameter_count": len(result.get("common_parameters", [])),
        "user_property_count": len(result["user_properties"]),
        "json": str(taxonomy_json_path()),
        "md": str(taxonomy_md_path()),
    }
    # If an existing taxonomy was replaced, report the previous counts alongside
    # it — so the skill can immediately notice an accident like 31 events
    # becoming 1 (parsing the wrong file/sheet) and tell the user.
    if replaced is not None:
        payload["replaced"] = replaced
    print(json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    main()
