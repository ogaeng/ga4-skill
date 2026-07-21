"""[stdlib] Canonical taxonomy fields, alias tables, and header mapping.
Pure logic — no libraries required.

Taxonomy sheets label their columns inconsistently and sometimes omit columns,
so instead of fixed headers we map each column onto a canonical field through
an alias table. Aliases are stored in normalize() form.
"""
import re

# Operational template header for generated and draft CSVs (8 columns).
OPERATIONAL_HEADERS = [
    "Category",
    "Event Label",
    "GA4 Event Name",
    "Description",
    "Parameter Name",
    "Parameter Type",
    "Parameter Description",
    "Example Value",
]

# Values are stored in normalize() form (whitespace and punctuation stripped,
# lowercased). Korean aliases come from real-world taxonomy sheets and MUST be
# kept — removing them breaks parsing for existing Korean users. They are not
# untranslated leftovers.
EVENT_FIELD_ALIASES = {
    "category": ["카테고리", "구분", "category"],
    "event_label": ["이벤트명", "이벤트이름", "이벤트",
                    "eventname", "eventlabel", "event"],
    "ga4_name": ["ga4이벤트명", "수집이벤트명",
                 "ga4eventname", "ga4name"],
    "event_description": ["설명", "이벤트설명",
                          "description", "desc", "eventdescription"],
    "param_name": ["이벤트매개변수명", "매개변수이름", "매개변수명", "이벤트매개변수",
                   # Names used in a parameter-type reference tab. One tab can
                   # carry several name/type pairs side by side, such as
                   # "custom parameter | type | (blank) | default parameter | type".
                   "맞춤매개변수", "기본매개변수", "커스텀매개변수", "공통매개변수",
                   "parametername", "paramname", "parameter", "eventparameter",
                   "customparameter", "defaultparameter"],
    "param_type": ["이벤트매개변수타입", "매개변수타입", "타입",
                   "type", "parametertype", "paramtype"],
    "param_description": ["이벤트매개변수설명", "매개변수설명", "이벤트매개변수값",
                          "parameterdescription", "paramdescription"],
    "param_example": ["이벤트매개변수값예시", "매개변수값예시", "값예시", "예시",
                      "example", "examplevalue", "samplevalue"],
}

USER_PROP_FIELD_ALIASES = {
    "up_name": ["사용자속성명", "속성명", "사용자속성",
                "userproperty", "userpropertyname", "name"],
    "up_type": ["타입", "type"],
    "up_description": ["설명", "description"],
    "up_example": ["값예시", "예시", "example", "examplevalue"],
}


def normalize(s) -> str:
    """Lowercase, then strip whitespace/underscores/hyphens/dots. The baseline used for alias comparison."""
    return re.sub(r"[\s_\-.]+", "", str(s).strip().lower())


def detect_mapping(header_row, aliases):
    """Map a header row onto canonical fields. Returns ({field: col_index}, [unmapped original headers...])."""
    mapping = {}
    unmapped = []
    for idx, h in enumerate(header_row):
        header = "" if h is None else str(h).strip()
        if not header:
            continue
        norm = normalize(header)
        matched = None
        for field, names in aliases.items():
            if field in mapping:
                continue
            if norm in names:
                matched = field
                break
        if matched is not None:
            mapping[matched] = idx
        else:
            unmapped.append(header)
    return mapping, unmapped


# Rule A: headers that get reassigned to the GA4 name column when paired
# with `이벤트`/`Event` (the label). If one of these appears alone, it stays
# event_label as before — this list only applies when there's a pairing.
GA4_NAME_WHEN_PAIRED = ("이벤트명", "이벤트이름", "eventname")
LABEL_PAIR_TRIGGER = ("이벤트", "event")


def apply_event_context_rules(header_row, mapping, unmapped):
    """Apply the context-based reassignment rule for event headers.

    Rule A — if `이벤트`/`Event` and `이벤트명`/`Event Name` both appear in
    the header row, the latter is the GA4 name. If `이벤트명`/`Event Name`
    appears alone, this does nothing (keeps the existing behavior). If
    `ga4_name` is already mapped (an explicit `GA4 이벤트명` column), this
    does not intervene.
    """
    if "ga4_name" in mapping:
        return mapping, unmapped
    norms = {}
    for idx, h in enumerate(header_row):
        head = "" if h is None else str(h).strip()
        if head:
            norms.setdefault(normalize(head), (idx, head))
    trigger = next((t for t in LABEL_PAIR_TRIGGER if t in norms), None)
    if trigger is None:
        return mapping, unmapped
    if mapping.get("event_label") != norms[trigger][0]:
        return mapping, unmapped
    for cand in GA4_NAME_WHEN_PAIRED:
        if cand in norms:
            idx, head = norms[cand]
            mapping["ga4_name"] = idx
            unmapped = [h for h in unmapped if normalize(h) != cand]
            break
    return mapping, unmapped


# Rule B: user-property-only column names → canonical fields.
# up_description's aliases include the generic `설명`, so if an event
# description column sits further left, detect_mapping grabs that one
# first. When a dedicated column exists, it always wins.
USER_PROP_DEDICATED = {
    "사용자속성타입": "up_type",
    "사용자속성값": "up_description",
    "사용자속성설명": "up_description",
    "사용자속성값예시": "up_example",
    "사용자속성예시": "up_example",
}


def apply_user_prop_context_rules(header_row, mapping, unmapped):
    """Apply the context-based reassignment rule for user-property headers.

    Rule B — if a dedicated user-property column exists, it beats the
    generic columns (`설명`, `타입`, `값 예시`). If no dedicated column
    exists, this does nothing (keeps the existing behavior).
    """
    consumed = set()
    for idx, h in enumerate(header_row):
        head = "" if h is None else str(h).strip()
        if not head:
            continue
        norm = normalize(head)
        field = USER_PROP_DEDICATED.get(norm)
        if not field:
            continue
        mapping[field] = idx
        consumed.add(norm)
    if consumed:
        unmapped = [h for h in unmapped if normalize(h) not in consumed]
    return mapping, unmapped


def parse_map_arg(arg: str) -> dict:
    """'header=field,header2=field2' → {normalize(header): field}. For explicit mapping overrides."""
    out = {}
    if not arg:
        return out
    for pair in arg.split(","):
        pair = pair.strip()
        if not pair or "=" not in pair:
            continue
        header, field = pair.split("=", 1)
        out[normalize(header)] = field.strip()
    return out
