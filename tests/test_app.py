"""Tester mot mockade svar som följer de riktiga svaren från testtjänsterna."""
from pathlib import Path

import httpx
import pytest

from research_tui import entities as E
from research_tui.app import RelatedMenu, ResearchApp
from research_tui.client import ResearchClient
from research_tui.config import Config, ServiceConfig

PUB = {
    "Persons": [
        {"PersonData": {"FirstName": "Joel", "LastName": "Andersson", "DisplayName": "Joel Håkan Andersson",
                        "IdentifierCplPersonId": ["121851"], "IdentifierOrcid": ["0000-0001-9065-0741"]},
         "Organizations": [{"OrganizationData": {
             "DisplayNameSwe": "Material- och tillverkningsteknik", "DisplayNameEng": "Materials and Manufacturing Technology",
             "IdentifierLdapCode": ["69sedfak"]}}]},
        {"PersonData": {"DisplayName": "Josefine Larsson", "IdentifierCplPersonId": ["108157"], "IdentifierOrcid": []},
         "Organizations": []},
    ],
    "Id": "eb5cfca2-bc92-4c0b-967d-aa3d215be466",
    "DetailsUrlEng": "https://example.org/en/publication/140310",
    "Title": "Investigation of Homogenization and its Influence on the Repair Welding of Cast Allvac 718Plus",
    "Year": 2010, "IdentifierCplPubid": ["140310"], "IdentifierDoi": ["10.1002/9781118495223.ch34"],
    "PublicationType": {"NameSwe": "Paper i proceeding", "NameEng": "Paper in proceeding"},
    "Source": {"Title": "Proceedings of The 7th International Symposium on Superalloy 718"},
}
PROJECT = {
    "ID": 10010,
    "ProjectTitleSwe": "Modulära styrsystem (SUNSETS)", "ProjectTitleEng": "Modular Control Systems (SUNSETS)",
    "StartDate": "0001-01-01T00:00:00", "EndDate": None,
    "Contracts": [{"ContractStartDate": "2021-02-01T00:00:00", "ContractEndDate": "2024-01-31T00:00:00",
                   "ContractOrganization": {"Id": "bf39", "NameEng": "The Swedish Energy Agency",
                                            "DisplayNameSwe": "Energimyndigheten"}}],
    "Persons": [{"PersonRoleName_sc": "Projektdeltagare",
                 "Person": {"Id": "ddfda778", "DisplayName": "Maryam Mohiti Ardakani", "IdentifierCid": ["maryamar"],
                            "OrganizationHome": [{"OrganizationId": "9c95", "TitleSwe": "Doktor"}]}}],
}
calls = []


def handler(request: httpx.Request) -> httpx.Response:
    calls.append(str(request.url))
    p = request.url.path
    if p == "/api/Publications":
        return httpx.Response(200, json={"TotalCount": 1, "Publications": [PUB]})
    if p == "/api/PublicationsConnectedToPerson":
        return httpx.Response(200, json={"TotalCount": 1, "Publications": [{**PUB, "Title": "Annan artikel"}]})
    if p.startswith("/api/CachedCompletePublication/"):
        return httpx.Response(200, json={**PUB, "Abstract": "Ett abstract."})
    if p == "/api/ProjectSearch":
        return httpx.Response(200, json={"TotalCount": 1, "Projects": [PROJECT]})
    if p == "/api/Persons":
        return httpx.Response(401, text="Authorization has been denied")
    return httpx.Response(404)


CONFIG = Config(services={n: ServiceConfig(url=f"https://{n}.example.org")
                          for n in ("api", "publications", "persons", "organizations")})


def make_app() -> ResearchApp:
    return ResearchApp(CONFIG, ResearchClient(CONFIG, transport=httpx.MockTransport(handler)))


def test_entities_render_without_errors():
    c = ResearchClient(CONFIG, transport=httpx.MockTransport(handler))
    for kind, item in [("publication", PUB), ("project", PROJECT),
                       ("person", PROJECT["Persons"][0]["Person"]), ("organization", {"Id": "x", "NameEng": "Org"})]:
        for lang in ("sv", "en"):
            assert len(E.row(kind, item, lang)) == len(E.COLUMNS[kind])
            E.render_detail(kind, item, lang, False)
            E.related(c, kind, item, lang)
    assert E.row("project", PROJECT, "sv")[2:] == ["2021-02-01", "2024-01-31"]


def test_web_url_uses_configured_base():
    assert E.web_url("publication", PUB, "en", "https://web.test") == "https://web.test/en/publication/140310"
    assert E.web_url("project", PROJECT, "sv", "https://web.test") == "https://web.test/project/?id=10010"


def test_publication_details():
    serial = {"Volume": "167", "PageStart": "270", "PageEnd": "277", "Title": None,
              "SourceSerial": {"Title": "Carbon", "Publisher": "Elsevier Ltd",
                               "Type": {"DescriptionSwe": "Tidskrift", "DescriptionEng": "Journal"}}}
    pub = {**PUB, "Source": serial, "Abstract": "Rad ett<br />rad två &amp; <em>tre</em>",
           "Conference": {"Name": "SEFI 2021", "StartDate": "2021-09-12T22:00:00", "EndDate": "2021-09-15T22:00:00"}}
    text = E.render_detail("publication", pub, "sv", True).plain
    assert "Tidskrift: Carbon" in text and "vol. 167, s. 270–277" in text and "Förlag: Elsevier Ltd" in text
    assert "Rad ett\nrad två & tre" in text
    assert "2021-09-13 – 2021-09-16" in text
    assert "Källa: Proceedings" in E.render_detail("publication", PUB, "sv", False).plain
    assert E.full_endpoint("publication", PUB) == ("publications", f"/api/CachedCompletePublication/{PUB['Id']}")
    assert E.day("2010-05-28T13:15:00") == "2010-05-28" and E.day("2022-06-02T22:00:00") == "2022-06-03"


def test_chalmers_authors_first_in_related():
    outside = {"PersonData": {"DisplayName": "Extern", "IdentifierCplPersonId": ["1"]},
               "Organizations": [{"OrganizationData": {"Id": "uni", "DisplayPathEng": "Some University"}}]}
    heinz = {"PersonData": {"DisplayName": "Andreas Heinz", "IdentifierCplPersonId": ["2"], "IdentifierCid": ["heinza"]},
             "Organizations": [{"OrganizationData": {"Id": "sub", "DisplayNameSwe": "Subatomär",
                                                     "IdentifierLdapCode": ["x"]}}]}
    pub = {"Persons": [outside] * 30 + [heinz], "AffiliatedIdsChalmers": ["sub"]}
    rel = E.related(None, "publication", pub, "sv")
    assert rel[0].label == "Publikationer av Andreas Heinz [heinza]" and rel[0].chalmers
    assert not rel[2].chalmers and len([r for r in rel if "Extern" in r.label]) == 14
    text = E.render_detail("publication", pub, "sv", True)
    assert "Författare (31, varav 1 Chalmers)" in text.plain and "Andreas Heinz [heinza]" in text.plain
    assert [text.plain[s.start:s.end] for s in text.spans if s.style == E.CHALMERS_STYLE] == ["Andreas Heinz"]
    # Sökträffar saknar AffiliatedIdsChalmers: då avgör sökvägen
    assert E.is_chalmers_org({"DisplayPathSwe": "Chalmers, Fysik"}, set())


def test_sort_items():
    pubs = [{"Year": 2010}, {"Year": None}, {"Year": 2023}, {"Year": "2015"}]
    assert [p["Year"] for p in E.sort_items("publication", pubs)] == [2023, "2015", 2010, None]
    ended = lambda e: {"Contracts": [{"ContractEndDate": e}]}
    projs = [ended("2020-01-01T00:00:00"), {"EndDate": None}, ended("2026-06-30T00:00:00")]
    assert [E.project_span(p)[1] for p in E.sort_items("project", projs)] == ["2026-06-30", "2020-01-01", ""]


def test_fit_widths_fill_available_space():
    for kind in ("publication", "project"):
        for total in (88, 160):
            w = E.fit_widths(kind, total)
            assert sum(w) + 2 * len(w) + 2 == total
            assert all(x >= m for x, m in zip(w, E.WIDTHS[kind]) if m)
    assert E.fit_widths("publication", 30) == [5, 16, 42, 10]  # smalt fönster: minsta bredder


async def test_layout_toggle():
    app = make_app()
    async with app.run_test(size=(160, 40)) as pilot:
        await pilot.press(*"homogenization", "enter")
        await pilot.pause(0.3)
        table = app.query_one("#results")
        narrow = table.ordered_columns[2].width
        assert narrow == E.fit_widths("publication", 88)[2]
        await pilot.press("v")
        await pilot.pause(0.1)
        assert app.query_one("#main").has_class("stacked")
        assert table.ordered_columns[2].width == E.fit_widths("publication", 160)[2] > narrow
        assert table.size.width == 160 and app.query_one("#detailbox").region.y > table.region.y
        await pilot.press("v")
        await pilot.pause(0.1)
        assert not app.query_one("#main").has_class("stacked")
        assert table.ordered_columns[2].width == narrow


async def test_search_enter_related_back():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.press(*"homogenization", "enter")
        await pilot.pause(0.3)
        table = app.query_one("#results")
        assert table.row_count == 1

        await pilot.press("enter")           # hämta hela posten
        await pilot.pause(0.3)
        assert any("/api/CachedCompletePublication/" in u for u in calls)
        assert "Ett abstract." in str(app.query_one("#detail").render())

        await pilot.press("r")               # relaterat-meny
        await pilot.pause(0.2)
        assert isinstance(app.screen, RelatedMenu)
        await pilot.press("enter")           # första alternativet: publikationer av författare 1
        await pilot.pause(0.3)
        assert app.view.title.startswith("Publikationer av")
        assert app.view.items[0]["Title"] == "Annan artikel"
        assert any("cplPersonId=121851" in u and "sort=Year&sortOrder=desc" in u for u in calls)

        await pilot.press("escape")          # tillbaka
        await pilot.pause(0.2)
        assert app.view.title == 'Sök "homogenization"'


async def test_projects_tab_and_language_toggle():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.press("escape", "2")  # esc → fokus på lista, 2 → projekt (fokuserar sökfältet)
        await pilot.press(*"energy", "enter")
        await pilot.pause(0.3)
        assert app.view.kind == "project" and app.query_one("#results").row_count == 1
        assert any("ProjectSearch" in u and "sort=EndDate&sortOrder=desc" in u for u in calls)
        assert "Modulära" in str(app.query_one("#results").get_row_at(0)[1])
        await pilot.press("l")
        assert "Modular Control" in str(app.query_one("#results").get_row_at(0)[1])


async def test_login_required_is_explained():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.press("escape", "3")
        await pilot.press(*"larsson", "enter")
        await pilot.pause(0.3)
        assert "kräver inloggning" in app.message
        assert "inställningsfilen" in app.message


async def test_loading_indicator_while_fetching():
    import asyncio
    from research_tui.app import SPINNER, ViewState

    gate = asyncio.Event()

    async def slow(start):
        await gate.wait()
        return [PUB], None

    app = make_app()
    async with app.run_test() as pilot:
        app.open_view(ViewState("publication", "Långsam", slow))
        await pilot.pause(0.3)
        status = str(app.query_one("#status").render())
        assert status[0] in SPINNER and "Hämtar Långsam" in status
        assert app.query_one("#results").loading                    # prickar över listan
        await pilot.pause(1.0)
        assert "(1 s)" in str(app.query_one("#status").render())    # visar hur länge det pågått

        # En ny sökning avbryter den långsamma; indikatorn ska följa den nya och sedan försvinna
        await pilot.press("slash", *"homogenization", "enter")
        await pilot.pause(0.4)
        assert not app._busy and not app.query_one("#results").loading
        assert str(app.query_one("#status").render())[0] not in SPINNER
        assert app.view.items and app.view.items[0]["Title"].startswith("Investigation")
        gate.set()


@pytest.mark.parametrize(
    "pasted, expected",
    [
        ("", None),
        ("   ", None),
        ('"C:\\Users\\a b\\Downloads\\config.toml"', "C:\\Users\\a b\\Downloads\\config.toml"),
        ("/Users/a\\ b/Downloads/config.toml ", "/Users/a b/Downloads/config.toml"),
        ("'/tmp/x y/config.toml'", "/tmp/x y/config.toml"),
    ],
)
def test_dropped_path(pasted, expected):
    from research_tui import app as A

    posix = "\\" not in (expected or "")
    result = A._dropped_path(pasted, posix=posix)
    assert (None if result is None else str(result)) == (None if expected is None else str(Path(expected)))
