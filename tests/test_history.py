"""Historik: diff mellan sparade versioner och loggrader. Formerna följer händelseindexet och logstash i test."""
import copy
import json

import httpx

from research_tui import entities as E
from research_tui import history as H
from research_tui.app import ResearchApp
from research_tui.client import ResearchClient
from research_tui.config import Config, LogsConfig, ServiceConfig

GUID = "71b21cf5-e123-40e8-b5fa-e40f8e3332c2"
ROLE = {"Id": "b8e4", "NameSwe": "Författare", "NameEng": "Author"}


def ident(type_value, value, id_):
    return {"Id": id_, "Type": {"Id": "t-" + type_value, "Value": type_value}, "CreatedBy": "system",
            "CreatedAt": "2021-04-01T12:20:20.403Z", "IsActive": True, "Value": value}


def person(pid, order, org="org-1", link="l"):
    return {"Id": f"{link}-{pid}", "PersonId": pid, "Order": order, "Role": ROLE,
            "Organizations": [{"Id": f"{link}-o-{pid}", "OrganizationId": org}]}


SNAP = {
    "Id": GUID, "Title": "Rolfs doktorsavhandling", "Year": 2026, "HasPersons": True,
    "UpdatedBy": None, "UpdatedDate": None, "CreatedBy": "rolf.johansson",
    "Abstract": "abstract abstract and abstract",
    "Language": {"Id": "2950", "NameSwe": "svenska", "NameEng": "Swedish", "Iso": "swe", "Prio": 1},
    "PublicationType": {"Id": "645b", "NameSwe": "Doktorsavhandling", "NameEng": "Doctoral thesis"},
    "IdentifierCplPubid": ["549469"],
    "Identifiers": [ident("CPL_PUBID", "549469", "a1")],
    "Persons": [person("p-anna", 0), person("p-bo", 1)],
    "Categories": [{"Id": "551d", "NameSwe": "Företagsekonomi", "NameEng": "Business Administration",
                    "Identifiers": None}],
    "Keywords": [],
    "Source": {"Id": "s1", "Volume": "12", "SourceSerial": {"Id": "ser1", "Title": "Carbon",
                                                             "Publisher": "Elsevier"}},
    "DispDate": "2026-12-24T14:00:00Z",
    "DataObjects": [{"Id": "d1", "StoredObjectId": "e8fad00b-3f47-4faa-ae0e-effdcde71c0b",
                     "DataObjectType": {"NameSwe": "Fulltext", "NameEng": "Fulltext"}, "Url": "file.pdf"}],
}
FULL_PUB = {
    "Id": GUID, "Title": "Rolfs doktorsavhandling", "IdentifierCplPubid": ["549469"],
    "Persons": [{"PersonId": "p-anna", "PersonData": {"Id": "p-anna", "DisplayName": "Anna Ek"},
                 "Organizations": [{"OrganizationData": {"Id": "org-1", "DisplayNameSwe": "Fysik"}}]},
                {"PersonId": "p-bo", "PersonData": {"Id": "p-bo", "DisplayName": "Bo Ek"}}],
    "DataObjects": SNAP["DataObjects"],
}
NAMES = H.names_from(FULL_PUB, "sv")


def saved(**changes):
    s = copy.deepcopy(SNAP)
    s.update(changes)
    return s


def test_resaving_with_new_ids_is_not_a_change():
    again = saved(UpdatedBy="rolf.johansson", UpdatedDate="2026-12-15T13:35:23Z",
                  Identifiers=[ident("CPL_PUBID", "549469", "a2")],               # nytt Id, samma innehåll
                  Persons=[person("p-anna", 0, link="x"), person("p-bo", 1, link="x")],
                  Categories=[{**SNAP["Categories"][0], "Identifiers": [ident("HSV_11_ID", "10406", "c")]}],
                  DispDate="2026-12-24T14:00:00")                                   # utan Z
    assert H.changes(SNAP, again, NAMES, "sv") == []


def test_field_changes():
    new = saved(Title="Ny titel", Keywords=[{"Id": "k", "Value": "HCI"}],
                Identifiers=[*SNAP["Identifiers"], ident("DOI", "10.1/x", "a3")],
                Source={**SNAP["Source"], "Volume": "13"},
                PublicationType={"Id": "x", "NameSwe": "Licentiatavhandling", "NameEng": "Licentiate thesis"})
    ch = {(c.op, c.field): (c.old, c.new) for c in H.changes(SNAP, new, NAMES, "sv")}
    assert ch[("~", "Titel")] == ("Rolfs doktorsavhandling", "Ny titel")
    assert ch[("+", "Nyckelord")] == ("", "HCI")
    assert ch[("+", "Identifierare")] == ("", "DOI 10.1/x")
    assert ch[("~", "Källa.volym")] == ("12", "13")
    assert ch[("~", "Publikationstyp")] == ("Doktorsavhandling", "Licentiatavhandling")
    assert len(ch) == 5


def test_author_changes_use_names():
    new = saved(Persons=[person("p-bo", 0), person("p-anna", 1, org="org-2"), person("p-cid", 2)])
    ch = [(c.op, c.field, c.old, c.new) for c in H.changes(SNAP, new, NAMES, "sv")]
    assert ("+", "Författare", "", "person p-cid – Fysik") in ch
    assert ("+", "Författare Anna Ek: tillhörighet", "", "enhet org-2") in ch
    assert ("-", "Författare Anna Ek: tillhörighet", "Fysik", "") in ch
    assert ("~", "Författarordning", "", "Bo Ek, Anna Ek") in ch
    # En ny författare sist flyttar ingen annan: ingen ändrad ordning
    added = saved(Persons=[*SNAP["Persons"], person("p-cid", 2)])
    assert [c.field for c in H.changes(SNAP, added, NAMES, "sv")] == ["Författare"]


def test_relinked_author_is_one_change():
    new = saved(Persons=[person("p-anna", 0), person("p-bo-ny", 1)])
    [c] = H.changes(SNAP, new, NAMES, "sv")
    assert (c.op, c.field, c.old, c.new) == ("~", "Författare 2: kopplad om", "Bo Ek", "person p-bo-ny")


def hit(typ, data, time, **extra):
    return {"_source": {"type": typ, "time": time, "publicationId": GUID, "publicationData": data, **extra}}


def test_events_light_and_partial_versions():
    light = saved(HasPersons=False, Persons=[], Categories=[], Language=None, Source=None,
                  Identifiers=[*SNAP["Identifiers"], ident("SCOPUS_ID", "851", "s")], UpdatedBy="robot")
    patch = {"Source": {"SourceSerial": {"Identifiers": {"Id": "944a", "MetaOperation": "add", "Value": "2050-7526"},
                                         "UpdatedBy": "sombrero", "UpdatedDate": "2023-06-15T09:08:53.493Z"}}}
    hits = [hit("create", SNAP, "2021-04-01T12:20:21.0722023+00:00", recreated=True),
            hit("update", light, "2021-04-16T04:33:31.9Z"),
            hit("update", patch, "2023-06-15T09:08:53Z"),
            hit("update", {}, "2023-06-16T09:08:53Z"),
            hit("update", saved(Title="Ändrad", Identifiers=light["Identifiers"]), "2024-01-01T10:00:00Z")]
    ev = H.edit_events(hits, NAMES)
    assert [e["data"] for e in ev] == ["full", "full", "partial", "none", "full"]
    assert H.edit_changes(ev[0], "sv") is None                       # första versionen
    # Den lätta versionen tar inte bort författare, språk eller källa, bara lägger till Scopus-id
    assert [(c.op, c.new) for c in H.edit_changes(ev[1], "sv")] == [("+", "SCOPUS_ID 851")]
    # och nästa hela version jämförs med det som fanns före den lätta: bara titeln har ändrats
    assert [c.field for c in H.edit_changes(ev[4], "sv")] == ["Titel"]
    assert ev[2]["who"] == "sombrero"
    assert [(c.op, c.field, c.new) for c in H.edit_changes(ev[2], "sv")] == \
        [("+", "Källa.tidskrift.identifierare", "2050-7526")]
    rows = [E.row("event", e, "sv") for e in ev]
    assert rows[2][4] == "+ tidskrift.identifierare 2050-7526"
    assert rows[3][4] == "(ingen data sparad)" and rows[4][4] == "Titel"
    for e in ev:
        text = E.render_detail("event", e, "sv", True).plain
        assert "x visar" in text
    assert "Återskapad" in E.render_detail("event", ev[0], "sv", True).plain
    assert "HasPersons=false" in E.render_detail("event", ev[1], "sv", True).plain


def test_long_text_is_shown_as_word_diff():
    long = " ".join(f"ord{i}" for i in range(60))
    ev = H.edit_events([hit("create", saved(Abstract=long), "2021-01-01T00:00:00Z"),
                        hit("update", saved(Abstract=long.replace("ord30", "nytt")), "2021-01-02T00:00:00Z")], NAMES)
    text = E.render_detail("event", ev[1], "sv", True)
    assert "ord30" in text.plain and "nytt" in text.plain
    assert "ord1 " not in text.plain and "ord58" not in text.plain    # bara sammanhang runt ändringen
    assert any(text.plain[s.start:s.end] == "nytt" and s.style == "green" for s in text.spans)


def log_hit(msg, ts, source="publications/robot/vera", level="Info", **extra):
    return {"_source": {"Message": msg, "Type": level, "Source": source, "Time": ts, "@timestamp": ts,
                        "Session": None, **extra}}


def test_logs_collapse_until_the_record_changes():
    logs = H.log_events([
        log_hit("Getting metadata, object id [e8fa] not found.", "2026-12-15T08:25:41Z", "storage/api", "Error"),
        log_hit("Getting metadata, object id [e8fa] not found.", "2026-12-14T08:25:41Z", "storage/api", "Error"),
        log_hit("Received indexing request.", "2026-12-15T13:35:23Z"),
        log_hit("Received indexing request.", "2026-12-15T13:33:29Z"),
    ])
    edits = H.edit_events([hit("update", SNAP, "2026-12-15T13:35:20Z")], NAMES)
    items = H.collapse(H.sort_events(edits + logs))
    assert [(i["_kind"], i.get("count")) for i in items] == [("log", 1), ("edit", None), ("log", 1), ("log", 2)]
    row = E.row("event", items[-1], "sv")
    assert row[1] == "storage/api" and row[4].plain.endswith("×2") and row[2].style == "bold red"
    assert "2 gånger" in E.render_detail("event", items[-1], "sv", True).plain


def test_search_terms_include_pubid_and_stored_files():
    old = saved(DataObjects=[{"StoredObjectId": "gammal-fil"}])
    assert H.search_terms(FULL_PUB, [old]) == [GUID, 'pubid "549469"', "e8fad00b-3f47-4faa-ae0e-effdcde71c0b",
                                               "gammal-fil"]
    q = H.log_query(["a"])
    assert q["query"]["bool"]["should"][0]["multi_match"]["type"] == "phrase"


# --------------------------------------------------------------------------- i appen

searches = []


def handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path
    if p == "/api/Publications":
        return httpx.Response(200, json={"TotalCount": 1, "Publications": [FULL_PUB]})
    if p.startswith("/api/CachedCompletePublication/"):
        return httpx.Response(200, json=FULL_PUB)
    if p == "/api/ProjectSearch":
        return httpx.Response(200, json={"TotalCount": 1, "Projects": [{"ID": 1, "ProjectTitleSwe": "P"}]})
    if p.endswith("/_search"):
        body = json.loads(request.content)
        searches.append((p, body))
        if p.startswith("/events/"):
            return httpx.Response(200, json={"hits": {"total": 2, "hits": [
                hit("create", SNAP, "2026-12-15T13:33:29Z"),
                hit("update", saved(Title="Ny titel", UpdatedBy="rolf.johansson"), "2026-12-15T13:35:23Z")]}})
        return httpx.Response(200, json={"hits": {"total": 1, "hits": [
            log_hit(f"Received indexing request for publication '{GUID}'.", "2026-12-15T13:35:24Z")]}})
    return httpx.Response(404)


def make_app(logs: bool = True) -> ResearchApp:
    services = {n: ServiceConfig(url=f"https://{n}.example.org")
                for n in ("api", "publications", "persons", "organizations")}
    if logs:
        services["logs"] = LogsConfig(url="https://elk.example.org", edit_index="events", log_index="logstash-*")
    cfg = Config(services=services)
    return ResearchApp(cfg, ResearchClient(cfg, transport=httpx.MockTransport(handler)))


async def test_history_view_from_publication():
    app = make_app()
    async with app.run_test(size=(160, 40)) as pilot:
        await pilot.press(*"avhandling", "enter")
        await pilot.pause(0.3)
        await pilot.press("h")
        await pilot.pause(0.5)
        assert app.view.kind == "event" and app.view.title.startswith("Historik: Rolfs")
        assert [i["_kind"] for i in app.view.items] == ["log", "edit", "edit"]
        assert searches[0][1]["query"] == {"term": {"publicationId.keyword": GUID}}
        assert "Titel" in str(app.query_one("#results").get_row_at(1)[4])
        await pilot.press("j")
        await pilot.pause(0.1)
        assert "Ny titel" in str(app.query_one("#detail").render())
        await pilot.press("x")                    # rått: dokumentet från Elasticsearch
        await pilot.pause(0.1)
        assert "publicationData" in str(app.query_one("#detail").render())
        await pilot.press("enter", "escape")      # Enter gör inget här; Esc tillbaka till sökningen
        await pilot.pause(0.2)
        assert app.view.kind == "publication"
        await pilot.press("r")                    # finns också i relaterat-menyn
        await pilot.pause(0.2)
        assert any(o.kind == "event" for o in app.screen.options)


async def test_history_explains_when_unavailable():
    app = make_app(logs=False)
    async with app.run_test() as pilot:
        await pilot.press(*"avhandling", "enter")
        await pilot.pause(0.3)
        await pilot.press("h")
        await pilot.pause(0.1)
        assert app.view.kind == "publication"
        assert any("services.logs" in n.message for n in app._notifications)
        assert not any(o.kind == "event" for o in E.related(app.client, "publication", FULL_PUB, "sv"))

    app = make_app()
    async with app.run_test() as pilot:
        await pilot.press("escape", "2", *"p", "enter")
        await pilot.pause(0.3)
        await pilot.press("h")
        await pilot.pause(0.1)
        assert app.view.kind == "project"
        assert any("Projekt loggas inte" in n.message for n in app._notifications)
