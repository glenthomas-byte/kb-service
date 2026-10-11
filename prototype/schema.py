"""Base schema from plan §1.2, plus prototype additions (marked) found missing for personal notes."""

ENTITY_TYPES = {
    "person": "an individual human",
    "organization": "a company, employer, school, retailer, client or other formal body",
    "place": "a physical location: venue, city, address, building",
    "event": "a dated happening: meeting, summit, party, race",
    "group": "an informal or internal collective: team, club, league, channel community",
    "document": "a document, dashboard, ticket, notebook or report",
    "table": "a database table or view; name it by its full path e.g. main.revenue.agg_reward_metrics_cpid_v1",
    "column": "a column/field of a table; name it table_name.column_name when the table is known",
    "metric": "a named business measure, e.g. CPID, measured cost, incremental sales",
    "business_rule": "a policy or condition about how something is calculated or done",
    "process": "a pipeline, job, model, workflow or recurring procedure",
    "step": "one stage of a process",
    "unclassified": "anything durable that fits no other type (set attribute suggested_type)",
}

# from -> allowed endpoint types ("*" = any)
LINK_TYPES = {
    "member_of":     (["person", "organization", "group"], ["organization", "group", "event", "place"], "membership or participation, attribute role"),
    "works_at":      (["person"], ["organization"], "employment, attributes role/title"),
    "part_of":       (["*"], ["*"], "containment / hierarchy"),
    "knows":         (["person"], ["person"], "acquaintance, attribute how"),
    "owns":          (["person", "organization"], ["*"], "ownership"),
    "has_column":    (["table"], ["column"], "table contains column"),
    "joins_to":      (["table"], ["table"], "join path, attributes on/cardinality/use_when"),
    "computed_from": (["metric"], ["column", "metric", "table"], "metric derivation, attribute expression"),
    "affects":       (["business_rule"], ["metric", "process", "table", "column"], "rule changes a measure/process, attribute effect"),
    "governs":       (["business_rule"], ["process"], "rule constrains process"),
    "references":    (["business_rule", "document", "process"], ["*"], "mentions/uses, attribute field"),
    "composed_of":   (["process"], ["step"], "process steps, attribute order"),
    "produces":      (["process", "step"], ["document", "table"], "output"),
    "delivered_to":  (["process"], ["organization", "person", "group"], "delivery, attributes gate/schedule"),
    "owned_by":      (["*"], ["person", "organization", "group"], "responsibility / ownership"),
    "defined_by":    (["*"], ["document"], "definition lives in document"),
    "replaced_by":   (["table", "column", "process", "metric", "document"], ["table", "column", "process", "metric", "document"], "superseded by (migration)"),
    # --- prototype additions (personal domain gaps in the plan's base schema) ---
    "related_to":    (["person"], ["person"], "family relation; attribute relation = what the TO person is to the FROM person (me -[related_to relation=sister]-> Claire means Claire is my sister)"),
    "lives_in":      (["person", "group"], ["place"], "residence"),
    "located_in":    (["organization", "place", "event", "group"], ["place"], "location"),
    "attended":      (["person"], ["event"], "attended an event, attribute role"),
}
PROTOTYPE_ADDED_LINKS = {"related_to", "lives_in", "located_in", "attended", "replaced_by"}

SYNONYMS = {
    "company": "organization", "org": "organization", "firm": "organization",
    "meeting": "event", "team": "group", "club": "group",
    "employed_by": "works_at", "belongs_to": "member_of", "met": "knows",
}


def normalize(name: str) -> str:
    n = (name or "").strip().lower().replace(" ", "_")
    return SYNONYMS.get(n, n)


def link_allowed(link_type: str, from_type: str, to_type: str) -> bool:
    spec = LINK_TYPES.get(link_type)
    if not spec:
        return False
    f, t, _ = spec
    return ("*" in f or from_type in f) and ("*" in t or to_type in t)


def render() -> str:
    lines = ["Entity types:"]
    lines += [f"- {k}: {v}" for k, v in ENTITY_TYPES.items()]
    lines.append("\nLink types (from -> to : meaning):")
    for k, (f, t, d) in LINK_TYPES.items():
        lines.append(f"- {k}: {'|'.join(f)} -> {'|'.join(t)} : {d}")
    return "\n".join(lines)
