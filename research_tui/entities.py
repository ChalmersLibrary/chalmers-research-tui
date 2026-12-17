"""Hur varje entitetstyp hämtas, visas i listor och detaljvy, och vad den är relaterad till.

Ren logik utan UI, så att den går att testa separat. Fältnamnen kommer från de
faktiska svaren från Research-tjänsterna (test). Där formen är okänd (Persons och
Organizations kräver inloggning) är koden medvetet tolerant.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from rich.text import Text

from .client import ResearchClient

PAGE = 50
KINDS = ["publication", "project", "person", "organization"]
KIND_LABEL = {
    "publication": "Publikationer",
    "project": "Projekt",
    "person": "Personer",
    "organization": "Organisationer",
    "event": "Historik",
}
COLUMNS = {
    "publication": ["År", "Typ", "Titel", "Författare"],
    "project": ["ID", "Titel", "Start", "Slut"],
    "person": ["Namn", "CID", "ORCID", "Titel/enhet"],
    "organization": ["Namn", "Sökväg", "Typ"],
    "event": ["Tid", "Källa", "Typ", "Vem", "Beskrivning"],
}

# Kolumnbredder; för publikationer och projekt är de minsta bredder som fit_widths utgår från
# (None = efter innehållet)
WIDTHS = {
    "publication": [5, 16, 42, None],
    "project": [6, 52, 10, 10],
    "person": [26, 10, 20, None],
    "organization": [36, 50, None],
    "event": [19, 10, 9, 16, 30],
}


def fit_widths(kind: str, total: int) -> list[int | None]:
    """Kolumnbredder för en lista som är `total` tecken bred: titeln (och författarna) får det
    som blir över, men aldrig mindre än i WIDTHS."""
    base = WIDTHS[kind]
    free = total - 2 * len(base) - 2  # 1 tecken utfyllnad per sida och kolumn, plus rullningslist
    if kind == "publication":
        rest = max(free - base[0] - base[1], base[2])
        title = max(rest * 3 // 5, base[2])
        return [base[0], base[1], title, max(rest - title, 10)]
    if kind == "project":
        return [base[0], max(free - base[0] - base[2] - base[3], base[1]), base[2], base[3]]
    if kind == "event":
        return [*base[:4], max(free - sum(base[:4]), base[4])]
    return base


# Serversortering för sökning och sidindelade listor (fältnamnen provade mot testtjänsterna)
SORT = {
    "publication": {"sort": "Year", "sortOrder": "desc"},
    "project": {"sort": "EndDate", "sortOrder": "desc"},
}

# (total antal träffar eller None om allt redan är hämtat) hör ihop med listan
Loader = Callable[[int], Awaitable[tuple[list[dict], "int | None"]]]


@dataclass
class Related:
    label: str
    kind: str
    title: str
    loader: Loader
    chalmers: bool = False


# Stil för Chalmers-anknutna författare och enheter (cyan används redan för rubriker)
CHALMERS_STYLE = "bold green"


# --------------------------------------------------------------------------- hjälpare

def loc(d: dict | None, lang: str, *bases: str) -> str:
    """Första icke-tomma värdet av <bas>Swe/<bas>Eng i vald språkordning."""
    if not isinstance(d, dict):
        return ""
    order = ("Swe", "Eng") if lang == "sv" else ("Eng", "Swe")
    for base in bases:
        for suffix in order:
            v = d.get(base + suffix)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return ""


def first(d: dict, key: str) -> str:
    v = d.get(key)
    if isinstance(v, list) and v:
        return str(v[0])
    return ""


def date(s: Any) -> str:
    if not isinstance(s, str) or s.startswith("0001"):
        return ""
    return s[:10]


def _list_from(data: Any, *keys: str) -> tuple[list[dict], "int | None"]:
    if isinstance(data, list):
        return data, None
    if isinstance(data, dict):
        for k in keys:
            if isinstance(data.get(k), list):
                return data[k], data.get("TotalCount")
        for v in data.values():  # okänd form: ta första listan
            if isinstance(v, list):
                return v, data.get("TotalCount")
    return [], None


def person_name(p: dict) -> str:
    return (
        p.get("DisplayName")
        or " ".join(x for x in (p.get("FirstName"), p.get("LastName")) if x)
        or "(namnlös)"
    )


def project_title(p: dict, lang: str) -> str:
    t = loc(p, lang, "ProjectTitle")
    if t:
        return t
    for k, v in p.items():  # SimpleProjectMetadata: okänd fältnamn, gissa
        if "title" in k.lower() and isinstance(v, str) and v:
            return v
    return "(utan titel)"


def project_span(p: dict) -> tuple[str, str]:
    contracts = p.get("Contracts") or []
    starts = [date(c.get("ContractStartDate")) for c in contracts]
    ends = [date(c.get("ContractEndDate")) for c in contracts]
    start = min((s for s in starts if s), default="") or date(p.get("StartDate"))
    end = max((e for e in ends if e), default="") or date(p.get("EndDate"))
    return start, end


def sort_items(kind: str, items: list[dict]) -> list[dict]:
    """För listor som hämtas hela (utan sort i API:t): samma ordning som SORT, poster utan värde sist."""
    if kind == "publication":
        return sorted(items, key=lambda d: str(d.get("Year") or ""), reverse=True)
    if kind == "project":
        return sorted(items, key=lambda d: project_span(d)[1], reverse=True)
    if kind == "event":
        from .history import sort_events
        return sort_events(items)
    return items


def org_name(o: dict, lang: str) -> str:
    return loc(o, lang, "DisplayName", "Name") or "(namnlös enhet)"


def chalmers_ids(pub: dict) -> set[str]:
    """Enheter som publikationen räknar som Chalmers-anknutna. Finns bara i den fullständiga posten."""
    return set(pub.get("AffiliatedIdsChalmers") or [])


def is_chalmers_org(o: dict, affiliated: set[str]) -> bool:
    # Sökträffar saknar AffiliatedIdsChalmers; där stämmer sökvägens första led (90 av 91 i testdatan)
    if affiliated:
        return o.get("Id") in affiliated
    return any((o.get(k) or "").startswith("Chalmers") for k in ("DisplayPathSwe", "DisplayPathEng"))


def is_chalmers_author(p: dict, affiliated: set[str]) -> bool:
    return any(is_chalmers_org(o.get("OrganizationData") or {}, affiliated) for o in p.get("Organizations") or [])


# --------------------------------------------------------------------------- laddare

def search_loader(c: ResearchClient, kind: str, query: str) -> Loader:
    async def load(start: int):
        if kind == "publication":
            data = await c.get("publications", "/api/Publications", query=query, max=PAGE, start=start,
                               **SORT["publication"])
            return _list_from(data, "Publications")
        if kind == "project":
            data = await c.get("api", "/api/ProjectSearch", query=query, max=PAGE, start=start, **SORT["project"])
            return _list_from(data, "Projects")
        if kind == "person":
            data = await c.get("persons", "/api/Persons", query=query, maxCount=PAGE, start=start)
            return _list_from(data, "Persons")
        data = await c.get("organizations", "/api/Organizations", query=query, max=PAGE, start=start)
        return _list_from(data, "Organizations")

    return load


def paged(c: ResearchClient, service: str, path: str, key: str, **params: Any) -> Loader:
    async def load(start: int):
        return _list_from(await c.get(service, path, max=PAGE, start=start, **SORT["publication"], **params), key)

    return load


def whole(c: ResearchClient, service: str, path: str, *keys: str, **params: Any) -> Loader:
    async def load(start: int):
        items, _ = _list_from(await c.get(service, path, **params), *keys)
        return items, None

    return load


def single(item: dict) -> Loader:
    return listed([item])


def listed(items: list[dict]) -> Loader:
    async def load(start: int):
        return list(items), None

    return load


def empty() -> Loader:
    async def load(start: int):
        return [], None

    return load


# --------------------------------------------------------------------------- listrader

def row(kind: str, d: dict, lang: str, wide: bool = False) -> list:
    if kind == "event":
        from .history import row as event_row
        return event_row(d, lang)
    if kind == "publication":
        authors = [person_name(p.get("PersonData") or {}) for p in d.get("Persons") or []]
        n = 10 if wide else 3
        a = ", ".join(authors[:n]) + (" m.fl." if len(authors) > n else "")
        return [
            str(d.get("Year") or ""),
            loc(d.get("PublicationType"), lang, "Name"),
            d.get("Title") or "(utan titel)",
            a,
        ]
    if kind == "project":
        s, e = project_span(d)
        return [str(d.get("ID") or d.get("Id") or ""), project_title(d, lang), s, e]
    if kind == "person":
        home = (d.get("OrganizationHome") or [{}])[0]
        where = loc(home, lang, "Title") or loc(home.get("OrganizationData"), lang, "DisplayName", "Name")
        return [person_name(d), first(d, "IdentifierCid"), first(d, "IdentifierOrcid"), where]
    types = ", ".join(loc(t, lang, "Name") for t in d.get("OrganizationTypes") or [])
    return [org_name(d, lang), loc(d, lang, "DisplayPath"), types]


# --------------------------------------------------------------------------- detaljvy

def _kv(t: Text, label: str, value: Any) -> None:
    if value in (None, "", [], {}):
        return
    t.append(f"{label}: ", style="dim")
    t.append(f"{value}\n")


def _heading(t: Text, label: str) -> None:
    t.append(f"\n{label}\n", style="bold cyan")


def _extras(t: Text, d: dict, shown: set[str]) -> None:
    rest = [
        (k, v)
        for k, v in d.items()
        if k not in shown and isinstance(v, (str, int, float, bool)) and v not in ("", None) and v is not False
    ]
    if rest:
        _heading(t, "Övriga fält")
        for k, v in rest[:25]:
            _kv(t, k, v)


def strip_html(s: Any) -> str:
    """Sammanfattningar innehåller enstaka <br>, <strong> och <em>: radbryt på <br>, släng resten."""
    if not isinstance(s, str):
        return ""
    s = re.sub(r"<\s*br\s*/?\s*>", "\n", s, flags=re.I)
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def ident(d: dict, typ: str) -> str:
    """Värden ur listan Identifiers med en viss typ (DOI, WOS_ID, ISSN …), kommaseparerade."""
    vals = [i.get("Value") for i in d.get("Identifiers") or [] if (i.get("Type") or {}).get("Value") == typ]
    return ", ".join(dict.fromkeys(v for v in vals if v))


def day(s: Any) -> str:
    """Datum ur en tidsstämpel. Nyare poster lagrar svensk midnatt i UTC (2021-09-12T22:00 = den 13:e),
    äldre CPL-importer lokal tid (13:15), så 22 och 23 räknas som nästa dag och allt annat som samma."""
    if not isinstance(s, str) or s.startswith("0001"):
        return ""
    try:
        t = datetime.fromisoformat(s.rstrip("Z"))
    except ValueError:
        return s[:10]
    return (t + timedelta(days=1) if t.hour >= 22 else t).date().isoformat()


def pub_source(d: dict, lang: str) -> tuple[str, str]:
    """(etikett, värde) för var publikationen ingår: tidskriftens namn, annars källans titel."""
    src = d.get("Source") or {}
    serial = src.get("SourceSerial") or {}
    if serial.get("Title"):
        return loc(serial.get("Type"), lang, "Description") or "Källa", serial["Title"]
    return "Källa", src.get("Title") or ""


def _citation(src: dict) -> str:
    parts = []
    if src.get("Volume"):
        parts.append(f"vol. {src['Volume']}")
    if src.get("Issue"):
        parts.append(f"nr {src['Issue']}")
    pages = "–".join(x for x in (src.get("PageStart"), src.get("PageEnd")) if x)
    if pages:
        parts.append(f"s. {pages}")
    if src.get("ArticleNo"):
        parts.append(f"art.nr {src['ArticleNo']}")
    return ", ".join(parts)


def _link(url: str, base: str) -> str:
    return url if "://" in url or not base else f"{base}/{url.lstrip('/')}"


def _render_publication(t: Text, d: dict, lang: str, base: str) -> set[str]:
    t.append((d.get("Title") or "(utan titel)") + "\n", style="bold")
    meta = [str(d.get("Year") or ""), loc(d.get("PublicationType"), lang, "Name"), loc(d.get("Language"), lang, "Name")]
    t.append(" · ".join(x for x in meta if x) + "\n", style="dim")
    _kv(t, "Typ (annan)", d.get("PublicationTypeOther"))

    src = d.get("Source") or {}
    serial = src.get("SourceSerial") or {}
    label, value = pub_source(d, lang)
    _kv(t, label, value)
    _kv(t, "Volym/sidor", _citation(src))
    _kv(t, "ISSN", ", ".join(x for x in (ident(serial, "ISSN"), ident(serial, "EISSN")) if x))
    publishers = [org_name(o.get("OrganizationData") or {}, lang) for o in d.get("Organizations") or []
                  if (o.get("Role") or {}).get("NameEng") == "Publisher"]
    _kv(t, "Förlag", "; ".join(dict.fromkeys(x for x in [*publishers, serial.get("Publisher")] if x)))
    _kv(t, "Omfång", f"{d['Extent']} s." if d.get("Extent") else "")

    conf = d.get("Conference") or {}
    if conf.get("Name"):
        where = ", ".join(x for x in (conf.get("City"), loc(conf.get("Country"), lang, "Name")) if x)
        when = " – ".join(dict.fromkeys(x for x in (day(conf.get("StartDate")), day(conf.get("EndDate"))) if x))
        _kv(t, "Konferens", "  ".join(x for x in (conf["Name"], where, when) if x))
    for s in d.get("Series") or []:
        item = s.get("SerialItem") or {}
        _kv(t, "Serie", " ".join(x for x in (loc(item, lang, "Title"), s.get("SerialNumber")) if x))

    if d.get("DispDate") or d.get("DispPlace"):
        # Bara datum, som på webben: klockslaget är UTC i nyare poster och lokal tid i äldre
        _kv(t, "Disputation", ", ".join(x for x in (day(d.get("DispDate")), d.get("DispPlace")) if x))
        _kv(t, "Opponent", d.get("DispOpponent"))
        _kv(t, "Länk", d.get("DispUri"))

    _kv(t, "DOI", ", ".join(d.get("IdentifierDoi") or []))
    _kv(t, "Research-ID", first(d, "IdentifierCplPubid"))
    _kv(t, "Scopus", first(d, "IdentifierScopusId"))
    _kv(t, "Web of Science", ident(d, "WOS_ID"))
    _kv(t, "PubMed", first(d, "IdentifierPubmedId"))
    _kv(t, "ISBN", ", ".join(d.get("IdentifierIsbn") or []))

    abstract = strip_html(d.get("Abstract"))
    if abstract:
        _heading(t, "Sammanfattning")
        t.append(abstract + "\n")
    popular = strip_html(loc(d, lang, "PopularDescription"))
    if popular:
        _heading(t, "Populärvetenskaplig beskrivning")
        t.append(popular + "\n")

    keywords = [k.get("Value", "").strip() for k in d.get("Keywords") or []]
    if any(keywords):
        _heading(t, "Nyckelord")
        t.append(", ".join(k for k in keywords if k) + "\n")

    groups: dict[str, list[str]] = {}
    for c in d.get("Categories") or []:
        groups.setdefault(loc(c.get("Type"), lang, "Name"), []).append(loc(c, lang, "Name"))
    if groups:
        _heading(t, "Ämnen och områden")
        for typ, names in groups.items():
            if typ:
                t.append(f"  {typ}\n", style="dim")
            t.append(f"    {', '.join(n for n in names if n)}\n")

    persons = sorted(d.get("Persons") or [], key=lambda p: p.get("Order") or 0)
    affiliated = chalmers_ids(d)
    n_chalmers = sum(is_chalmers_author(p, affiliated) for p in persons)
    _heading(t, f"Författare ({len(persons)}, varav {n_chalmers} Chalmers)" if len(persons) > 1 else "Författare")
    for p in persons:
        pd = p.get("PersonData") or {}
        role = p.get("Role") or {}
        orgs = [loc(o.get("OrganizationData"), lang, "DisplayName") for o in p.get("Organizations") or []]
        t.append("  ")
        t.append(person_name(pd), style=CHALMERS_STYLE if is_chalmers_author(p, affiliated) else "")
        if first(pd, "IdentifierCid"):
            t.append(f" [{first(pd, 'IdentifierCid')}]", style="dim")
        if role.get("NameEng") not in (None, "Author"):
            t.append(f" ({loc(role, lang, 'Name').lower()})")
        if orgs:
            t.append(f"  – {'; '.join(x for x in orgs if x)}", style="dim")
        t.append("\n")

    if d.get("Project"):
        _heading(t, "Projekt")
        for p in d["Project"]:
            pd = p.get("ProjectData") or {}
            t.append(f"  {project_title(pd, lang)}")
            t.append(f"  ({pd.get('ID') or p.get('ChalmersResearchProjectId') or ''})\n", style="dim")
    papers = d.get("CachedIncludedPapers") or []
    if papers or d.get("IncludedManuscripts"):
        _heading(t, "Ingående artiklar")
        for p in papers:
            t.append(f"  {p.get('Year') or '    '}  ", style="dim")
            t.append(f"{p.get('Title') or '(utan titel)'}\n")
        for m in sorted(d.get("IncludedManuscripts") or [], key=lambda m: m.get("Order") or 0):
            t.append("  manus ", style="dim")
            t.append(f"{m.get('Title') or ''}\n")
    if d.get("Datasets"):
        _heading(t, "Dataset")
        for ds in d["Datasets"]:
            t.append(f"  {ds.get('Title') or ''}")
            if ident(ds, "DOI"):
                t.append(f"  doi:{ident(ds, 'DOI')}", style="dim")
            t.append("\n")
    if d.get("DataObjects"):
        _heading(t, "Fulltext och länkar")
        for o in d["DataObjects"]:
            typ = loc(o.get("DataObjectType"), lang, "Name") or "Länk"
            flags = " · ".join(x for x in ("open access" if o.get("IsOpenAccess") else "",
                                           f"embargo till {date(o['EmbargoDate'])}" if o.get("EmbargoDate") else "") if x)
            t.append(f"  {typ}" + (f" ({flags})" if flags else "") + ": ", style="dim")
            t.append(f"{_link(o.get('Url') or '', base)}\n")

    return {"Title", "Year", "Id", "Abstract", "Extent", "PublicationTypeOther", "DetailsUrlSwe", "DetailsUrlEng",
            "DispDate", "DispDateEnd", "DispPlace", "DispOpponent", "DispUri", "PopularDescriptionSwe",
            "PopularDescriptionEng", "HasPersons", "HasOrganizations"}


def render_detail(kind: str, d: dict, lang: str, is_full: bool, base: str = "") -> Text:
    if kind == "event":
        from .history import render
        return render(d, lang)
    t = Text()
    shown: set[str] = set()
    hint = "" if is_full else "\nTryck Enter för att hämta hela posten."

    if kind == "publication":
        shown |= _render_publication(t, d, lang, base)
    elif kind == "project":
        t.append(project_title(d, lang) + "\n", style="bold")
        s, e = project_span(d)
        t.append(f"{s} – {e}\n", style="dim")
        desc = loc(d, lang, "ProjectDescription")
        if desc:
            t.append(f"\n{desc}\n")
        _heading(t, "Finansiering")
        for c in d.get("Contracts") or []:
            who = org_name(c.get("ContractOrganization") or {}, lang)
            amount = c.get("ContractAmount")
            t.append(f"  {who}")
            if amount:
                t.append(f"  {amount} {c.get('ContractCurrencyCode') or ''}", style="dim")
            t.append("\n")
        _heading(t, "Deltagare")
        for p in d.get("Persons") or []:
            role = p.get("PersonRoleName_sc" if lang == "sv" else "PersonRoleName_en") or ""
            t.append(f"  {person_name(p.get('Person') or {})}")
            if role:
                t.append(f"  – {role}", style="dim")
            t.append("\n")
        shown |= {"ID"}
    elif kind == "person":
        t.append(person_name(d) + "\n", style="bold")
        _kv(t, "CID", first(d, "IdentifierCid"))
        _kv(t, "ORCID", first(d, "IdentifierOrcid"))
        if d.get("OrganizationHome"):
            _heading(t, "Tillhörighet")
            for h in d["OrganizationHome"]:
                name = loc(h.get("OrganizationData"), lang, "DisplayName", "Name") or h.get("OrganizationId", "")
                t.append(f"  {loc(h, lang, 'Title')}  {name}  ", style="")
                t.append(f"{date(h.get('StartDate'))} – {date(h.get('EndDate'))}\n", style="dim")
        if d.get("Identifiers"):
            _heading(t, "Identifierare")
            for i in d["Identifiers"][:10]:
                _kv(t, (i.get("Type") or {}).get("Value", "?"), i.get("Value"))
        shown |= {"Id", "FirstName", "LastName", "DisplayName"}
    else:
        t.append(org_name(d, lang) + "\n", style="bold")
        _kv(t, "Sökväg", loc(d, lang, "DisplayPath"))
        _kv(t, "Typ", ", ".join(loc(x, lang, "Name") for x in d.get("OrganizationTypes") or []))
        _kv(t, "Ort", ", ".join(x for x in (d.get("City"), d.get("Country")) if x))
        _kv(t, "LDAP-kod", first(d, "IdentifierLdapCode"))
        if d.get("Identifiers"):
            _heading(t, "Identifierare")
            for i in d["Identifiers"][:10]:
                _kv(t, (i.get("Type") or {}).get("Value", "?"), i.get("Value"))
        shown |= {"Id"}

    _extras(t, d, shown)
    if hint:
        t.append(hint, style="italic dim")
    return t


# --------------------------------------------------------------------------- relaterat

def related(c: ResearchClient, kind: str, d: dict, lang: str) -> list[Related]:
    out: list[Related] = []
    if kind == "publication":
        seen: set[str] = set()
        affiliated = chalmers_ids(d)
        persons = d.get("Persons") or []
        # Alla Chalmersförfattare först, oavsett plats i listan; övriga fyller på upp till 15
        chalmers = [p for p in persons if is_chalmers_author(p, affiliated)]
        others = [p for p in persons if not is_chalmers_author(p, affiliated)]
        for p in chalmers + others[:max(0, 15 - len(chalmers))]:
            pd = p.get("PersonData") or {}
            name = person_name(pd)
            if first(pd, "IdentifierCplPersonId"):
                params = {"cplPersonId": first(pd, "IdentifierCplPersonId")}
            elif first(pd, "IdentifierOrcid"):
                params = {"orcid": first(pd, "IdentifierOrcid")}
            else:
                continue
            cid = first(pd, "IdentifierCid")
            out.append(Related(
                f"Publikationer av {name}" + (f" [{cid}]" if cid else ""), "publication",
                f"Publikationer av {name}",
                paged(c, "publications", "/api/PublicationsConnectedToPerson", "Publications", **params),
                chalmers=is_chalmers_author(p, affiliated),
            ))
            for o in p.get("Organizations") or []:
                od = o.get("OrganizationData") or {}
                code = first(od, "IdentifierLdapCode")
                if code and code not in seen:
                    seen.add(code)
                    on = loc(od, lang, "DisplayName")
                    out.append(Related(
                        f"Publikationer från {on}", "publication", f"Publikationer från {on}",
                        paged(c, "publications", "/api/PublicationsConnectedToOrganization",
                              "Publications", ldapCode=code, recursiveSearch="true"),
                        chalmers=is_chalmers_org(od, affiliated),
                    ))
        for p in d.get("Project") or []:
            pd = p.get("ProjectData") or {}
            if pd.get("ID"):
                title = project_title(pd, lang)
                out.append(Related(f"Projekt: {title}", "project", title, single(pd)))
        if d.get("CachedIncludedPapers"):
            papers = d["CachedIncludedPapers"]
            out.append(Related(f"Ingående artiklar ({len(papers)})", "publication",
                               f"Ingår i {d.get('Title') or ''}", listed(papers)))
        if c is not None and c.config.logs and d.get("Id"):
            out.append(history_related(c, "publication", d, lang))
    elif kind == "project":
        for p in (d.get("Persons") or [])[:10]:
            pe = p.get("Person") or {}
            name = person_name(pe)
            out.append(Related(f"Person: {name}", "person", name, single(pe)))
            if pe.get("Id"):
                out.append(Related(
                    f"Publikationer av {name}", "publication", f"Publikationer av {name}",
                    paged(c, "publications", "/api/PublicationsConnectedToPerson", "Publications",
                          personId=pe["Id"]),
                ))
        for ct in (d.get("Contracts") or [])[:5]:
            co = ct.get("ContractOrganization")
            if co:
                out.append(Related(f"Finansiär: {org_name(co, lang)}", "organization",
                                   org_name(co, lang), single(co)))
        if c is not None and (d.get("ID") or d.get("Id")):
            out.append(history_related(c, "project", d, lang))
    elif kind == "person":
        pid = d.get("Id")
        if pid:
            out.append(Related("Publikationer", "publication", f"Publikationer av {person_name(d)}",
                               paged(c, "publications", "/api/PublicationsConnectedToPerson",
                                     "Publications", personId=pid)))
            out.append(Related("Projekt", "project", f"Projekt för {person_name(d)}",
                               whole(c, "api", "/api/ProjectsConnectedToPerson", personId=pid)))
        for h in (d.get("OrganizationHome") or [])[:6]:
            oid = h.get("OrganizationId")
            if oid:
                nm = loc(h.get("OrganizationData"), lang, "DisplayName", "Name") or oid[:8]
                out.append(Related(f"Enhet: {nm}", "organization", nm,
                                   whole(c, "organizations", f"/api/Organizations/{oid}")))
    else:
        oid = d.get("Id")
        if oid:
            nm = org_name(d, lang)
            out.append(Related("Publikationer", "publication", f"Publikationer från {nm}",
                               paged(c, "publications", "/api/PublicationsConnectedToOrganization",
                                     "Publications", organizationId=oid, recursiveSearch="true")))
            out.append(Related("Projekt", "project", f"Projekt för {nm}",
                               whole(c, "api", "/api/ProjectsConnectedToOrganization", organizationId=oid)))
            out.append(Related("Personer", "person", f"Personer vid {nm}",
                               whole(c, "persons", f"/api/PersonsConnectedToOrganization/{oid}")))
            out.append(Related("Underenheter", "organization", f"Underenheter till {nm}",
                               whole(c, "organizations", f"/api/OrganizationChildrenMinimalData/{oid}")))
    return out


def history_related(c: ResearchClient, kind: str, d: dict, lang: str) -> Related:
    """Historik för en publikation (händelseindex och loggar) eller ett projekt (api-tjänstens
    historik, och loggar om [services.logs] är inställd)."""
    if kind == "project":
        from .project_history import history_loader
        title = project_title(d, lang)
        label = "Historik: ändringar och loggar" if c.config.logs else "Historik: ändringar"
    else:
        from .history import history_loader
        title = d.get("Title") or "(utan titel)"
        label = "Historik: ändringar och loggar"
    return Related(label, "event", f"Historik: {title[:40]}{'…' if len(title) > 40 else ''}",
                   history_loader(c, d, lang))


# --------------------------------------------------------------------------- övrigt

def full_endpoint(kind: str, d: dict) -> tuple[str, str] | None:
    """Tjänst och sökväg för att hämta hela posten, om id finns."""
    if kind == "publication" and d.get("Id"):
        return "publications", f"/api/CachedCompletePublication/{d['Id']}"
    if kind == "project" and (d.get("ID") or d.get("Id")):
        return "api", f"/api/Projects/{d.get('ID') or d.get('Id')}"
    if kind == "person" and d.get("Id"):
        return "persons", f"/api/CompletePersons/{d['Id']}"
    if kind == "organization" and d.get("Id"):
        return "organizations", f"/api/Organizations/{d['Id']}"
    return None


def primary_id(kind: str, d: dict) -> str:
    if kind == "event":
        from .history import primary_id as event_id
        return event_id(d)
    if kind == "publication":
        return first(d, "IdentifierCplPubid") or str(d.get("Id") or "")
    if kind == "project":
        return str(d.get("ID") or d.get("Id") or "")
    if kind == "person":
        return first(d, "IdentifierCid") or str(d.get("Id") or "")
    return str(d.get("Id") or "")


def web_url(kind: str, d: dict, lang: str, base: str) -> str:
    if kind == "publication":
        url = d.get("DetailsUrlSwe" if lang == "sv" else "DetailsUrlEng") or d.get("DetailsUrlEng") or ""
        if not url:
            return ""
        # Dokumentets adress pekar på produktionssajten; behåll bara sökvägen och använd konfigurerad bas
        parts = urlsplit(url)
        return f"{base}{parts.path}" + (f"?{parts.query}" if parts.query else "")
    if kind == "project" and (d.get("ID") or d.get("Id")):
        prefix = "" if lang == "sv" else "/en"
        return f"{base}{prefix}/project/?id={d.get('ID') or d.get('Id')}"
    return ""
