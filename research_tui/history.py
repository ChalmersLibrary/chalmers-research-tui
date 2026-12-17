"""Historik för en publikation: ändringar ur händelseindexet och loggrader ur logstash, i en lista.

Händelseindexet sparar hela posten vid varje händelse (create, update, validate, delete), inte
vad som ändrats. Ändringarna räknas här fram mot föregående hela version. Vissa händelser har
bara en del av posten (t.ex. bara Source när en tidskrift ändras) eller ingen data alls
(återskapade händelser); de visas som de är och används inte som jämförelsebas.

Listor i posten får nya Id vid varje sparning. Därför jämförs innehållet utan Id och tidsstämplar,
annars skulle varje sparning se ut att byta ut alla identifierare, kategorier och författare.

Loggarna har inget eget fält för publikationen (Session.PublicationId är alltid nollor), så de
hittas på publikationens GUID, pubid och lagrade filers id i meddelandetexten.
"""
from __future__ import annotations

import asyncio
import difflib
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from rich.text import Text

from . import entities as E
from .client import ApiError, ResearchClient

COLUMNS = ["Tid", "Källa", "Typ", "Vem", "Beskrivning"]
WIDTHS = [19, 10, 9, 16, None]
MAX_EVENTS = 2000
MAX_LOGS = 500

EVENT_LABEL = {"create": "skapad", "update": "ändrad", "validate": "validerad", "delete": "borttagen"}
LEVEL_STYLE = {"Error": "bold red", "Warning": "yellow", "Debug": "dim"}
EDIT_STYLE = {"create": "green", "delete": "red", "validate": "cyan"}

# Bokföring som ändras vid varje sparning, eller som härleds ur andra fält
IGNORED = {"Id", "CreatedBy", "CreatedDate", "UpdatedBy", "UpdatedDate", "ValidatedBy", "ValidatedDate",
           "LatestEventDate", "DetailsUrlEng", "DetailsUrlSwe", "HasPersons", "HasOrganizations",
           "CachedIncludedPapers", "AffiliatedIdsChalmers"}
# Inne i fälten: id:n för kopplingsrader och tidsstämplar, som byts ut utan att innehållet ändras
VOLATILE = {"Id", "CreatedAt", "CreatedBy", "UpdatedAt", "UpdatedBy", "CreatedDate", "UpdatedDate",
            "ModifiedDate", "ModifiedBy", "MetaOperation", "VerificationMailSent", "LegacyRoleId",
            "LegacyLanguageId", "LegacyPublicationTypeId", "LegacyOrganizationTypeId", "Prio", "IsActive"}

FIELD_LABEL = {
    "Title": "Titel", "Year": "År", "Abstract": "Sammanfattning", "Keywords": "Nyckelord",
    "Categories": "Ämnen och områden", "Identifiers": "Identifierare", "DataObjects": "Fulltext och länkar",
    "Organizations": "Organisationer", "Persons": "Författare", "Project": "Projekt", "Source": "Källa",
    "Conference": "Konferens", "Language": "Språk", "PublicationType": "Publikationstyp",
    "PublicationTypeOther": "Typ (annan)", "Series": "Serie", "IsDraft": "Utkast", "IsDeleted": "Borttagen",
    "NeedsAttention": "Behöver åtgärd", "InternalNotes": "Interna anteckningar",
    "PopularDescriptionSwe": "Populärvetenskaplig beskrivning (sv)",
    "PopularDescriptionEng": "Populärvetenskaplig beskrivning (en)", "Datasets": "Dataset",
    "IncludedPapers": "Ingående artiklar", "IncludedPapersLegacy": "Ingående artiklar (äldre)",
    "IncludedManuscripts": "Ingående manus", "PossibleDuplicates": "Möjliga dubbletter",
    "Replacing": "Ersätter", "ReplacedById": "Ersatt av", "Extent": "Omfång", "Patent": "Patent",
    "DispDate": "Disputation", "DispDateEnd": "Disputation slut", "DispUri": "Disputationslänk", "DispPlace": "Disputationsplats", "DispOpponent": "Opponent",
    "IsImported": "Importerad", "HasImportErrors": "Importfel",
}
PATH_LABEL = {
    **FIELD_LABEL, "SourceSerial": "tidskrift", "Publisher": "förlag", "Volume": "volym", "Issue": "nummer",
    "PageStart": "första sida", "PageEnd": "sista sida", "ArticleNo": "artikelnr", "Identifiers": "identifierare",
    "Country": "land", "City": "ort", "Type": "typ", "IsOpenAccess": "open access", "Name": "namn",
    "IsPeerReviewed": "referentgranskad", "PublishDate": "publiceringsdatum", "StartDate": "start",
    "EndDate": "slut", "SerialItem": "serie", "SerialNumber": "nummer", "Title": "titel",
}
# Relationer som saknas helt i "lätta" versioner (HasPersons=false); tomma värden där är inte borttagningar
RELATIONS = {"Persons", "Organizations", "Categories", "Language", "PublicationType", "Source", "Conference",
             "Series", "Project", "DataObjects", "Datasets", "Keywords", "IncludedPapers", "IncludedManuscripts",
             "Patent", "Replacing", "PossibleDuplicates"}
LONG_TEXT = 120  # längre texter visas som ord-diff i stället för före/efter


@dataclass
class Change:
    op: str  # "+" tillagd, "-" borttagen, "~" ändrad
    field: str
    old: str = ""
    new: str = ""
    group: str = ""  # fältet i posten, för sammanfattningen i listan


@dataclass
class Names:
    """Namn ur den aktuella posten; ögonblicksbilderna har bara id:n."""
    persons: dict[str, str]
    orgs: dict[str, dict]
    projects: dict[str, str]


# --------------------------------------------------------------------------- hjälpare

def parse_time(s: Any) -> datetime | None:
    """ISO-tid med upp till 7 decimaler (.NET) och Z eller +00:00."""
    if not isinstance(s, str) or not s:
        return None
    s = re.sub(r"(\.\d{6})\d+", r"\1", s.replace("Z", "+00:00"))
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def local(t: datetime | None) -> str:
    return t.astimezone().strftime("%Y-%m-%d %H:%M:%S") if t else ""


_ISO = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")


def norm(x: Any) -> Any:
    """Innehållet utan id:n, tidsstämplar och tomma värden, så att två sparningar går att jämföra.
    Tider skrivs likadant oavsett om de sparats med Z, +00:00 eller utan tidszon."""
    if isinstance(x, str) and _ISO.match(x):
        t = parse_time(x)
        return t.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if t else x
    if isinstance(x, dict):
        out = {k: norm(v) for k, v in x.items() if k not in VOLATILE}
        out = {k: v for k, v in out.items() if v not in (None, "", [], {})}
        return out or None
    if isinstance(x, list):
        out = [v for v in (norm(e) for e in x) if v is not None]
        return out or None
    return x


def _key(x: Any) -> str:
    return json.dumps(x, sort_keys=True, ensure_ascii=False, default=str)


def _short(s: Any, n: int = 100) -> str:
    s = re.sub(r"\s+", " ", str(s)).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def names_from(pub: dict, lang: str) -> Names:
    persons: dict[str, str] = {}
    orgs: dict[str, dict] = {}
    for p in pub.get("Persons") or []:
        pd = p.get("PersonData") or {}
        pid = p.get("PersonId") or pd.get("Id")
        if pid:
            persons[pid] = E.person_name(pd)
        for o in p.get("Organizations") or []:
            od = o.get("OrganizationData") or {}
            if od.get("Id"):
                orgs[od["Id"]] = od
    for o in pub.get("Organizations") or []:
        od = o.get("OrganizationData") or {}
        if od.get("Id"):
            orgs[od["Id"]] = od
    projects = {str(p.get("ChalmersResearchProjectId") or (p.get("ProjectData") or {}).get("ID")):
                E.project_title(p.get("ProjectData") or {}, lang)
                for p in pub.get("Project") or [] if p.get("ProjectData")}
    return Names(persons, orgs, projects)


def _org(names: Names, oid: str | None, lang: str) -> str:
    od = names.orgs.get(oid or "")
    return E.org_name(od, lang) if od else f"enhet {(oid or '?')[:8]}"


def _person(names: Names, pid: str | None) -> str:
    return names.persons.get(pid or "") or f"person {(pid or '?')[:8]}"


def label(field: str, e: Any, names: Names, lang: str) -> str:
    """Kort text för ett listelement eller ett uppslagsvärde (språk, typ …)."""
    if not isinstance(e, dict):
        return _short(e)
    if "NameSwe" in e or "NameEng" in e:
        return E.loc(e, lang, "Name")
    if field == "Keywords":
        return e.get("Value") or ""
    if field == "Identifiers":
        return f"{(e.get('Type') or {}).get('Value', '?')} {e.get('Value', '')}"
    if field == "Organizations":
        role = E.loc(e.get("Role"), lang, "Name")
        return _org(names, e.get("OrganizationId"), lang) + (f" ({role.lower()})" if role else "")
    if field == "Project":
        pid = str(e.get("ChalmersResearchProjectId") or "")
        return " ".join(x for x in (pid, names.projects.get(pid, "")) if x)
    if field == "DataObjects":
        typ = E.loc(e.get("DataObjectType"), lang, "Name") or "Länk"
        what = e.get("Url") or e.get("Description") or e.get("StoredObjectId") or ""
        flags = ", ".join(x for x in ("open access" if e.get("IsOpenAccess") else "",
                                      f"embargo {E.date(e['EmbargoDate'])}" if e.get("EmbargoDate") else "") if x)
        return f"{typ}: {_short(what, 70)}" + (f" ({flags})" if flags else "")
    if field == "Series":
        return " ".join(x for x in (E.loc(e.get("SerialItem"), lang, "Title"), e.get("SerialNumber")) if x)
    if field in ("IncludedPapers", "IncludedPapersLegacy"):
        return e.get("PublicationTitle") or e.get("Publication") or ""
    if field == "PossibleDuplicates":
        return e.get("DuplicatePublicationId") or ""
    if field == "Replacing":
        return e.get("Title") or e.get("Identifier") or ""
    for k in ("Title", "Value", "Name"):
        if isinstance(e.get(k), str):
            return e[k]
    return _short(_key(e))


# --------------------------------------------------------------------------- diff

def _flatten(x: Any, field: str, path: str, names: Names, lang: str, out: dict[str, str]) -> None:
    """Nästlade objekt (Source, Conference …) som sökväg → text. Listor och uppslagsvärden blir en text."""
    if isinstance(x, dict) and not _is_name(x):
        for k, v in x.items():
            _flatten(v, field, f"{path}.{k}" if path else k, names, lang, out)
    elif isinstance(x, list):
        out[path] = "; ".join(sorted(label(path.rsplit(".", 1)[-1], e, names, lang) for e in x))
    else:
        out[path] = label(field, x, names, lang)


def _persons(old: list | None, new: list | None, names: Names, lang: str) -> list[Change]:
    def by_id(lst):
        return {p.get("PersonId") or _key(p): p for p in lst or []}

    a, b = by_id(old), by_id(new)
    out: list[Change] = []
    added, removed = b.keys() - a.keys(), a.keys() - b.keys()
    # Samma plats i listan men en annan person: författaren har kopplats om till en annan personpost
    at = {b[k].get("Order"): k for k in added}
    for old_pid in sorted(removed, key=lambda k: a[k].get("Order") or 0):
        new_pid = at.get(a[old_pid].get("Order"))
        if new_pid is not None:
            added.discard(new_pid)
            removed = removed - {old_pid}
            out.append(Change("~", f"Författare {(a[old_pid].get('Order') or 0) + 1}: kopplad om",
                              _person(names, old_pid), _person(names, new_pid), "Författare"))
    for pid in sorted(added, key=lambda k: b[k].get("Order") or 0):
        p = b[pid]
        orgs = "; ".join(_org(names, o.get("OrganizationId"), lang) for o in p.get("Organizations") or [])
        out.append(Change("+", "Författare", new=_person(names, pid) + (f" – {orgs}" if orgs else ""),
                          group="Författare"))
    for pid in sorted(removed, key=lambda k: a[k].get("Order") or 0):
        out.append(Change("-", "Författare", old=_person(names, pid), group="Författare"))
    for pid in a.keys() & b.keys():
        pa, pb = a[pid], b[pid]
        who = _person(names, pid)
        ra, rb = E.loc(pa.get("Role"), lang, "Name"), E.loc(pb.get("Role"), lang, "Name")
        if ra != rb:
            out.append(Change("~", f"Författare {who}: roll", ra, rb, "Författare"))
        oa = {o.get("OrganizationId") for o in pa.get("Organizations") or []}
        ob = {o.get("OrganizationId") for o in pb.get("Organizations") or []}
        for oid in ob - oa:
            out.append(Change("+", f"Författare {who}: tillhörighet", new=_org(names, oid, lang),
                              group="Författare"))
        for oid in oa - ob:
            out.append(Change("-", f"Författare {who}: tillhörighet", old=_org(names, oid, lang),
                              group="Författare"))
    # Ordningen räknas bara som ändrad om de som finns kvar byter plats inbördes
    common = a.keys() & b.keys()
    order_a = [k for k in sorted(a, key=lambda k: a[k].get("Order") or 0) if k in common]
    order_b = [k for k in sorted(b, key=lambda k: b[k].get("Order") or 0) if k in common]
    if order_a != order_b:
        out.append(Change("~", "Författarordning", new=", ".join(_person(names, k) for k in order_b[:12])
                          + (" …" if len(order_b) > 12 else ""), group="Författare"))
    return out


def is_light(data: dict) -> bool:
    """En version sparad utan relationerna inladdade: inga författare, ofta varken språk, typ eller källa."""
    return data.get("HasPersons") is False and not data.get("Persons")


def changes(old: dict, new: dict, names: Names, lang: str) -> list[Change]:
    """Vad som skiljer två hela versioner av en publikation, fält för fält."""
    out: list[Change] = []
    light = is_light(new)
    for field in sorted(set(old) | set(new), key=lambda f: (f not in FIELD_LABEL, f)):
        if field in IGNORED or field.startswith("Identifier") and field != "Identifiers":
            continue
        a, b = norm(old.get(field)), norm(new.get(field))
        if a == b or light and b is None and field in RELATIONS:
            continue
        name = FIELD_LABEL.get(field, field)
        if field == "Persons":
            out += _persons(a, b, names, lang)
        elif isinstance(a, list) or isinstance(b, list):
            # Jämför det som visas (namn, typ och värde …): inbäddad referensdata, som kategoriernas
            # identifierare, är ibland inladdad och ibland inte
            la = Counter(label(field, e, names, lang) for e in a or [])
            lb = Counter(label(field, e, names, lang) for e in b or [])
            out += [Change("+", name, new=x, group=name) for x in sorted((lb - la).elements())]
            out += [Change("-", name, old=x, group=name) for x in sorted((la - lb).elements())]
        elif isinstance(a or b, dict) and not _is_name(a or b):  # Source, Conference …: fält för fält
            fa: dict[str, str] = {}
            fb: dict[str, str] = {}
            _flatten(a or {}, field, "", names, lang, fa)
            _flatten(b or {}, field, "", names, lang, fb)
            for k in sorted(fa.keys() | fb.keys()):
                if fa.get(k) != fb.get(k):
                    op = "~" if k in fa and k in fb else "+" if k in fb else "-"
                    out.append(Change(op, f"{name}.{_path(k)}", fa.get(k, ""), fb.get(k, ""), name))
        else:
            op = "~" if a is not None and b is not None else "+" if b is not None else "-"
            sa = "" if a is None else label(field, a, names, lang) if isinstance(a, dict) else str(a)
            sb = "" if b is None else label(field, b, names, lang) if isinstance(b, dict) else str(b)
            out.append(Change(op, name, sa, sb, name))
    return out


def _is_name(x: Any) -> bool:
    return isinstance(x, dict) and ("NameSwe" in x or "NameEng" in x)


def _path(path: str) -> str:
    return ".".join(PATH_LABEL.get(p, p) for p in path.split("."))


def patch_changes(data: dict) -> list[Change]:
    """En händelse med bara en del av posten är en ändring i sig: nytt förlag för tidskriften,
    en identifierare som läggs till eller tas bort (MetaOperation), ny volym och sidor …"""
    out: list[Change] = []

    def walk(x: Any, path: str) -> None:
        group = FIELD_LABEL.get(path.split(".")[0], path.split(".")[0])
        if isinstance(x, list):
            for v in x:
                walk(v, path)
        elif isinstance(x, dict) and "MetaOperation" in x:
            op = {"add": "+", "delete": "-"}.get(x["MetaOperation"], "~")
            value = x.get("Value") or f"id {str(x.get('Id') or '?')[:8]}"
            out.append(Change(op, _path(path), old=value if op == "-" else "", new=value if op != "-" else "",
                              group=group))
        elif isinstance(x, dict):
            content = {k: v for k, v in x.items() if k not in VOLATILE and v not in (None, "")}
            if not content and x.get("Id"):  # bara ett id kvar: kopplingen byttes, t.ex. till en annan tidskrift
                out.append(Change("~", _path(path), new=f"byttes (id {str(x['Id'])[:8]})", group=group))
            for k, v in content.items():
                walk(v, f"{path}.{k}" if path else k)
        else:
            out.append(Change("~", _path(path), new=_short(x, 200), group=group))

    walk(data, "")
    return out


def patch_who(data: Any) -> str | None:
    """Vem som gjorde en delvis sparad ändring: närmaste UpdatedBy, var den än ligger."""
    if isinstance(data, dict):
        if data.get("UpdatedBy"):
            return data["UpdatedBy"]
        for v in data.values():
            who = patch_who(v)
            if who:
                return who
    return None


# --------------------------------------------------------------------------- hämtning

def _is_full(data: Any) -> bool:
    return isinstance(data, dict) and bool(data.get("Id"))


def edit_events(hits: list[dict], names: Names) -> list[dict]:
    """Händelser i tidsordning → listposter. Varje hel version jämförs mot föregående hela version."""
    out: list[dict] = []
    prev: dict | None = None
    for h in hits:
        src = h.get("_source") or {}
        data = src.get("publicationData")
        typ = src.get("type") or "?"
        full = _is_full(data)
        who_field = {"create": "CreatedBy", "validate": "ValidatedBy"}.get(typ, "UpdatedBy")
        out.append({
            "_kind": "edit", "_source": src, "_names": names, "_prev": prev if full else None,
            "_time": parse_time(src.get("time")), "type": typ,
            "who": data.get(who_field) if full else patch_who(data),
            "data": "full" if full else "partial" if data else "none",
        })
        if full and prev is not None and is_light(data):
            prev = {**prev, **{k: v for k, v in data.items() if not (k in RELATIONS and norm(v) is None)}}
        elif full:
            prev = data
    return out


def log_events(hits: list[dict]) -> list[dict]:
    out = []
    for h in hits:
        src = h.get("_source") or {}
        out.append({"_kind": "log", "_source": src, "_time": parse_time(src.get("Time") or src.get("@timestamp")),
                    "source": src.get("Source") or "", "level": src.get("Type") or "",
                    "message": src.get("Message") or src.get("message") or "", "count": 1})
    return out


def collapse(items: list[dict]) -> list[dict]:
    """Samma loggmeddelande flera gånger i rad (nyast först) blir en rad, så länge ingen ändring
    av posten kommer emellan: då syns t.ex. varje indexering efter en sparning för sig."""
    out: list[dict] = []
    for item in items:
        last = out[-1] if out else None
        if (item["_kind"] == "log" and last and last["_kind"] == "log"
                and (last["source"], last["level"], last["message"])
                == (item["source"], item["level"], item["message"])):
            last["count"] += 1
            last["_first"] = item["_time"]
            continue
        out.append(dict(item))
    return out


def log_query(terms: list[str]) -> dict:
    fields = ["Message", "message", "SimplifiedException.Message", "SimplifiedException.InnerException.Message"]
    return {
        "size": MAX_LOGS,
        "sort": [{"@timestamp": "desc"}],
        "query": {"bool": {"should": [{"multi_match": {"query": t, "type": "phrase", "fields": fields}}
                                      for t in terms], "minimum_should_match": 1}},
        "_source": {"excludes": ["headers", "geoip"]},
    }


def search_terms(pub: dict, snapshots: list[dict]) -> list[str]:
    """GUID, pubid (som "pubid "123"" i felmeddelanden) och id för lagrade filer, nu och tidigare."""
    terms = [pub["Id"]] + [f'pubid "{p}"' for p in pub.get("IdentifierCplPubid") or []]
    stored = {o.get("StoredObjectId") for d in [pub, *snapshots] for o in (d.get("DataObjects") or [])}
    return list(dict.fromkeys(terms + sorted(s for s in stored if s)))


def history_loader(c: ResearchClient, pub: dict, lang: str) -> E.Loader:
    async def load(start: int):
        logs_cfg = c.config.logs
        if logs_cfg is None:
            raise ApiError("Historik kräver [services.logs] i inställningsfilen.")
        full = pub
        ep = E.full_endpoint("publication", pub)
        if ep:
            try:
                got = await c.get(*ep)
                full = got if isinstance(got, dict) else pub
            except ApiError:  # t.ex. borttagen post: händelserna finns ändå
                pass
        names = names_from(full, lang)

        notes: list[dict] = []
        try:
            res = await c.search(logs_cfg.edit_index, {
                "size": MAX_EVENTS, "sort": [{"time": "asc"}],
                "query": {"term": {"publicationId.keyword": pub["Id"]}}})
            hits = res.get("hits", {}).get("hits", [])
            total = _total(res)
            edits = edit_events(hits, names)
            if total > len(hits):
                notes.append(_note(f"Bara de {len(hits)} äldsta av {total} ändringar visas."))
        except ApiError as exc:
            edits = []
            notes.append(_note(f"Ändringshistoriken gick inte att läsa: {exc}", "Error"))

        snapshots = [e["_source"]["publicationData"] for e in edits if e["data"] == "full"]
        try:
            res = await c.search(logs_cfg.log_index, log_query(search_terms(full, snapshots)))
            logs = log_events(res.get("hits", {}).get("hits", []))
            if _total(res) > MAX_LOGS:
                notes.append(_note(f"Bara de {MAX_LOGS} senaste av {_total(res)} loggrader visas."))
        except ApiError as exc:
            logs = []
            notes.append(_note(f"Loggarna gick inte att läsa: {exc}", "Error"))

        return notes + collapse(sort_events(edits + logs)), None

    return load


def _total(res: dict) -> int:
    t = res.get("hits", {}).get("total", 0)
    return t.get("value", 0) if isinstance(t, dict) else int(t or 0)  # ES 7+ ger ett objekt


def _note(text: str, level: str = "Info") -> dict:
    return {"_kind": "note", "_source": {}, "_time": None, "source": "", "level": level, "message": text}


def sort_events(items: list[dict]) -> list[dict]:
    """Nyast först; anteckningar (utan tid) överst."""
    floor = datetime.min.replace(tzinfo=timezone.utc)
    return sorted(items, key=lambda d: d.get("_time") or (datetime.max.replace(tzinfo=timezone.utc)
                                                          if d["_kind"] == "note" else floor), reverse=True)


# --------------------------------------------------------------------------- visning

def edit_changes(d: dict, lang: str) -> list[Change] | None:
    """Ändringarna för en händelse (cachas per språk). None när det inte finns något att jämföra med."""
    cache = d.setdefault("_changes", {})
    if lang not in cache:
        data = d["_source"].get("publicationData")
        if d["data"] == "partial":
            cache[lang] = patch_changes(data)
        elif d["data"] == "full" and d["_prev"] is not None:
            cache[lang] = changes(d["_prev"], data, d["_names"], lang)
        else:
            cache[lang] = None
    return cache[lang]


def _summary(d: dict, lang: str) -> str:
    if d["data"] == "none":
        return "(ingen data sparad)"
    ch = edit_changes(d, lang)
    if d["data"] == "partial":
        return "; ".join(f"{c.op} {c.field.split('.', 1)[-1]} {c.new or c.old}".strip() for c in ch or [])
    if ch is None:
        return "första sparade versionen"
    if not ch:
        return "inga innehållsändringar"
    return ", ".join(dict.fromkeys(c.group for c in ch))


def row(d: dict, lang: str) -> list:
    if d["_kind"] == "project":
        from .project_history import row as project_row
        return project_row(d, lang)
    t = local(d["_time"])
    if d["_kind"] == "edit":
        typ = d["type"]
        return [t, "ändring", Text(EVENT_LABEL.get(typ, typ), style=EDIT_STYLE.get(typ, "")),
                d.get("who") or "", _summary(d, lang)]
    style = LEVEL_STYLE.get(d["level"], "")
    msg = _short(d["message"].split("\n")[0], 300) + (f"  ×{d['count']}" if d.get("count", 1) > 1 else "")
    source = d["source"].removeprefix("publications/").removeprefix("projects/")
    return [t, source, Text(d["level"], style=style), "", Text(msg, style=style)]


def _word_diff(t: Text, a: str, b: str) -> None:
    wa, wb = a.split(), b.split()
    ops = difflib.SequenceMatcher(a=wa, b=wb, autojunk=False).get_opcodes()
    for n, (op, i1, i2, j1, j2) in enumerate(ops):
        if op == "equal":  # bara några ord sammanhang runt ändringarna
            seg = wa[i1:i2]
            head = seg[:5] if n > 0 else []
            tail = seg[-5:] if n < len(ops) - 1 else []
            if len(seg) <= 10 and n > 0 and n < len(ops) - 1:
                head, tail = seg, []
            text = " … ".join(x for x in (" ".join(head), " ".join(tail)) if x)
            if len(head) + len(tail) < len(seg):
                text = ("… " if n == 0 else "") + text + (" …" if n == len(ops) - 1 else "")
            t.append(text + " ", style="dim")
            continue
        if i2 > i1:
            t.append(" ".join(wa[i1:i2]), style="red strike")
            t.append(" ")
        if j2 > j1:
            t.append(" ".join(wb[j1:j2]), style="green")
            t.append(" ")


def _render_change(t: Text, c: Change) -> None:
    style = {"+": "green", "-": "red", "~": "yellow"}.get(c.op, "")
    t.append(f"  {c.op} ", style=style)
    t.append(c.field, style="bold")
    if c.op == "~" and max(len(c.old), len(c.new)) > LONG_TEXT:
        t.append("\n    ")
        _word_diff(t, c.old, c.new)
        t.append("\n")
    elif c.op == "~" and c.old:
        t.append("\n    ")
        t.append(c.old, style="red")
        t.append("  →  ", style="dim")
        t.append(c.new + "\n", style="green")
    else:
        value = c.new or c.old
        t.append(f": {value}\n" if value else "\n")


def render(d: dict, lang: str) -> Text:
    if d["_kind"] == "project":
        from .project_history import render as project_render
        return project_render(d, lang)
    t = Text()
    src = d["_source"]
    if d["_kind"] == "note":
        t.append(d["message"] + "\n", style=LEVEL_STYLE.get(d["level"], ""))
        return t
    if d["_kind"] == "edit":
        typ = d["type"]
        t.append(f"{EVENT_LABEL.get(typ, typ).capitalize()} {local(d['_time'])}", style="bold")
        if d.get("who"):
            t.append(f" av {d['who']}", style="bold")
        t.append("\n")
        if src.get("recreated"):
            t.append("Återskapad händelse (från äldre historik).\n", style="dim")
        ch = edit_changes(d, lang)
        if d["data"] == "none":
            t.append("\nHändelsen har ingen sparad data, så det går inte att se vad som ändrades.\n", style="dim")
        elif d["data"] == "partial":
            E._heading(t, "Delvis sparad ändring")
            t.append("Händelsen innehåller bara det som ändrades, inte hela posten.\n", style="dim")
            for c in ch or []:
                _render_change(t, c)
        elif ch is None:
            data = src.get("publicationData") or {}
            E._heading(t, "Första sparade versionen")
            E._kv(t, "Titel", data.get("Title"))
            E._kv(t, "År", data.get("Year"))
            E._kv(t, "Typ", E.loc(data.get("PublicationType"), lang, "Name"))
            E._kv(t, "Författare", len(data.get("Persons") or []) or None)
            E._kv(t, "Skapad av", data.get("CreatedBy"))
        elif not ch:
            t.append("\nInga ändringar i innehållet jämfört med föregående version.\n", style="dim")
        else:
            E._heading(t, f"Ändringar ({len(ch)})")
            for c in ch:
                _render_change(t, c)
        if d["data"] == "full" and is_light(src.get("publicationData") or {}):
            t.append("\nVersionen sparades utan författare och relationer (HasPersons=false). "
                     "Fält som saknas i den räknas inte som borttagna.\n", style="dim")
        t.append("\nx visar hela den sparade posten.", style="italic dim")
        return t

    style = LEVEL_STYLE.get(d["level"], "")
    t.append(f"{d['level']}  ", style=style or "bold")
    t.append(f"{d['source']}\n", style="bold")
    when = local(d["_time"])
    if d.get("count", 1) > 1:
        when = f"{local(d.get('_first'))} – {when}  ({d['count']} gånger)"
    t.append(when + "\n\n", style="dim")
    t.append(d["message"].strip() + "\n")
    exc = src.get("SimplifiedException")
    depth = 0
    while isinstance(exc, dict) and depth < 5:
        E._heading(t, "Undantag" if depth == 0 else "Inre undantag")
        E._kv(t, "Meddelande", exc.get("Message"))
        E._kv(t, "Källa", exc.get("Source"))
        if exc.get("StackTrace"):
            lines = str(exc["StackTrace"]).splitlines()
            t.append("\n".join(lines[:25]) + ("\n…" if len(lines) > 25 else "") + "\n", style="dim")
        exc = exc.get("InnerException")
        depth += 1
    if isinstance(src.get("Exception"), dict):
        E._heading(t, "Undantag")
        t.append(json.dumps(src["Exception"], ensure_ascii=False, indent=1)[:2000] + "\n", style="dim")
    sess = src.get("Session") or {}
    if sess.get("Id"):
        E._kv(t, "\nSession", sess["Id"])
    t.append("\nx visar hela loggposten.", style="italic dim")
    return t


def primary_id(d: dict) -> str:
    if d["_kind"] == "project":
        from .project_history import primary_id as project_id
        return project_id(d)
    src = d["_source"]
    return src.get("publicationId") or d.get("message") or ""
