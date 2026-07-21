"""[stdlib] Reverse-engineers a draft taxonomy CSV from what's actually collected (collected_events.json).
Pure logic — no API access. The draft is written to a separate CSV and does not overwrite taxonomy.json.
"""
import argparse
import csv
import json
import sys

from ga4_common import collected_events_path, ga4_dir
from taxonomy_schema import OPERATIONAL_HEADERS

# Built-in dictionary of standard descriptions for GA4's automatically collected /
# enhanced measurement events.
AUTO_EVENTS = {
    "first_visit": "When a user visits for the first time",
    "session_start": "When a session starts",
    "page_view": "When a page is viewed",
    "scroll": "When the user scrolls to the bottom of the page (90%)",
    "user_engagement": "When the page is active in the foreground",
    "form_start": "When a user first interacts with a form",
    "form_submit": "When a form is submitted",
    "click": "When a link leading off-site is clicked",
    "view_search_results": "When an on-site search is performed",
    "video_start": "When video playback starts",
    "video_progress": "When video playback reaches a progress checkpoint",
    "video_complete": "When video playback finishes",
    "file_download": "When a file is downloaded",
}


def build_draft_rows(collected):
    # The 8-column operational template: Category, Event Label, GA4 Event Name, Description,
    #                                    Parameter Name, Parameter Type, Parameter Description, Example Value
    rows = [list(OPERATIONAL_HEADERS)]
    for ev in collected:
        if not isinstance(ev, dict):
            continue
        name = ev.get("name", "")
        if not name:
            continue
        if name in AUTO_EVENTS:
            category, desc = "Auto-collected", AUTO_EVENTS[name]
        else:
            category, desc = "(Uncategorized)", ""
        # What's actually collected only has the collection key, so both the event label and
        # GA4 event name are filled with name (the marketer fills in the label later).
        rows.append([category, name, name, desc, "", "", "", ""])
    return rows


def draft_path():
    return ga4_dir() / "taxonomy_draft.csv"


def write_draft():
    cp = collected_events_path()
    if not cp.exists():
        return {
            "ok": False,
            "error": "The collected-events cache (collected_events.json) is missing.",
            "hint": "Fetch what's actually collected first with ga4_events.py list.",
        }
    try:
        data = json.loads(cp.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return {
            "ok": False,
            "error": f"The collected-events cache is corrupted: {e}",
            "hint": "Regenerate the file with ga4_events.py list.",
        }
    if not isinstance(data, dict):
        return {
            "ok": False,
            "error": "The collected-events cache has an invalid structure (the top level isn't an object).",
            "hint": "Regenerate the file with ga4_events.py list.",
        }
    collected = data.get("events", [])
    rows = build_draft_rows(collected)
    ga4_dir().mkdir(parents=True, exist_ok=True)
    with open(draft_path(), "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)
    return {"ok": True, "event_count": len(rows) - 1, "saved_to": str(draft_path())}


def main(argv=None):
    # Takes no arguments, but still parses them. Without this, `--help` would
    # **run** instead of showing help, overwriting taxonomy_draft.csv — a file
    # must not be destroyed just from browsing the CLI.
    argparse.ArgumentParser(
        description="Reverse-engineer a draft taxonomy CSV from what's actually collected (collected_events.json) (no arguments)"
    ).parse_args(argv)
    result = write_draft()
    print(json.dumps(result, ensure_ascii=False))
    if not result.get("ok"):
        sys.exit(1)


if __name__ == "__main__":
    main()
