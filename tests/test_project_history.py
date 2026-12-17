"""Projekthistorik: api/projects/{id}/history. Formerna följer api-tjänsten i test (december 2026)."""
import copy
import json

import httpx

from research_tui import entities as E
from research_tui import project_history as P
from research_tui.app import ResearchApp
from research_tui.client import ResearchClient
from research_tui.config import Config, LogsConfig, ServiceConfig

PID = 4711
ORG_A = "aaaaaaaa-0000-0000-0000-000000000001"
ORG_B = "bbbbbbbb-0000-0000-0000-000000000002"
FUNDER = "ffffffff-0000-0000-0000-000000000003"


def org(oid, name):
    return {"Id": oid, "NameSwe": name, "NameEng": name, "DisplayNameSwe": name, "DisplayNameEng": name}


def participant(pid, name, role="Projektdeltagare", oid=ORG_A, end="2025-12-31T00:00:00", link=1):
    return {"ID": link, "ProjectID": PID, "PersonID": pid, "OrganizationID": "00000000-0000-0000-0000-000000000000",
            "PersonRoleID": 2, "PersonRoleName_sc": role, "PersonRoleName_en": role,
            "Person": {"Id": pid, "DisplayName": name}, "Verified": "2024-01-01T00:00:00",
            "PersonOrganizations": [{"ID": link, "OrganizationID": oid, "StartDate": "2024-01-01T00:00:00",
                                     "EndDate": end, "OrganizationData": org(oid, "Fysik")}]}


def contract(end="2025-12-31T00:00:00", link=1, url="https://funder.example.org/p/1"):
    return {"ID": link, "ProjectID": PID, "OrganizationID": FUNDER, "ContractStartDate": "2024-01-01T00:00:00",
            "ContractEndDate": end, "ContractAmount": None, "ContractCurrencyCode": None, "FunderID": ["2024-001"],
            "ContractSource": "form-manual                             ", "DmpValue": "          ",
            "CreatedBy": "anna      ", "ContractOrganization": org(FUNDER, "Vinnova"),
            "ContractIdentifiers": [{"ID": link, "ProjectContractIdentifierDescription": "FUNDER_URL",
                                     "ProjectContractIdentifierValue": url}]}


V0 = {
    "ID": PID, "ProjectTitleSwe": "Grafen i vardagen", "ProjectTitleEng": "Graphene for everyone",
    "ProjectDescriptionSwe": "Kort text.", "ProjectDescriptionSweHtml": "<p>Kort text.</p>",
    "ProjectDescriptionEng": "", "PublishStatus": 1, "StartDate": "2024-01-01T00:00:00",
    "EndDate": "2025-12-31T00:00:00", "ProjectSource": None, "CreatedBy": "anna                    ",
    "CreatedDate": "2024-01-10T09:00:00", "UpdatedBy": None, "UpdatedDate": None,
    "Persons": [participant("p-anna", "Anna Ek", "Projektledare")],
    "Organizations": [], "Contracts": [contract()],
    "Categories": [{"ID": 1, "CategoryID": "c-1", "Category": {"Id": "c-1", "NameSwe": "Nanoteknik",
                                                               "NameEng": "Nanotechnology"}}],
    "Identifiers": [], "Keywords": [],
}


def version(prev, by, at, link, **changes):
    """Nästa version: nya ID på alla kopplingsrader (som i api-tjänsten), och ändringarna."""
    v = copy.deepcopy(prev)
    v.update(UpdatedBy=by, UpdatedDate=at)
    for key in ("Persons", "Contracts", "Categories"):
        for row in v[key]:
            row["ID"] = link
    v.update(changes)
    return v


V1 = version(V0, "anna", "2024-02-01T10:00:00.12", 2, PublishStatus=3,
             Persons=[participant("p-anna", "Anna Ek", "Projektledare", link=2),
                      participant("p-bo", "Bo Ek", link=3)],
             Organizations=[{"ID": 5, "OrganizationID": ORG_B, "Organization": org(ORG_B, "Volvo Cars"),
                             "OrganizationRoleID": 3, "OrganizationRoleNameSv": "Extern samarbetspart",
                             "OrganizationRoleNameEn": "External cooperation"}])
CURRENT = version(V1, "bo", "2024-06-01T08:00:00.5", 9, EndDate="2027-12-31T00:00:00",
                  ProjectTitleSwe="Grafen i vardagen (GRAV)",
                  Persons=[participant("p-anna", "Anna Ek", "Projektledare", end="2027-12-31T00:00:00", link=9),
                           participant("p-bo", "Bo Ek", link=9)],
                  Contracts=[contract("2027-12-31T00:00:00", 9, "https://funder.example.org/p/2")])
# Kategorin har bytt namn i referensdatan: ingen ändring av projektet
CURRENT["Categories"][0]["Category"]["NameSwe"] = "Nanoteknik och material"
CURRENT["Persons"][1]["Verified"] = "2024-09-01T00:00:00"  # verifierad senare, utan historikrad

HISTORY = [
    {"ID": 101, "ProjectID": PID, "UpdatedBy": "anna", "UpdatedDate": "2024-02-01T10:00:00.12Z", "Project": V0},
    {"ID": 102, "ProjectID": PID, "UpdatedBy": "bo", "UpdatedDate": "2024-06-01T08:00:00.5Z", "Project": V1},
]


def by_field(changes):
    return {(c.op, c.field): c for c in changes}


def test_versions_pair_each_entry_with_the_next_version():
    items = P.versions(HISTORY, CURRENT, deleted=False)
    assert [(i["type"], i["who"]) for i in items] == [("create", "anna"), ("update", "anna"), ("update", "bo")]
    assert items[0]["_new"] is V0 and items[1]["_old"] is V0 and items[1]["_new"] is V1
    assert items[2]["_old"] is V1 and items[2]["_new"] is CURRENT
    assert items[2]["_source"] is CURRENT        # x visar projektet efter ändringen


def test_changes_compare_links_by_what_they_point_at():
    first = by_field(P.changes(V0, V1, "sv"))
    assert first[("~", "Publicering")].new == "3 publik"
    assert first[("+", "Deltagare")].new == "Bo Ek, projektdeltagare – Fysik (2024-01-01 – 2025-12-31)"
    assert first[("+", "Organisationer")].new == "Volvo Cars (extern samarbetspart)"
    assert len(first) == 3                       # nya ID på kopplingsraderna räknas inte

    second = by_field(P.changes(V1, CURRENT, "sv"))
    assert second[("~", "Titel (sv)")].new == "Grafen i vardagen (GRAV)"
    assert second[("~", "Slut")].old == "2025-12-31" and second[("~", "Slut")].new == "2027-12-31"
    assert second[("~", "Deltagare Anna Ek: Fysik, period")].new == "2024-01-01 – 2027-12-31"
    assert second[("~", "Finansiering Vinnova: slut")].new == "2027-12-31"
    assert second[("+", "Finansiering Vinnova: identifierare")].new == "FUNDER_URL: https://funder.example.org/p/2"
    assert second[("-", "Finansiering Vinnova: identifierare")].old == "FUNDER_URL: https://funder.example.org/p/1"
    # Ämnet bytte namn i referensdatan och Bo verifierade senare: inget av det är ändringar här
    assert not any(c.group == "Ämnen" or "verifierad" in c.field for c in second.values())
    assert len(second) == 6


def test_html_only_and_merged_organizations():
    html = version(V0, "anna", "2024-03-01T00:00:00", 2, ProjectDescriptionSweHtml="<p><b>Kort</b> text.</p>")
    assert [c.new for c in P.changes(V0, html, "sv")] == ["bara formateringen (HTML) ändrad"]
    a = version(V1, "x", "2024-03-01T00:00:00", 2)
    b = version(V1, "x", "2024-03-01T00:00:00", 2)
    b["Organizations"] = [{**a["Organizations"][0], "OrganizationID": ORG_A}]   # samma namn, annan enhet
    ch = P.changes(a, b, "sv")
    assert sorted(c.new or c.old for c in ch) == ["Volvo Cars (extern samarbetspart) [aaaaaaaa]",
                                                  "Volvo Cars (extern samarbetspart) [bbbbbbbb]"]


def test_creation_and_oldest_saved_version():
    # Publiceringsstatusen sätts en sekund efter skapandet: det är fortfarande skapandet
    settled = version(V0, "anna", "2024-01-10T09:00:01.4", 2, PublishStatus=3)
    items = P.versions([{**HISTORY[1], "Project": settled}], V1, deleted=False)
    assert [i["type"] for i in items] == ["create", "update"] and items[0]["_new"] is settled
    assert "direkt efter att projektet skapades" in P.render(items[0], "sv").plain
    # Ändrad långt senare, utan sparad version före: skapandet syns men inte innehållet
    later = version(V0, "bo", "2024-01-20T00:00:00", 2)
    items = P.versions([{**HISTORY[1], "Project": later}], V1, deleted=False)
    assert [(i["type"], i["who"]) for i in items] == [("create", "anna"), ("update", "bo"), ("update", "bo")]
    assert items[0]["_new"] is None and items[1]["_old"] is None
    assert E.row("event", items[1], "sv")[4] == "äldsta sparade versionen"


def test_deleted_project_ends_with_the_deletion():
    items = P.versions(HISTORY, None, deleted=True)
    assert [i["type"] for i in items] == ["create", "update", "delete"]
    assert items[-1]["_old"] is V1 and items[-1]["_source"] is HISTORY[1]
    row = E.row("event", items[-1], "sv")
    assert row[2].plain == "borttagen" and row[3] == "bo"
    assert "Grafen i vardagen" in P.render(items[-1], "sv").plain


def test_log_query_matches_the_project_in_api_logs():
    q = P.project_log_query(PID)
    phrases = [s["multi_match"]["query"] for s in q["query"]["bool"]["should"]]
    assert phrases == [f"project {PID}", f"project with id {PID}"]
    assert q["query"]["bool"]["filter"] == [{"prefix": {"Source.keyword": "projects/"}}]


# --------------------------------------------------------------------------- i appen

requests = []


def handler(request: httpx.Request) -> httpx.Response:
    p = request.url.path
    requests.append(p)
    if p == "/api/ProjectSearch":
        return httpx.Response(200, json={"TotalCount": 2, "Projects": [CURRENT, {"ID": 99, "ProjectTitleSwe": "Borta"}]})
    if p == f"/api/Projects/{PID}":
        return httpx.Response(200, json=CURRENT)
    if p == f"/api/projects/{PID}/history":
        return httpx.Response(200, json=HISTORY)
    if p == "/api/projects/99/history":
        return httpx.Response(200, json=[{**HISTORY[0], "ProjectID": 99, "UpdatedBy": "bo"}])
    if p.endswith("/_search"):
        return httpx.Response(200, json={"hits": {"total": 1, "hits": [{"_source": {
            "Message": f"Project {PID} updated by 'bo'.", "Type": "Info", "Source": "projects/api",
            "Time": "2024-06-01T08:00:01Z", "@timestamp": "2024-06-01T08:00:01Z"}}]}})
    return httpx.Response(404)


def make_app(logs: bool = True) -> ResearchApp:
    services = {n: ServiceConfig(url=f"https://{n}.example.org")
                for n in ("api", "publications", "persons", "organizations")}
    if logs:
        services["logs"] = LogsConfig(url="https://elk.example.org")
    cfg = Config(services=services)
    return ResearchApp(cfg, ResearchClient(cfg, transport=httpx.MockTransport(handler)))


async def test_project_history_without_logs():
    app = make_app(logs=False)
    async with app.run_test(size=(160, 40)) as pilot:
        await pilot.press("escape", "2", *"grafen", "enter")
        await pilot.pause(0.3)
        await pilot.press("h")
        await pilot.pause(0.5)
        assert app.view.kind == "event" and app.view.title == "Historik: Grafen i vardagen (GRAV)"
        assert [(i["_kind"], i["type"]) for i in app.view.items] == [
            ("project", "update"), ("project", "update"), ("project", "create")]
        assert not any(r.endswith("/_search") for r in requests)
        assert "Datum" in str(app.query_one("#results").get_row_at(0)[4])
        assert "2027-12-31" in str(app.query_one("#detail").render())
        await pilot.press("x")
        await pilot.pause(0.1)
        assert "ProjectTitleSwe" in str(app.query_one("#detail").render())


async def test_project_history_with_logs_and_deleted_project():
    app = make_app()
    async with app.run_test(size=(160, 40)) as pilot:
        await pilot.press("escape", "2", *"grafen", "enter")
        await pilot.pause(0.3)
        await pilot.press("r")
        await pilot.pause(0.2)
        assert "Historik: ändringar och loggar" in [o.label for o in app.screen.options]
        await pilot.press("escape", "h")
        await pilot.pause(0.5)
        assert [i["_kind"] for i in app.view.items] == ["log", "project", "project", "project"]
        assert str(app.query_one("#results").get_row_at(0)[1]) == "api"

        await pilot.press("escape", "j", "h")     # projekt 99 finns inte längre, men har historik
        await pilot.pause(0.5)
        assert [i["type"] for i in app.view.items if i["_kind"] == "project"] == ["delete", "create"]


def test_render_handles_every_row():
    items = P.versions(HISTORY, CURRENT, deleted=False)
    for d in items:
        assert E.render_detail("event", d, "en", True).plain
        assert json.dumps(E.row("event", d, "en"), default=str)
    assert E.primary_id("event", items[-1]) == str(PID)
