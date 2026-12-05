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
    from kb.api import ratelimit
    ratelimit.reset()                     # each test starts with a fresh one-minute window (all come from 127.0.0.1)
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
    pg.wait_for_function("() => document.querySelector('[data-testid=nav-review]').innerText.trim().endsWith('3')")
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
    for path, ready in [("homeplus", "[data-testid=tree]"), ("home", "[data-testid=request-list]"), ("review", "[data-testid=review-items]"), ("memory", "[data-testid=node-list]"),
                        ("timeline", "main"), ("messages", "[data-testid=note]"), ("answers", "[data-testid=answer-list]"),
                        ("activity", "[data-testid=trace-list]"), ("status", "[data-testid=count-facts]")]:
        pg.goto(site["url"] + f"/#/{path}")
        pg.wait_for_selector(ready)
        pg.wait_for_timeout(300)
        assert pg.evaluate("document.documentElement.scrollWidth") <= 1300, path
    pg.set_viewport_size({"width": 390, "height": 800})
    for path in ["homeplus", "home", "review", "memory", "messages", "answers", "status"]:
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


def test_home_shows_incoming_data_then_requests_and_how_one_was_searched(site, page):
    """D-047: the Home page — the stages messages move through, then every question; one opens its search flow."""
    pg = page
    pg.goto(site["url"] + "/#/home")
    pg.wait_for_selector("[data-testid=stages]")
    assert pg.inner_text("[data-testid=stage-arrived-count]") == "3"             # three messages came in
    assert pg.inner_text("[data-testid=stage-you-count]") == "3"                 # 1 to decide, 2 unconfirmed
    assert "wait for your AI app" in pg.inner_text("[data-testid=ai-waiting]")
    pg.wait_for_selector("[data-testid=request-list] >> text=Where does Dev work?")
    assert "answered 90%" in pg.inner_text("[data-testid=request-list]")
    pg.click("[data-testid=request-list] >> text=Where does Dev work?")
    pg.wait_for_selector("[data-testid=request]")
    body = pg.inner_text("[data-testid=request]").lower()
    for part in ["1 · The request", "2 · Context", "3 · Who or what it means", "4 · Facts", "5 · Meetings",
                 "6 · Messages", "7 · Answer", "Word index", "Meaning (vectors)", "clear match"]:
        assert part.lower() in body, part
    assert pg.inner_text("[data-testid=searched]") == "Searched: every context"
    facts = body.split("4 · facts")[1].split("5 · meetings")[0]
    assert "cited" in facts and "acme" in facts                               # the fact the answer used
    pg.set_viewport_size({"width": 390, "height": 800})
    pg.wait_for_timeout(400)
    assert pg.evaluate("document.documentElement.scrollWidth") <= 390
    assert pg.errors == []


def test_pick_another_user(site, page, emb):
    from kb.store.users import init_user
    init_user("u2", embedder=emb)
    pg = page
    pg.goto(site["url"] + "/#/home")
    pg.wait_for_selector("select[data-testid=user]")
    assert pg.inner_text("[data-testid=stage-memory-count]") == "4"
    pg.select_option("select[data-testid=user]", "u2")
    pg.wait_for_function("() => document.querySelector('[data-testid=stage-memory-count]')?.innerText === '0'")
    assert "No questions" in pg.inner_text("[data-testid=request-list]")
    pg.reload()                                                               # kept in this browser
    pg.wait_for_selector("[data-testid=stages]")
    assert pg.input_value("select[data-testid=user]") == "u2"
    assert pg.errors == []


def test_home_plus_tree_opens_an_entry_a_message_and_an_answer(site, page):
    """Home+ is the start page: a tree on the left (Content, Knowledge, Answers); a picked item opens raw on the right."""
    pg, dev = page, site["e"]["dev"]
    calls = []
    pg.on("request", lambda r: calls.append(r.url) if "/api/" in r.url else None)
    pg.goto(site["url"] + "/")
    pg.wait_for_selector("[data-testid=homeplus]")
    assert "bg-secondary" in pg.get_attribute("[data-testid=nav-homeplus]", "class")
    pg.click("[data-testid=tree-knowledge]")
    pg.click("[data-testid='tree-group:People and teams']")
    pg.click("[data-testid='tree-type:person']")
    pg.click(f"[data-testid='tree-entry:{dev.id}']")
    pg.wait_for_selector("[data-testid=raw-title]:has-text('Dev Patel')")
    assert pg.evaluate("location.hash") == f"#/homeplus/entry/{dev.id}"
    assert "Acme" in pg.inner_text("[data-testid='rel-Works at']")              # the person display
    assert pg.query_selector("[data-testid='rel-Works at'] [data-testid=card-Acme]")   # linked entries as cards
    assert "Where does Dev work?" in pg.inner_text("[data-testid=asked]")         # the question that used it
    acme = site["e"]["acme"]
    pg.click("[data-testid='rel-Works at'] [data-testid=card-Acme]")               # a card opens its entry …
    pg.wait_for_selector("[data-testid=raw-title]:has-text('Acme')")
    pg.wait_for_selector(f"[data-testid='tree-entry:{acme.id}'].bg-secondary")    # … and the tree shows where it is
    pg.go_back()
    pg.wait_for_selector("[data-testid=raw-title]:has-text('Dev Patel')")
    pg.click("[data-testid=view-readable]")
    assert "works_at → Acme" in pg.inner_text("[data-testid=raw-body]")
    pg.click("[data-testid=view-json]")
    assert '"name": "Dev Patel"' in pg.inner_text("[data-testid=raw-body]")
    pg.click("[data-testid=tree-content]")
    assert pg.inner_text("[data-testid='tree-stage:waiting']").split()[-1] == "0"     # all three are processed
    pg.click("[data-testid='tree-stage:processed']")
    pg.click("[data-testid='tree-channel:processed:slack']")
    pg.click("[data-testid=tree] [data-testid^='tree-month:processed:slack:']")
    pg.click("[data-testid=tree] [data-testid^='tree-msg:'] >> nth=0")
    pg.wait_for_selector("[data-testid=display-message]")
    pg.click("[data-testid=tree-waiting]")                               # waiting for you: a decision, two claims
    pg.click("[data-testid='tree-w:decide']")
    pg.click("[data-testid=tree] [data-testid^='tree-item:'] >> nth=0")
    pg.wait_for_selector("[data-testid=review-detail]")
    pg.click("[data-testid='tree-w:claims']")
    pg.click("[data-testid=tree] [data-testid^='tree-claims:'] >> nth=0")
    pg.wait_for_selector("[data-testid=claim-confirm]")
    pg.click("[data-testid=tree-answers]")
    pg.click(f"[data-testid='tree-answer:{site['answer']}']")
    pg.wait_for_selector("[data-testid=raw-title]:has-text('Where does Dev work?')")
    assert "Acme." in pg.inner_text("[data-testid=raw-body]")
    box = pg.query_selector("[data-testid=tree]").bounding_box()            # drag the edge: the tree gets wider
    handle = pg.query_selector("[data-testid=resize]").bounding_box()
    pg.mouse.move(handle["x"] + 4, handle["y"] + handle["height"] / 2)
    pg.mouse.down()
    pg.mouse.move(handle["x"] + 104, handle["y"] + handle["height"] / 2, steps=5)
    pg.mouse.up()
    assert pg.query_selector("[data-testid=tree]").bounding_box()["width"] > box["width"] + 80
    pg.wait_for_timeout(1500)
    assert len(calls) < 60, len(calls)                                     # each opening loads once (no reload loop)
    assert pg.errors == []


def test_home_plus_shows_a_slack_thread_with_its_channel(site, page):
    """A Slack thread opens as a conversation with its channel, workspace, who started it and a link to Slack."""
    from kb.connectors.slack import SlackMessage, SlackThread
    from kb.services import connectors
    connectors.ingest_slack("u1", "C42", "pricing", [SlackThread(thread_ts="1792092619.965289", messages=[
        SlackMessage(ts="1792092619.965289", user_name="Dev Patel", text="Rail Company renewal is due in Nov."),
        SlackMessage(ts="1792092624.882739", user_name="Ana Ruiz", text="on it!")])], "acme.slack.com")
    months = site["api"].get("/api/messages", params={"channel": "slack"}).json()["months"]
    rows = [m for mo in months for m in site["api"].get("/api/messages", params={
        "channel": "slack", "month": mo}).json()["messages"]]
    sid = next(m["id"] for m in rows if "renewal" in m["snippet"])
    pg = page
    pg.goto(site["url"] + f"/#/homeplus/message/{sid}")
    pg.wait_for_selector("[data-testid=display-slack]")
    assert pg.inner_text("[data-testid=slack-channel]") == "#pricing"
    body = pg.inner_text("[data-testid=display-slack]")
    assert "acme.slack.com" in body and "Dev Patel" in body and "on it!" in body
    assert pg.get_attribute("text=Open in Slack", "href") == "https://acme.slack.com/archives/C42/p1792092619965289"
    assert pg.errors == []


def test_sources_page_and_stopping_a_sync(site, page):
    """D-053: the Connectors tab — add a connector (everything by default), pause it; a running memsync shows on Home+ with a Stop button."""
    pg = page
    pg.goto(site["url"] + "/#/connectors")
    pg.wait_for_selector("[data-testid=sync-status]")
    pg.click("[data-testid=source-add]")
    pg.fill("[data-testid=source-name]", "Work Slack")
    pg.fill("[data-testid=source-workspace]", "acme.slack.com")
    pg.fill("[data-testid=source-channels]", "#cdm_support, pricing")
    assert "not connected" in pg.inner_text("[data-testid=server-access]")
    pg.click("[data-testid=source-save]")
    _toast(pg, "Connector added")
    card = pg.inner_text("[data-testid='source-Work Slack']")
    assert "#cdm_support, #pricing" in card and "everything" in card
    pg.click("[data-testid='source-Work Slack'] [data-testid=source-pause]")
    _toast(pg, "Paused")
    pg.wait_for_selector("[data-testid='source-Work Slack'] >> text=paused")
    _get_post = site["api"].post
    run = _get_post("/api/sync", json={"action": "start", "by": "Claude Code"}).json()["state"]["run_id"]
    pg.goto(site["url"] + "/#/homeplus")
    pg.wait_for_selector("[data-testid=sync-banner]")
    assert "memsync running in Claude Code" in pg.inner_text("[data-testid=sync-banner]")
    pg.click("[data-testid=sync-stop]")
    _toast(pg, "Stop requested")
    r = _get_post("/api/store", json={"kind": "message", "sync_run": run, "items": [{"text": "x"}]})
    assert r.status_code == 409
    assert pg.errors == []


def test_contexts_on_the_connectors_tab_and_home_plus(site, page):
    """D-055: the owner adds a context and makes it private; a connector must have one; Home+ shows one context."""
    pg = page
    pg.goto(site["url"] + "/#/connectors")
    pg.wait_for_selector("[data-testid=context-list]")
    pg.fill("[data-testid=context-new-name]", "Divorce")
    pg.click("[data-testid=context-add]")
    _toast(pg, "Context added")
    pg.click("[data-testid=context-divorce] [data-testid=context-private]")
    _toast(pg, "Private")
    pg.wait_for_selector("[data-testid=context-divorce] >> text=private")
    pg.click("[data-testid=source-add]")
    pg.fill("[data-testid=source-name]", "Work Slack")
    pg.fill("[data-testid=source-workspace]", "acme.slack.com")
    assert pg.is_disabled("[data-testid=source-save]")                    # two contexts now: one must be chosen
    pg.select_option("[data-testid=source-context]", "personal")
    pg.click("[data-testid=source-save]")
    _toast(pg, "Connector added")
    assert pg.inner_text("[data-testid='source-Work Slack'] [data-testid=source-context-badge]") == "Personal"
    pg.goto(site["url"] + "/#/homeplus")
    pg.wait_for_selector("[data-testid=context-pick]")
    pg.click("[data-testid=tree-knowledge]")
    pg.wait_for_selector("[data-testid='tree-group:People and teams']")   # everything but private: the people
    pg.select_option("[data-testid=context-pick]", "divorce")
    pg.click("[data-testid=tree-knowledge]") if not pg.query_selector("[data-testid='tree-knowledge'] + ul") else None
    pg.wait_for_selector("[data-testid=tree] >> text=Nothing here yet.")  # nothing filed under it yet
    assert not pg.query_selector("[data-testid='tree-group:People and teams']")
    pg.reload()                                                          # the choice is kept in this browser
    pg.wait_for_function("() => document.querySelector('[data-testid=context-pick]')?.value === 'divorce'")
    assert pg.errors == []


def test_compartments_and_routing_rules_on_the_connectors_tab(site, page):
    """D-056: a private compartment under a context; a connector rule that files a lawyer's email there."""
    pg = page
    pg.goto(site["url"] + "/#/connectors")
    pg.wait_for_selector("[data-testid=context-list]")
    pg.click("[data-testid=context-personal] [data-testid=compartment-add]")
    pg.fill("[data-testid=compartment-name]", "Divorce")
    pg.click("[data-testid=compartment-save]")
    _toast(pg, "Compartment added")
    pg.wait_for_selector("[data-testid=context-divorce] >> text=compartment")
    pg.click("[data-testid=context-divorce] [data-testid=context-private]")
    _toast(pg, "Private")
    pg.click("[data-testid=source-add]")
    pg.select_option("[data-testid=source-type]", "gmail")
    pg.fill("[data-testid=source-name]", "Personal Gmail")
    pg.fill("[data-testid=source-account]", "glen@gmail.test")
    pg.select_option("[data-testid=source-context]", "personal")
    pg.click("[data-testid=source-save]")
    _toast(pg, "Connector added")
    card = "[data-testid='source-Personal Gmail']"
    pg.click(f"{card} [data-testid=rule-add]")
    pg.fill(f"{card} [data-testid=rule-from]", "@smithlaw.test")
    pg.select_option(f"{card} [data-testid=rule-context]", "divorce")
    pg.click(f"{card} [data-testid=rule-save]")
    _toast(pg, "Rule added")
    rule = pg.inner_text(f"{card} [data-testid=rule]")
    assert "from: @smithlaw.test" in rule and "Personal › Divorce" in rule
    sid = site["api"].get("/api/sources").json()["sources"][0]["id"]
    out = site["api"].post("/api/store", json={"kind": "message", "account": "glen@gmail.test", "connector": sid, "items": [
        {"source": "email", "id": "law1@x", "from": {"name": "Ann", "email": "ann@smithlaw.test"}, "subject": "Papers",
         "when": "2026-11-02T10:00:00Z", "text": "Please sign."}]}).json()
    assert out["routed"] == {"divorce": 1}
    pg.goto(site["url"] + "/#/homeplus")
    pg.wait_for_selector("[data-testid=context-pick] option[value=divorce]", state="attached")
    assert "↳ Divorce (private)" in pg.inner_text("[data-testid=context-pick] option[value=divorce]")
    assert pg.errors == []


def test_google_sign_in_screen_and_sign_out(site, page, user, tmp_path, monkeypatch):
    """D-057 step 2: in google mode the web asks to sign in with Google; with a session it opens the memory, and
    the sign-out button ends the session."""
    from kb import config
    from kb.api import sessions
    monkeypatch.setenv("KB_AUTH_MODE", "google")
    monkeypatch.setenv("KB_ACCOUNTS_FILE", str(tmp_path / "accounts.json"))
    monkeypatch.setenv("KB_SESSIONS_FILE", str(tmp_path / "sessions.json"))
    real_get = config.get
    monkeypatch.setattr(config, "get", lambda *k, **kw: "owner@example.com" if k == ("auth", "owner_email")
                        else user if k == ("auth", "owner_user") else real_get(*k, **kw))
    pg = page
    pg.goto(site["url"] + "/#/review")
    pg.wait_for_selector("[data-testid=google-signin]")
    href = pg.get_attribute("[data-testid=google-signin]", "href")
    assert href.startswith("/auth/google/start?next=") and "review" in href
    # as if Google sent the person back: a session for the owner
    sid = sessions.create(user, "owner@example.com")
    pg.context.add_cookies([{"name": sessions.COOKIE, "value": sid, "url": site["url"]}])
    pg.reload()
    pg.wait_for_selector("[data-testid=nav]")
    assert pg.inner_text("[data-testid=user]") == user
    pg.click("button[title='Sign out of this browser']")
    pg.wait_for_selector("[data-testid=google-signin]")
    assert sessions.lookup(sid) is None
    assert [e for e in pg.errors if "401" not in e] == []


def test_access_page_keys_and_invites(site, page, user):
    """D-057 step 5: the Access page — make a program key (shown once, Personal ticked), revoke it; invite someone."""
    from kb.api import accounts, tokens
    pg = page
    pg.on("dialog", lambda d: d.accept())                          # the "are you sure" questions
    pg.goto(site["url"] + "/#/access")
    pg.wait_for_selector("[data-testid=access-page]")
    assert "No apps connected" in pg.inner_text("[data-testid=access-page]")
    pg.click("[data-testid=key-new]")
    pg.fill("[data-testid=key-name]", "nightly worker")
    pg.click("[data-testid=key-create]")
    key = pg.inner_text("[data-testid=key-value]")
    assert key.startswith("kb_")
    rec = tokens.lookup(key)
    assert rec["label"] == "nightly worker" and rec["contexts"] == ["personal"]
    pg.wait_for_selector("[data-testid=key-row]:has-text('nightly worker')")
    pg.click("[data-testid=key-revoke]")
    _toast(pg, "Key revoked")
    assert tokens.for_user(user) == []
    pg.fill("[data-testid=invite-email]", "friend@example.com")
    pg.click("[data-testid=invite-send]")
    pg.wait_for_selector("[data-testid=invite-row]:has-text('friend@example.com')")
    assert accounts.for_email("friend@example.com").state == "invited"
    assert pg.errors == []


def test_never_store_rules_on_the_connectors_tab_and_a_suggestion_in_review(site, page, user):
    """D-059: add a rule at a level (try it first), switch on a starter list (its level must be chosen), remove a
    rule; accept an AI app's suggestion in review after changing its level."""
    from kb.services import never_store as ns
    pg = page
    pg.on("dialog", lambda d: d.accept())
    pg.goto(site["url"] + "/#/connectors")
    pg.wait_for_selector("[data-testid=never-store]")
    pg.click("[data-testid=never-add-everywhere]")
    pg.fill("[data-testid=never-form-name]", "League")
    pg.fill("[data-testid=never-form-text]", "Tuesday league")
    assert pg.locator("[data-testid=never-form-level]").input_value() == "everywhere"
    pg.click("[data-testid=never-form-try]")
    assert "Would have caught 1 of" in pg.inner_text("[data-testid=never-tried]")     # reads only
    pg.click("[data-testid=never-form-save]")
    _toast(pg, "Rule on")
    pg.wait_for_selector("[data-testid=never-level-everywhere] [data-testid=never-rule]:has-text('League')")
    pg.click("[data-testid=never-use-health]")                                            # a starter list
    assert pg.locator("[data-testid=never-form-level]").input_value() == ""              # no level until chosen
    assert pg.is_disabled("[data-testid=never-form-save]")
    pg.select_option("[data-testid=never-form-level]", "personal")
    pg.click("[data-testid=never-form-save]")
    pg.wait_for_selector("[data-testid=never-level-personal] [data-testid=never-rule]:has-text('Health')")
    assert {(r.name, r.level, r.starter) for r in ns.list_rules(user).rules} == {
        ("League", "everywhere", None), ("Health", "personal", "health")}
    pg.click("[data-testid=never-level-everywhere] [data-testid=never-remove]")
    pg.wait_for_selector("[data-testid=never-level-everywhere] [data-testid=never-rule]", state="detached")
    s = ns.suggest(user, "HR", "personal", {"text": ["disciplinary"]}, reason="keep work HR out", suggested_by="Claude")
    pg.goto(site["url"] + f"/#/review/item/{s.proposal_id}")
    pg.wait_for_selector("[data-testid=never-suggestion]")
    assert "Claude suggests" in pg.inner_text("[data-testid=never-suggestion]")
    pg.wait_for_selector("[data-testid=never-level] option[value=everywhere]", state="attached")
    pg.select_option("[data-testid=never-level]", "everywhere")
    pg.click("[data-testid=never-accept]")
    _toast(pg, "Rule on")
    assert ("HR", "everywhere") in {(r.name, r.level) for r in ns.list_rules(user).rules}
    assert pg.errors == []
