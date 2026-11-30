"""Phase 4 end-to-end (plan 4.12): a real server and the MCP SDK client — capture → triage → extract → duplicate check
→ stored by exception; claims settled by a second message; undo; propose_facts; rebuild leaves everything equal."""
import anyio

from kb.services import context
from kb.store import nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from kb.store.rebuild import rebuild
from tests.conftest import cs, ent
from tests.e2e.conftest import mcp_session, rest_tool
from tests.e2e.test_phase3 import _snapshot


def E(ref, name, type_="person", **kw):
    return {"ref": ref, "existing_id": None, "type": type_, "name": name, "aliases": [], "attributes": [],
            "possible_same_as": [], "same_as_reason": None, **kw}


def L(f, type_, t, evidence, conf=0.95, **attrs):
    return {"from_ref": f, "type": type_, "to_ref": t, "attributes": [{"key": k, "value": v} for k, v in attrs.items()],
            "valid_from": None, "valid_to": None, "when_text": None, "evidence": evidence, "confidence": conf}


def R(entities=(), links=(), invalidations=()):
    return {"entities": list(entities), "links": list(links), "invalidations": list(invalidations), "events": [],
            "no_facts_reason": None}


async def _note(s, text):
    cap = (await s.call_tool("store", {"kind": "message", "items": [{"text": text, "priority": "high"}]})
           ).structured_content
    cap["source_id"] = cap["items"][0]["source_id"]
    t = cap["tasks"][0]
    sub = (await s.call_tool("submit_task", {"task_id": t["id"], "result": {"items": [{
        "source_id": cap["source_id"], "relevant": True, "kind": "fact", "domain": "family", "mentions": [],
        "priority": "normal", "reason": "x"}]}})).structured_content
    x = sub["follow_up_tasks"][0]
    return cap["source_id"], x, {c["name"]: c["id"] for c in x["input"]["candidates"]}


def snapshot_knowledge(user):
    kp = KnowledgePaths.for_user(user)
    out = {}
    for d in ("entities", "indexes/names"):
        for p in sorted((kp.root / d).rglob("*")):
            if p.is_file():
                out[str(p.relative_to(kp.root))] = p.read_bytes()
    return out


def test_phase4_end_to_end(server):
    url, rest, emb = server
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel", aliases=["Dev"]), "devin": ent("person", "Devin Shah"),
         "league": ent("group", "Tuesday night basketball league")}
    commit(cs(entities_upsert=list(e.values())), embedder=emb)

    async def flow(s):
        out = {}
        # 1. a note → triage → extract (one new person, one close name → duplicate check) → stored by exception
        sid, x, cand = await _note(s, "Dev's son Arjun Patel and Devi from work both joined the Tuesday night "
                                      "basketball league. I think Arjun is 7.")
        r = (await s.call_tool("submit_task", {"task_id": x["id"], "model": "e2e", "result": R(
            [E("n1", "Arjun Patel", aliases=["Arjun"],
               attributes=[{"key": "age", "value": "7", "evidence": "I think Arjun is 7"}]), E("n2", "Devi")],
            [L(cand["Dev Patel"], "related_to", "n1", "Dev's son Arjun Patel", relation="son"),
             L("n1", "member_of", cand["Tuesday night basketball league"], "joined the Tuesday night basketball league"),
             L("n2", "member_of", cand["Tuesday night basketball league"], "Devi from work both joined")])})
             ).structured_content
        out["dedupe"] = r["follow_up_tasks"][0]
        d = out["dedupe"]
        out["confirm_early"] = await s.call_tool("confirm", {"id": (await s.call_tool("pending", {})
                                                                  ).structured_content["proposals"][0]["id"]})
        await s.call_tool("submit_task", {"task_id": d["id"], "result": {"verdicts": [
            {"pair_id": p["pair_id"], "verdict": "unsure", "confidence": 0.6, "reason": "only the name is similar"}
            for p in d["input"]["pairs"]]}})
        out["pending1"] = [*(await s.call_tool("pending", {})).structured_content["proposals"],
                         *(await s.call_tool("unconfirmed", {})).structured_content["proposals"]]
        out["dev"] = (await s.call_tool("get_node", {"id": cand["Dev Patel"]})).structured_content
        out["source"] = (await s.call_tool("get_source", {"id": sid})).structured_content
        # 2. a second message states the hedged detail plainly → the claim settles
        sid2, x2, cand2 = await _note(s, "Arjun Patel turned 7 last week, said Dev.")
        await s.call_tool("submit_task", {"task_id": x2["id"], "result": R([
            {**E(cand2["Arjun Patel"], "Arjun Patel"), "existing_id": cand2["Arjun Patel"],
             "attributes": [{"key": "age", "value": "7", "evidence": "Arjun Patel turned 7"}]}])})
        out["pending2"] = [*(await s.call_tool("pending", {})).structured_content["proposals"],
                         *(await s.call_tool("unconfirmed", {})).structured_content["proposals"]]
        out["arjun"] = (await s.call_tool("get_node", {"id": cand2["Arjun Patel"]})).structured_content
        # 3. undo the second message: the claim waits again
        feed = (await s.call_tool("feed_read", {"since_seq": 0, "limit": 1000})).structured_content["entries"]
        last = [f for f in feed if f["op"] == "proposal.auto_applied"][-1]["proposal_id"]
        out["undo"] = (await s.call_tool("undo_proposal", {"id": last})).structured_content
        out["pending3"] = [*(await s.call_tool("pending", {})).structured_content["proposals"],
                         *(await s.call_tool("unconfirmed", {})).structured_content["proposals"]]
        # 4. propose_facts after a search
        hit = (rest_tool(rest, "search_messages", {"query": "Devi from work"})).structured_content["results"][0]
        out["propose"] = (rest_tool(rest, "propose_facts", {"id": hit["source_id"], "result": R(
            [E("n1", "Devi's team", "group")], [L(cand["Dev Patel"], "member_of", "n1", "Devi from work")])})).structured_content
        return out
    o = anyio.run(mcp_session, url, flow)

    assert o["dedupe"]["kind"] == "dedupe" and o["dedupe"]["input"]["pairs"][0]["known"]["name"] == "Devin Shah"
    assert o["confirm_early"].is_error and "duplicate check" in o["confirm_early"].content[0].text
    kinds1 = sorted((p["kind"], tuple(p["flags"])) for p in o["pending1"])
    assert kinds1 == [("claim", ("claim", "detail")), ("merge", ("merge_candidate",))]   # hedged age; Devi?
    dev_facts = {(l["type"], l["attributes"].get("relation")) for l in o["dev"]["entity"]["links"]}
    assert ("related_to", "son") in dev_facts and "son: Arjun Patel" in o["dev"]["entity"]["summary"]
    assert o["source"]["tier"] == "archive" and {m["how"] for m in o["source"]["mentions"]} >= {"extracted"}
    assert [p["kind"] for p in o["pending2"]] == ["merge"]                                # the claim settled
    assert o["arjun"]["entity"]["free_attributes"]["age"] == "7"
    assert "1 claim(s) wait for you again" in o["undo"]["notes"]
    assert sorted(p["kind"] for p in o["pending3"]) == ["claim", "merge"]
    assert o["propose"]["status"] == "auto_applied" and len(o["propose"]["created_link_ids"]) == 1

    # every step traced over MCP
    kinds = {t["kind"] for t in rest.get("/api/traces", params={"limit": 100}).json()}
    assert {"store", "submit_task", "undo_proposal", "propose_facts", "confirm"} <= kinds

    # rebuild leaves knowledge and content equal
    k_before, c_before = snapshot_knowledge("u1"), _snapshot("u1")
    rebuild("u1", embedder=emb)
    assert snapshot_knowledge("u1") == k_before and _snapshot("u1") == c_before
