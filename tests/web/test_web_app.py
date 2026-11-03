"""Phase 11 browser tests (plan 11.6, D-037 item 5): the built web app against a real server on a small memory.
Run on demand: `pytest -m web` (needs `kb web build` and `playwright install chromium`)."""
import json
import threading
import time
import urllib.request

import pytest

from kb.config import ROOT
from kb.extract import review_split
from kb.ids import uuid7
from kb.ingest.raw import RawItem
from kb.schema.models import Proposal, ProposedEntity, ProposedLink, Resolution
from kb.services.ingest import ingest
from kb.store.commit import commit
from tests.conftest import NOW, cs, ent, link
from tests.unit.api.test_mcp import _free_port

pytestmark = pytest.mark.web
sync_api = pytest.importorskip("playwright.sync_api")
if not (ROOT / "web" / "dist" / "index.html").exists():
    pytest.skip("the web app is not built: kb web build", allow_module_level=True)


def _store(user, source, entities, links=()):
    p = Proposal(id=uuid7(), kind="extraction", source_ids=[source], created_at=NOW, entities=entities, links=list(links))
    review_split.store(user, p)


def _match(e):
    return ProposedEntity(ref=e.id, type=e.type, name=e.name, resolution=Resolution(decision="match", matched_id=e.id))


@pytest.fixture
def site(api, user, emb):
    """A small memory — a possible duplicate, a thread with two unconfirmed claims, a recorded answer — and the
    real app serving the built web pages on a free port."""
    e = {"dev": ent("person", "Dev Patel", aliases=["Dev"]), "theo": ent("person", "Theo Brooks"),
         "acme": ent("organization", "Acme"), "league": ent("group", "Tuesday league")}
    commit(cs(user, entities_upsert=list(e.values()),
              links_upsert=[link(e["dev"], "works_at", e["acme"]), link(e["theo"], "member_of", e["league"])]),
           embedder=emb)
    t1, t2, note = ingest(user, [
        RawItem(channel="slack", context_ref="C1/1", text="@Ana: I think Dev joined the Tuesday league"),
        RawItem(channel="slack", context_ref="C1/1", text="@Bo: Theo probably works at Acme now"),
        RawItem(text="Theo, who we also call Dev Patel at the club")]).items
    claim = lambda f, t, q, s: _store(user, s, [_match(e[f]), _match(e[t])], [ProposedLink(
        from_ref=e[f].id, type={"league": "member_of", "acme": "works_at"}[t], to_ref=e[t].id, evidence=q,
        confidence=0.6, claim=True)])
    claim("dev", "league", "I think Dev joined", t1.source_id)
    claim("theo", "acme", "Theo probably works at Acme", t2.source_id)
    theo = _match(e["theo"])
    theo.aliases = ["Dev Patel"]                                  # another entry's name: a possible duplicate
    _store(user, note.source_id, [theo])
    plan = {"question": "Where does Dev work?", "mentions": [{"text": "Dev Patel", "type": "person", "role": "subject"}],
            "ask": {"relation": "works_at", "what": "his employer"}, "constraints": {"status": "current"},
            "answer_shape": "value"}
    m = api.post("/api/retrieve", json={"plan": plan}).json()
    fact = next(f for f in m["facts"] if f["type"] == "works_at")
    answer = api.post("/api/answers", json={"material_id": m["material_id"], "answer": "Acme.", "cited": [fact["id"]],
                                            "confidence": 0.9}).json()["answer_id"]

    import uvicorn
    from kb.api.app import create_app
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield {"url": f"http://127.0.0.1:{port}", "e": e, "answer": answer, "api": api}
    srv.should_exit = True
    th.join(5)


@pytest.fixture
def page(site):
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        pg = browser.new_page(viewport={"width": 1300, "height": 900})
        pg.errors = []
        pg.on("pageerror", lambda err: pg.errors.append(str(err)))
        pg.on("console", lambda msg: pg.errors.append(msg.text) if msg.type == "error" else None)
        pg.on("response", lambda r: pg.errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)
        yield pg
        browser.close()


def _toast(pg, text):
    pg.wait_for_selector(f"[data-sonner-toast]:has-text('{text}')", timeout=8000)


def _get(site, path):
    with urllib.request.urlopen(site["url"] + path) as r:
        return json.loads(r.read())


def test_clear_what_waits(site, page):
    pg = page
    pg.goto(site["url"] + "/#/review")
    pg.wait_for_selector("[data-testid=review-items] a")
    assert pg.inner_text("[data-testid=nav-review]").split()[-1] == "3"             # 1 item + 2 claims
    pg.locator("[data-testid=review-items] a").first.click()
    pg.click("[data-testid=not-same]")
    _toast(pg, "Kept apart")
    pg.wait_for_selector("text=Nothing waiting.")
    pg.locator("[data-testid=claim-groups] a").first.click()
    pg.wait_for_selector("[data-testid=claim-confirm]")
    assert pg.locator("[data-testid=claim-confirm]").count() == 2                     # the thread's two claims
    pg.click("[data-testid=confirm-all]")
    _toast(pg, "Confirmed 2")
    pg.wait_for_selector("text=No unconfirmed claims.")
    o = _get(site, "/api/overview")
    assert o["waiting"]["total"] == 0 and o["unconfirmed_claims"] == 0
    assert pg.errors == []


def test_withdraw_a_fact_and_undo_it(site, page):
    pg, dev = page, site["e"]["dev"]
    pg.goto(site["url"] + f"/#/entry/{dev.id}")
    pg.wait_for_selector("[data-testid=facts-current]")
    pg.locator("[data-testid=fact]", has_text="Acme").get_by_test_id("fact-never").click()
    _toast(pg, "was never true")
    pg.wait_for_selector("[data-testid=facts-withdrawn] >> text=Acme")
    job = lambda: next(l for l in _get(site, f"/api/nodes/{dev.id}?include_closed_links=true")["entity"]["links"]
                       if l["type"] == "works_at")
    assert job()["status"] == "retracted"
    pg.locator("[data-sonner-toast] button", has_text="Undo").first.click()
    _toast(pg, "Undone")
    pg.wait_for_selector("[data-testid=facts-current] >> text=Acme")
    assert job()["status"] == "confirmed"
    assert pg.errors == []


def test_follow_a_citation_and_see_requests_live(site, page):
    pg = page
    pg.goto(site["url"] + f"/#/answer/{site['answer']}")
    pg.wait_for_selector("[data-testid=citations] li")
    assert "Dev Patel works_at Acme" in pg.inner_text("[data-testid=citations]")
    pg.wait_for_function("() => document.body.innerText.split('open on its own').length === 3")   # its two requests
    pg.locator("[data-testid=citations] a", has_text="fix on its entry").first.click()
    pg.wait_for_selector("[data-testid=entry-name]")
    assert pg.inner_text("[data-testid=entry-name]") in ("Dev Patel", "Acme")
    pg.goto(site["url"] + "/#/activity")
    pg.wait_for_selector("[data-testid=ws]:has-text('live')")
    pg.wait_for_selector("[data-testid=trace-list] li")
    _get(site, "/api/find?name=Theo")                             # a request from elsewhere appears at once
    pg.wait_for_selector("[data-testid=trace-list] li:first-child >> text=find", timeout=5000)
    assert pg.errors == []


def test_every_page_loads_without_errors(site, page):
    pg = page
    for path, ready in [("review", "[data-testid=review-items]"), ("memory", "[data-testid=node-list]"),
                        ("timeline", "main"), ("messages", "[data-testid=note]"), ("answers", "[data-testid=answer-list]"),
                        ("activity", "[data-testid=trace-list]"), ("status", "[data-testid=count-facts]")]:
        pg.goto(site["url"] + f"/#/{path}")
        pg.wait_for_selector(ready)
        pg.wait_for_timeout(300)
        assert pg.evaluate("document.documentElement.scrollWidth") <= 1300, path
    pg.set_viewport_size({"width": 390, "height": 800})
    for path in ["review", "memory", "messages", "answers", "status"]:
        pg.goto(site["url"] + f"/#/{path}")
        pg.wait_for_timeout(600)
        assert pg.evaluate("document.documentElement.scrollWidth") <= 390, path
    assert pg.errors == []


def test_remove_an_entry_and_bring_it_back(site, page):
    pg, theo = page, site["e"]["theo"]
    pg.goto(site["url"] + f"/#/entry/{theo.id}")
    pg.wait_for_selector("[data-testid=entry-name]")
    pg.click("[data-testid=remove]")
    pg.fill("input[placeholder='why (optional)']", "not someone I know")
    pg.click("[data-testid=remove-confirm]")
    _toast(pg, "Removed Theo Brooks")
    pg.wait_for_function("() => location.hash === '#/memory'")
    assert "Theo Brooks" not in pg.inner_text("[data-testid=node-list]")
    pg.goto(site["url"] + f"/#/entry/{theo.id}")                  # its page: removed, with a way back
    pg.wait_for_selector("[data-testid=undo-removal]")
    pg.click("[data-testid=undo-removal]")
    _toast(pg, "Brought back")
    pg.wait_for_selector("[data-testid=entry-name]:has-text('Theo Brooks')")
    assert [e for e in pg.errors if "404" not in e] == []         # the removed page's 404 is expected


def test_operators_page(site, page):
    """Phase 13 step 5: every user's health, no content; in local mode this computer is the operator."""
    pg = page
    pg.goto(site["url"] + "/#/operators")
    pg.wait_for_selector("[data-testid=op-u1]")
    row = pg.inner_text("[data-testid=op-u1]")
    assert "u1" in row and "Dev Patel" not in pg.inner_text("main")
    pg.set_viewport_size({"width": 390, "height": 800})
    pg.wait_for_timeout(400)
    assert pg.evaluate("document.documentElement.scrollWidth") <= 390
    assert pg.errors == []
