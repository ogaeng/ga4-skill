# Event Taxonomy Write-up & Upload Guide

`{SKILLS_DIR}` = the directory these ga skills are installed in (the parent of this skill's
directory; `.claude/skills` in a Claude Code project). Substitute the actual path.

## 1. Format
The taxonomy can be provided as a **Google Sheets URL**, **Excel (xlsx)**, or **CSV
(UTF-8)**. The operational template (`assets/taxonomy_template.xlsx`) has two sheets.

**Event sheet (recommended 8 columns):**
| Column | Meaning |
|---|---|
| Category | Event grouping |
| Event Label | Business-facing name (e.g. Button Click) |
| GA4 Event Name | The actual collection key (e.g. button_click) — the basis for live-data reconciliation |
| Description | When the event fires |
| Parameter Name | The parameter (e.g. button_name) |
| Parameter Type | string/int/etc. |
| Parameter Description | What the parameter means |
| Example Value | A sample value |

**User property sheet (optional):** User Property Name / Type / Description / Example Value.

## 2. Label flexibility
Recognized even if column names differ slightly (e.g. "Event Name" vs. "Event Label") or
the type column is missing.
If auto-recognition is ambiguous, the skill checks the column mapping with you and
reprocesses.

## 3. Write-up rules
- If an event has multiple parameters, add one row per parameter.
- An additional parameter row is attached to the previous event if its name columns
  (Event Label, GA4 Event Name) are left blank.
- Save CSV as UTF-8. CSV is a single sheet, so provide user properties via xlsx/Sheets
  instead.

## 4. Upload (parse)
```bash
# Google Sheets URL (the sheet must be shared with the logged-in account)
.ga4/venv/bin/python {SKILLS_DIR}/ga-taxonomy/scripts/parse_taxonomy.py "https://docs.google.com/spreadsheets/d/<ID>/edit"
# Local file (csv = system python3, xlsx = venv)
.ga4/venv/bin/python {SKILLS_DIR}/ga-taxonomy/scripts/parse_taxonomy.py <file-path>
```
On success, creates `.ga4/taxonomy.json`/`taxonomy.md`. If Google Sheets access fails with
a permission error, re-login via ga-auth (granting spreadsheet permission).

## 5. Reconcile against live data / draft one back
```bash
.ga4/venv/bin/python {SKILLS_DIR}/ga-taxonomy/scripts/ga4_events.py list --days 30
python3 {SKILLS_DIR}/ga-taxonomy/scripts/taxonomy_diff.py     # taxonomy (GA4 event name) <-> live data
python3 {SKILLS_DIR}/ga-taxonomy/scripts/taxonomy_draft.py    # live data -> draft CSV (8 columns)
```
