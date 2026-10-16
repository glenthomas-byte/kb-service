"""Ingest → triage → extract → proposal → apply/revert. Prototype of plan Phases 3–4."""
import copy
import hashlib
import re

from rapidfuzz import fuzz

import config
import kbtrace
import schema
from llm import load_prompt, render, structured_call
from store import LOCK, Store, new_id, now

# ---------------------------------------------------------------- schemas
KV = {"type": "object", "additionalProperties": False, "required": ["key", "value"],
      "properties": {"key": {"type": "string"}, "value": {"type": "string"}}}
NULL_STR = {"type": ["string", "null"]}

TRIAGE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["relevant", "kind", "domain", "mentions", "reason"],
    "properties": {
        "relevant": {"type": "boolean"},
        "kind": {"type": "string", "enum": ["fact", "rule", "sql", "process", "schedule", "noise"]},
        "domain": {"type": "string"},
        "mentions": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
    },
}

EXTRACT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["entities", "links", "invalidations", "events", "no_facts_reason"],
    "properties": {
        "entities": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["ref", "existing_id", "type", "name", "aliases", "attributes",
                         "possible_same_as", "same_as_reason"],
            "properties": {
                "ref": {"type": "string"},
                "existing_id": NULL_STR,
                "type": {"type": "string", "enum": list(schema.ENTITY_TYPES)},
                "name": {"type": "string"},
                "aliases": {"type": "array", "items": {"type": "string"}},
                "attributes": {"type": "array", "items": KV},
                "possible_same_as": {"type": "array", "items": {"type": "string"}},
                "same_as_reason": NULL_STR,
            }}},
        "links": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["from", "type", "to", "attributes", "valid_from", "valid_to", "evidence", "confidence"],
            "properties": {
                "from": {"type": "string"},
                "type": {"type": "string", "enum": list(schema.LINK_TYPES)},
                "to": {"type": "string"},
                "attributes": {"type": "array", "items": KV},
                "valid_from": NULL_STR, "valid_to": NULL_STR,
                "evidence": {"type": "string"},
                "confidence": {"type": "number"},
            }}},
        "invalidations": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["link_id", "action", "at", "reason", "evidence"],
            "properties": {
                "link_id": {"type": "string"},
                "action": {"type": "string", "enum": ["close", "retract"]},
                "at": NULL_STR, "reason": {"type": "string"}, "evidence": {"type": "string"},
            }}},
        "events": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["occurred_on", "participants", "context", "evidence"],
            "properties": {
                "occurred_on": {"type": "string"},
                "participants": {"type": "array", "items": {"type": "string"}},
                "context": NULL_STR, "evidence": {"type": "string"},
            }}},
        "no_facts_reason": NULL_STR,
    },
}


# ---------------------------------------------------------------- ingest
def ingest(store: Store, text: str, channel: str, domain: str, received_at: str,
           title: str | None = None, origin: str | None = None) -> dict:
    h = hashlib.sha256(text.encode()).hexdigest()
    with LOCK, kbtrace.step("store", "ingest message (dedupe by content hash)", chars=len(text), channel=channel,
                            domain=domain) as st:
        for s in store.d["sources"].values():
            if s["hash"] == h:
                st["output"], st["summary"] = {"source_id": s["id"], "duplicate": True}, f"duplicate of {s['id']}"
                return s
        s = {"id": new_id("src"), "hash": h, "text": text, "channel": channel,
             "domain_truth": domain, "received_at": received_at, "title": title, "origin": origin,
             "tier": "inbox", "classification": None, "proposal_id": None, "error": None}
        store.d["sources"][s["id"]] = s
        store.save()
        st["output"], st["summary"] = {"source_id": s["id"], "duplicate": False, "tier": "inbox"}, f"new {s['id']} → inbox"
    return s


# ---------------------------------------------------------------- candidates
WORD = re.compile(r"[A-Za-z][\w.\-']*")


def candidates(store: Store, text: str) -> list[dict]:
    with kbtrace.step("entity_match", "find candidate entities in text", text=text[:300],
                      method="exact name/alias=100, first-name prefix=85, fuzzy first name=80, vector sim×80 (sim≥0.6)") as st:
        lower = text.lower()
        caps = {w.strip(".'-") for w in WORD.findall(text) if w[0].isupper() and len(w) >= 3}
        scores: dict[str, float] = {}
        why: dict[str, str] = {}
        for e in store.entities():
            if e["id"] == "me":
                continue
            best, reason = 0.0, ""
            for n in [e["name"], *e["aliases"]]:
                nl = n.lower().strip()
                if len(nl) < 3:
                    continue
                if re.search(r"(?<![\w.])" + re.escape(nl) + r"(?![\w])", lower):
                    if best < 100:
                        best, reason = 100, f"exact '{n}'"
                first = nl.split()[0]
                if len(first) >= 3:
                    for t in caps:
                        tl = t.lower()
                        if tl.startswith(first) or first.startswith(tl):
                            if best < 85:
                                best, reason = 85, f"first-name prefix '{t}'~'{first}'"
                        elif fuzz.ratio(tl, first) >= 85:
                            if best < 80:
                                best, reason = 80, f"fuzzy '{t}'~'{first}'"
            if best:
                scores[e["id"]], why[e["id"]] = best, reason
        ignored = []
        for eid, sim in store.vector_search(text[:2000], k=12):
            if sim >= 0.6:
                if sim * 80 > scores.get(eid, 0):
                    why[eid] = f"vector sim {sim:.2f}"
                scores[eid] = max(scores.get(eid, 0), sim * 80)
            else:
                ignored.append(f"{store.entity(eid)['name']} {sim:.2f}")
        if ignored:
            kbtrace.note(f"{len(ignored)} vector hits below 0.6 ignored: {', '.join(ignored)}")
        ranked = sorted(scores, key=lambda i: -scores[i])[: config.MAX_CANDIDATES - 1]
        if len(scores) > len(ranked):
            kbtrace.note(f"{len(scores) - len(ranked)} candidates cut by MAX_CANDIDATES={config.MAX_CANDIDATES}")
        out = [store.entity("me")] + [store.entity(i) for i in ranked]
        st["output"] = [{"id": "me", "name": out[0]["name"], "type": "person", "score": None, "matched_by": "always included"}] + [
            {"id": i, "name": store.entity(i)["name"], "type": store.entity(i)["type"], "score": round(scores[i], 1),
             "matched_by": why[i]} for i in ranked]
        st["summary"] = f"{len(ranked)} candidates + me"
        return out


def _cand_lines(store: Store, cands: list[dict]) -> str:
    lines = []
    for e in cands:
        attrs = "; ".join(f"{k}={v}" for k, v in list(e["attributes"].items())[:6])
        lines.append(f"{e['id']} | {e['type']} | {e['name']} | aliases: {', '.join(e['aliases']) or '-'}"
                     + (f" | {attrs}" if attrs else ""))
    return "\n".join(lines) or "(none yet)"


def _existing_links(store: Store, cands: list[dict]) -> list[dict]:
    seen, out = set(), []
    for e in cands[1:] + cands[:1]:  # "me" last: it touches everything
        for l in store.links_of(e["id"]):
            if l["id"] not in seen:
                seen.add(l["id"])
                out.append(l)
    return out[: config.MAX_EXISTING_LINKS]


# ---------------------------------------------------------------- triage
def triage(store: Store, sid: str) -> dict:
    with kbtrace.step("pipeline", "triage: is this worth remembering?", source_id=sid) as st:
        out = _triage(store, sid)
        st["output"] = {k: out[k] for k in ("relevant", "kind", "domain", "mentions", "stripped_mentions", "reason")}
        st["output"]["tier"] = store.d["sources"][sid]["tier"]
        st["summary"] = f"{out['kind']} → {st['output']['tier']}"
        return out


def _triage(store: Store, sid: str) -> dict:
    s = store.d["sources"][sid]
    cands = candidates(store, s["text"])
    body, meta = load_prompt("triage")
    prompt = render(body, me_name=config.ME_NAME, candidates=_cand_lines(store, cands),
                    channel=s["channel"], received_at=s["received_at"], text=s["text"][:12000])
    out, m = structured_call("triage", prompt, "classification", TRIAGE_SCHEMA, meta, {"source_id": sid})
    allowed = {c["id"] for c in cands}
    stripped = [x for x in out["mentions"] if x not in allowed]
    out["mentions"] = [x for x in out["mentions"] if x in allowed]
    out.update({"stripped_mentions": stripped, "model": m["model"], "prompt_version": m["prompt_version"]})
    with LOCK:
        s["classification"] = out
        s["tier"] = "staged" if out["relevant"] and out["kind"] != "noise" else "archive_noise"
        store.save()
    return out


# ---------------------------------------------------------------- extract
def _kv(items) -> dict:
    return {schema.normalize(i["key"]): i["value"] for i in items if i.get("key")}


def extract(store: Store, sid: str) -> dict:
    with kbtrace.step("pipeline", "extract facts", source_id=sid) as st:
        p = _extract(store, sid)
        if kbtrace.current():
            with LOCK:
                p["trace_id"] = kbtrace.current().id
                store.save()
        st["output"] = {"proposal_id": p["id"], "status": p["status"], "flags": p["flags"],
                        "would_auto_confirm": p["would_auto_confirm"], "needs_review_b": p["needs_review_b"]}
        st["summary"] = f"{p['id']} · {len(p['entities'])} things, {len(p['links'])} facts, {len(p['invalidations'])} changes · {p['status']}"
        kbtrace.set_result(proposal_id=p["id"], source_id=sid)
        return p


def _extract(store: Store, sid: str) -> dict:
    s = store.d["sources"][sid]
    cands = candidates(store, s["text"])
    with kbtrace.step("graph", "existing facts about candidates (shown to the model)",
                      candidates=len(cands), limit=config.MAX_EXISTING_LINKS) as st:
        existing = _existing_links(store, cands)
        st["output"] = [{"id": l["id"], "fact": store.link_line(l)} for l in existing]
        st["summary"] = f"{len(existing)} links"
    body, meta = load_prompt("extract")
    prompt = render(
        body, me_name=config.ME_NAME, schema=schema.render(),
        candidates=_cand_lines(store, cands),
        existing_links="\n".join(store.link_line(l) for l in existing) or "(none)",
        channel=s["channel"], received_at=s["received_at"], reference_date=s["received_at"][:10],
        text=s["text"][:16000])
    out, m = structured_call("extract", prompt, "extraction", EXTRACT_SCHEMA, meta, {"source_id": sid})
    with kbtrace.step("pipeline", "resolve & validate (code checks on the model output)") as st:
        p = build_proposal(store, s, out, {l["id"] for l in existing})
        st["output"] = {"entities": [{"ref": e["ref"], "name": e["name"], "type": e["type"], "decision": e["decision"],
                                      "existing_id": e["existing_id"], "possible_same_as": e["possible_same_as"]}
                                     for e in p["entities"]],
                        "links": [{"from": l["from"], "type": l["type"], "to": l["to"], "confidence": l["confidence"],
                                   "valid_from": l["valid_from"], "valid_to": l["valid_to"]} for l in p["links"]],
                        "invalidations": p["invalidations"], "dropped": p["dropped"], "warnings": p["warnings"],
                        "flags": p["flags"], "would_auto_confirm": p["would_auto_confirm"],
                        "needs_review_b": p["needs_review_b"]}
        st["summary"] = f"flags: {', '.join(p['flags']) or 'none'} · dropped {len(p['dropped'])}"
    p.update({"model": m["model"], "prompt_version": m["prompt_version"], "tokens": m["tokens"]})
    with LOCK:
        store.d["proposals"][p["id"]] = p
        s["proposal_id"] = p["id"]
        if config.MODE == "auto" and p["has_content"]:
            kbtrace.note("mode=auto: applying immediately")
            apply(store, p)
            p["status"] = "applied"
        elif not p["has_content"]:
            p["status"] = "empty"
        s["tier"] = "archive"
        store.save()
    return p


def build_proposal(store: Store, s: dict, out: dict, shown_link_ids: set) -> dict:
    warnings, dropped = [], []
    refmap: dict[str, str] = {"me": "me"}
    ents = []
    for e in out["entities"]:
        typ = schema.normalize(e["type"])
        if typ not in schema.ENTITY_TYPES:
            typ = "unclassified"
        ex = e["existing_id"]
        known = store.entity(ex) if ex else None
        if known:
            refmap[e["ref"]] = known["id"]
            refmap[ex] = known["id"]
            ents.append({"ref": e["ref"], "existing_id": known["id"], "decision": "match", "type": known["type"],
                         "name": e["name"], "aliases": e["aliases"], "attributes": _kv(e["attributes"]),
                         "possible_same_as": [], "same_as_reason": None})
            continue
        if ex:
            warnings.append(f"unknown existing_id {ex} for '{e['name']}' — treated as new")
        possible = [i for i in e["possible_same_as"] if store.entity(i)]
        nl = e["name"].strip().lower()
        for x in store.entities():  # code-level safety net: same name+type but model said new
            if x["type"] == typ and x["id"] not in possible and (
                    nl == x["name"].lower() or nl in [a.lower() for a in x["aliases"]]):
                possible.append(x["id"])
        refmap[e["ref"]] = "new:" + e["ref"]
        ents.append({"ref": e["ref"], "existing_id": None,
                     "decision": "merge_candidate" if possible else "new", "type": typ,
                     "name": e["name"].strip(), "aliases": e["aliases"], "attributes": _kv(e["attributes"]),
                     "possible_same_as": possible, "same_as_reason": e["same_as_reason"]})

    def resolve(ref):
        if ref in refmap:
            return refmap[ref]
        known = store.entity(ref)
        return known["id"] if known else None

    def etype(r):
        if r.startswith("new:"):
            return next(x["type"] for x in ents if x["ref"] == r[4:])
        return store.entity(r)["type"]

    links = []
    for l in out["links"]:
        f, t = resolve(l["from"]), resolve(l["to"])
        ltype = schema.normalize(l["type"])
        if not f or not t:
            dropped.append({**l, "why": "unresolved ref"})
            continue
        if ltype not in schema.LINK_TYPES:
            dropped.append({**l, "why": f"unknown link type {ltype}"})
            continue
        ft, tt = etype(f), etype(t)
        if not schema.link_allowed(ltype, ft, tt):
            if schema.link_allowed(ltype, tt, ft):
                f, t, ft, tt = t, f, tt, ft
            else:
                dropped.append({**l, "why": f"{ltype} not allowed {ft}->{tt}"})
                continue
        links.append({"from": f, "type": ltype, "to": t, "attributes": _kv(l["attributes"]),
                      "valid_from": l["valid_from"], "valid_to": l["valid_to"],
                      "evidence": l["evidence"][:300], "confidence": max(0.0, min(1.0, float(l["confidence"])))})

    invs = []
    for i in out["invalidations"]:
        if i["link_id"] not in shown_link_ids or i["link_id"] not in store.d["links"]:
            dropped.append({**i, "why": "invalidation of unknown/unshown link"})
            continue
        invs.append({**i, "at": i["at"] or s["received_at"][:10]})

    events = []
    for ev in out["events"]:
        parts = [r for r in (resolve(x) for x in ev["participants"]) if r]
        events.append({"kind": "encounter", "occurred_on": ev["occurred_on"], "participants": parts,
                       "context": resolve(ev["context"]) if ev["context"] else None, "evidence": ev["evidence"][:300]})

    # code-level rule: new entities that no link or event uses are dropped (prompt rule alone is not followed)
    used = {r for l in links for r in (l["from"], l["to"])} | {
        r for ev in events for r in [*ev["participants"], ev["context"]] if r}
    kept = []
    for e in ents:
        if e["existing_id"] is None and "new:" + e["ref"] not in used:
            dropped.append({"entity": e["name"], "type": e["type"], "why": "unused new entity"})
        else:
            kept.append(e)
    ents = kept

    flags = set()
    if any(e["decision"] in ("new", "merge_candidate") for e in ents):
        flags.add("new_entity")
    if any(e["decision"] == "merge_candidate" for e in ents):
        flags.add("merge_candidate")
    if any(i["action"] == "close" for i in invs):
        flags.add("invalidation")
    if any(i["action"] == "retract" for i in invs):
        flags.add("retraction")
    if any(l["confidence"] < config.AUTO_CONFIRM_MIN_LINK_CONFIDENCE for l in links):
        flags.add("low_confidence")
    if any(l["confidence"] < config.REVIEW_B_MIN_CONFIDENCE for l in links):
        flags.add("very_low_confidence")
    if any(d.get("why") != "unused new entity" for d in dropped):
        flags.add("dropped_items")
    if any(e["type"] == "unclassified" and e["decision"] != "match" for e in ents):
        flags.add("new_entity_type")  # D-015: a new type needs approval; the entity is stored as unclassified meanwhile
    attr_updates = any(e["attributes"] for e in ents if e["existing_id"])
    has_content = bool(links or invs or events or attr_updates or any(e["decision"] != "match" for e in ents))
    would_auto = has_content and not (flags & {"new_entity", "merge_candidate", "invalidation", "retraction",
                                               "low_confidence", "dropped_items"})
    from_user = s["channel"] in ("chat", "api", "voice")
    needs_review_b = bool(flags & {"merge_candidate", "retraction", "very_low_confidence", "new_entity_type"}) or (
        "invalidation" in flags and not from_user)
    return {"id": new_id("prop"), "kind": "extraction", "source_id": s["id"], "created_at": now(),
            "status": "open", "entities": ents, "links": links, "invalidations": invs, "events": events,
            "dropped": dropped, "warnings": warnings, "flags": sorted(flags), "has_content": has_content,
            "would_auto_confirm": would_auto, "needs_review_b": needs_review_b,
            "no_facts_reason": out.get("no_facts_reason"), "decision": None, "applied": None}


# ---------------------------------------------------------------- apply / revert
def apply(store: Store, p: dict) -> None:
    with kbtrace.step("store", "apply proposal (write entities, links, encounters)", proposal_id=p["id"]) as st:
        _apply(store, p)
        a = p["applied"]
        st["output"] = {"created_entities": [{"id": i, "name": store.d["entities"][i]["name"]} for i in a["created_entities"]],
                        "updated_entities": list(a["before_entities"]),
                        "created_links": [{"id": i, "fact": store.link_line(store.d["links"][i])} for i in a["created_links"]],
                        "changed_links": list(a["before_links"]), "events": a["events"],
                        "identity_links": a["identity_links"], "duplicates_merged": a["duplicates"]}
        st["summary"] = (f"+{len(a['created_entities'])} entities, +{len(a['created_links'])} links, "
                         f"{len(a['before_links'])} links changed, +{a['events']} encounters")


def _apply(store: Store, p: dict) -> None:
    with LOCK:
        applied = {"created_entities": [], "created_links": [], "before_entities": {}, "before_links": {},
                   "identity_links": 0, "events": 0, "duplicates": 0, "attribute_conflicts": []}
        idmap = {}
        for pe in p["entities"]:
            if pe["existing_id"]:
                ent = store.entity(pe["existing_id"])
                applied["before_entities"].setdefault(ent["id"], copy.deepcopy(ent))
                if pe["name"] and pe["name"].lower() != ent["name"].lower() and pe["name"] not in ent["aliases"] \
                        and len(pe["name"]) > len(ent["name"]) and ent["name"].lower() in pe["name"].lower():
                    ent["aliases"].append(ent["name"])  # e.g. "Lena" -> "Lena Park": promote full name
                    ent["name"] = pe["name"]
                elif pe["name"] and pe["name"].lower() != ent["name"].lower() and pe["name"] not in ent["aliases"]:
                    ent["aliases"].append(pe["name"])
                for a in pe["aliases"]:
                    if a not in ent["aliases"] and a.lower() != ent["name"].lower():
                        ent["aliases"].append(a)
                for k, v in pe["attributes"].items():
                    old = ent["attributes"].get(k)
                    if old is not None and str(old).lower() != str(v).lower():
                        applied["attribute_conflicts"].append({"entity": ent["id"], "key": k, "old": old, "new": v})
                        ent.setdefault("attribute_history", []).append(
                            {"key": k, "value": old, "replaced_at": now(), "by": p["id"]})
                    ent["attributes"][k] = v
                ent["sources"].append(p["source_id"])
                ent["updated_at"] = now()
                idmap["new:" + pe["ref"]] = ent["id"]
            else:
                ent = store._make_entity(pe["type"], pe["name"], list(pe["aliases"]), dict(pe["attributes"]))
                if pe["type"] == "table" and "." in pe["name"]:
                    short = pe["name"].split(".")[-1]
                    if short not in ent["aliases"]:
                        ent["aliases"].append(short)
                ent["sources"].append(p["source_id"])
                store.d["entities"][ent["id"]] = ent
                applied["created_entities"].append(ent["id"])
                idmap["new:" + pe["ref"]] = ent["id"]
                for other in pe["possible_same_as"]:
                    store.d["identity_links"].append({"id": new_id("idl"), "a": ent["id"], "b": other,
                                                      "status": "suspected", "reason": pe["same_as_reason"],
                                                      "proposal_id": p["id"], "created_at": now()})
                    applied["identity_links"] += 1

        def rid(r):
            return idmap.get(r, r)

        for pl in p["links"]:
            f, t = rid(pl["from"]), rid(pl["to"])
            dup = next((l for l in store.links_of(f) if l["to_id"] == t and l["from_id"] == f
                        and l["type"] == pl["type"] and l["attributes"] == pl["attributes"]
                        and l.get("valid_from") == pl["valid_from"]), None)
            if dup:
                applied["before_links"].setdefault(dup["id"], copy.deepcopy(dup))
                dup.setdefault("also_sources", []).append(p["source_id"])
                applied["duplicates"] += 1
                continue
            l = {"id": new_id("lnk"), "from_id": f, "type": pl["type"], "to_id": t, "attributes": pl["attributes"],
                 "valid_from": pl["valid_from"], "valid_to": pl["valid_to"], "recorded_at": now(),
                 "expired_at": None, "status": "active", "source_id": p["source_id"], "proposal_id": p["id"],
                 "evidence": pl["evidence"], "confidence": pl["confidence"]}
            store.d["links"][l["id"]] = l
            applied["created_links"].append(l["id"])

        for inv in p["invalidations"]:
            l = store.d["links"][inv["link_id"]]
            applied["before_links"].setdefault(l["id"], copy.deepcopy(l))
            if inv["action"] == "close":
                l["valid_to"] = inv["at"]
            else:
                l["status"] = "retracted"
                l["expired_at"] = now()
            l.setdefault("invalidated_by", []).append({"proposal_id": p["id"], "action": inv["action"],
                                                       "reason": inv["reason"]})

        for ev in p["events"]:
            store.d["events"].append({"id": new_id("evt"), **ev, "participants": [rid(x) for x in ev["participants"]],
                                      "context": rid(ev["context"]) if ev["context"] else None,
                                      "source_id": p["source_id"], "proposal_id": p["id"]})
            applied["events"] += 1

        p["applied"] = applied
        if applied["attribute_conflicts"] and "attribute_conflict" not in p["flags"]:
            p["flags"].append("attribute_conflict")
        store.save()
    touched = set(applied["created_entities"]) | set(applied["before_entities"]) | {
        x for lid in applied["created_links"] for x in (store.d["links"][lid]["from_id"], store.d["links"][lid]["to_id"])}
    store.refresh_vectors(list(touched))


def revert(store: Store, p: dict) -> None:
    a = p.get("applied")
    if not a:
        return
    with LOCK:
        for lid in a["created_links"]:
            store.d["links"].pop(lid, None)
        for lid, before in a["before_links"].items():
            store.d["links"][lid] = before
        for eid in a["created_entities"]:
            store.d["entities"].pop(eid, None)
        for eid, before in a["before_entities"].items():
            store.d["entities"][eid] = before
        store.d["identity_links"] = [x for x in store.d["identity_links"] if x["proposal_id"] != p["id"]]
        store.d["events"] = [x for x in store.d["events"] if x.get("proposal_id") != p["id"]]
        p["applied"] = None
        store.save()
    store.refresh_vectors(list(a["before_entities"]))


# ---------------------------------------------------------------- decisions
def accept(store: Store, pid: str, note: str | None = None) -> dict:
    p = store.d["proposals"][pid]
    if p["status"] == "open":
        apply(store, p)
    p.update(status="confirmed", decision="accept", decided_at=now(), decision_note=note)
    store.save()
    return p


def reject(store: Store, pid: str, reason: str | None = None) -> dict:
    p = store.d["proposals"][pid]
    revert(store, p)
    p.update(status="rejected", decision="reject", decided_at=now(), decision_note=reason)
    store.save()
    return p


def edit(store: Store, pid: str, drop_links: list[int], drop_entities: list[str],
         drop_invalidations: list[int], note: str | None = None) -> dict:
    """Accept with removals: revert, drop the listed items, re-apply."""
    p = store.d["proposals"][pid]
    revert(store, p)
    drop_refs = {"new:" + r for r in drop_entities}
    p["edited_out"] = {"links": [p["links"][i] for i in drop_links if i < len(p["links"])],
                       "entities": [e for e in p["entities"] if e["ref"] in drop_entities],
                       "invalidations": [p["invalidations"][i] for i in drop_invalidations if i < len(p["invalidations"])]}
    p["links"] = [l for i, l in enumerate(p["links"]) if i not in drop_links
                  and l["from"] not in drop_refs and l["to"] not in drop_refs]
    p["entities"] = [e for e in p["entities"] if e["ref"] not in drop_entities]
    p["invalidations"] = [x for i, x in enumerate(p["invalidations"]) if i not in drop_invalidations]
    apply(store, p)
    p.update(status="confirmed", decision="edit", decided_at=now(), decision_note=note)
    store.save()
    return p


def merge(store: Store, keep_id: str, drop_id: str, reason: str | None = None) -> dict:
    with LOCK:
        keep, drop = store.d["entities"][keep_id], store.d["entities"][drop_id]
        moved = 0
        for l in store.d["links"].values():
            if drop_id in (l["from_id"], l["to_id"]):
                l["from_id"] = keep_id if l["from_id"] == drop_id else l["from_id"]
                l["to_id"] = keep_id if l["to_id"] == drop_id else l["to_id"]
                moved += 1
        for ev in store.d["events"]:
            ev["participants"] = [keep_id if x == drop_id else x for x in ev["participants"]]
            if ev.get("context") == drop_id:
                ev["context"] = keep_id
        for a in [drop["name"], *drop["aliases"]]:
            if a not in keep["aliases"] and a.lower() != keep["name"].lower():
                keep["aliases"].append(a)
        for k, v in drop["attributes"].items():
            keep["attributes"].setdefault(k, v)
        keep["sources"] += drop["sources"]
        drop.update(tombstone=True, merged_into=keep_id, updated_at=now())
        for x in store.d["identity_links"]:
            if {x["a"], x["b"]} == {keep_id, drop_id}:
                x["status"] = "confirmed"
        store.d.setdefault("merges", []).append({"keep": keep_id, "drop": drop_id, "reason": reason, "at": now()})
        store.save()
    store.refresh_vectors([keep_id])
    return {"kept": keep_id, "dropped": drop_id, "moved_links": moved}


def process(store: Store, sid: str) -> dict:
    s = store.d["sources"][sid]
    try:
        c = triage(store, sid)
        if s["tier"] == "archive_noise":
            return {"source_id": sid, "triage": c, "proposal": None}
        p = extract(store, sid)
        return {"source_id": sid, "triage": c, "proposal": p}
    except Exception as e:  # leave the source where it is; record the failure (plan §4.9)
        with LOCK:
            s["error"] = f"{type(e).__name__}: {e}"[:500]
            store.save()
        raise
