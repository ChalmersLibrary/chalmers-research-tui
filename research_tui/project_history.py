"""Historik för ett projekt, ur api/projects/{id}/history i api-tjänsten.

Varje rad i historiken är projektet som det såg ut FÖRE en ändring eller borttagning, med vem som
gjorde ändringen och när. Vad som ändrades räknas fram mot nästa rad, och för den senaste raden mot
projektet som det ser ut nu. Finns projektet inte längre är den sista raden borttagningen. Att
projektet skapades har ingen egen rad: det står i CreatedBy/CreatedDate.

Kopplingsraderna (deltagare, organisationer, ämnen, finansiering …) får nya ID vid varje sparning,
så de jämförs på det de pekar på (PersonID, OrganizationID, CategoryID …), inte på sitt eget ID.
Namnen finns inbäddade i varje version, men bara id:n och projektets egna värden jämförs: att en
enhet eller ett ämne bytt namn i referensdatan är ingen ändring av projektet.

Deltagarnas Verified jämförs inte. Verifieringen sparas utan historikrad och skulle hamna på fel
ändring (ett datum efter ändringen den visas på).

Är [services.logs] inställd visas också loggrader från api-tjänsten (källa "projects/api"), som
"Project 12288 updated by 'x'." och "Reading project with id 12288: …". De har inget eget fält för
projektet, så de hittas på de fraserna i meddelandetexten.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from typing import Any

from rich.text import Text

from . import entities as E
from .client import ApiError, ResearchClient
from .history import (MAX_LOGS, Change, _note, _render_change, _short, _total, collapse, local, log_events,
                      log_query, norm, parse_time, sort_events)

PUBLISH_STATUS = {1: "ny", 2: "bara för inloggade", 3: "publik"}
EVENT_LABEL = {"create": "skapad", "update": "ändrad", "delete": "borttagen"}
EDIT_STYLE = {"create": "green", "delete": "red"}

TEXTS = [("ProjectTitleSwe", "Titel (sv)", "Titel"), ("ProjectTitleEng", "Titel (en)", "Titel"),
         ("ProjectDescriptionSwe", "Beskrivning (sv)", "Beskrivning"),
         ("ProjectDescriptionEng", "Beskrivning (en)", "Beskrivning")]
DATES = [("StartDate", "Start"), ("EndDate", "Slut")]
# Fält som jämförs särskilt, eller som är bokföring och ändras vid varje sparning
HANDLED = {"ID", "CreatedBy", "CreatedDate", "UpdatedBy", "UpdatedDate", "PublishStatus", "ProjectSource",
           "ProjectDescriptionSweHtml", "ProjectDescriptionEngHtml", "Persons", "Organizations",
           "Categories", "Contracts", "Identifiers", "Keywords", *(f for f, _, _ in TEXTS), *(f for f, _ in DATES)}
NULL_GUID = "00000000-0000-0000-0000-000000000000"
SAME_SAVE = 60  # sekunder mellan skapande och första ändring som räknas som samma sparning


# --------------------------------------------------------------------------- hjälpare

def _s(x: Any) -> str:
    """Text utan utfyllnad: databasens char-fält kommer med blanksteg på slutet."""
    return "" if x is None else str(x).strip()


def _short_id(x: Any) -> str:
    return _s(x)[:8] or "?"


def _org(od: dict | None, oid: Any, lang: str) -> str:
    return E.org_name(od, lang) if od else f"enhet {_short_id(oid)}"


def _role(item: dict, lang: str, sv: str, en: str) -> str:
    return _s(item.get(sv if lang == "sv" else en) or item.get(en if lang == "sv" else sv))


def _diff_set(group: str, a: dict[str, str], b: dict[str, str], field: str = "") -> list[Change]:
    """Nyckel (id) → visad text. Bara tillagda och borttagna nycklar räknas: samma id med annan text
    är referensdata som bytt namn. Samma text på en tillagd och en borttagen post (t.ex. efter
    sammanslagning av enheter) får ett kort id, så att det syns att det är olika poster."""
    field = field or group
    came = {k: b[k] for k in b.keys() - a.keys()}
    gone = {k: a[k] for k in a.keys() - b.keys()}
    clash = set(came.values()) & set(gone.values())
    for side in (came, gone):
        for k in side:
            if side[k] in clash:
                side[k] = f"{side[k]} [{_short_id(k)}]"
    return ([Change("+", field, new=v, group=group) for v in sorted(came.values())]
            + [Change("-", field, old=v, group=group) for v in sorted(gone.values())])


def _diff_multiset(group: str, a: list[str], b: list[str]) -> list[Change]:
    ca, cb = Counter(a), Counter(b)
    return ([Change("+", group, new=x, group=group) for x in sorted((cb - ca).elements())]
            + [Change("-", group, old=x, group=group) for x in sorted((ca - cb).elements())])


# --------------------------------------------------------------------------- jämförelse

def _person_name(p: dict) -> str:
    pe = p.get("Person")
    return E.person_name(pe) if pe else f"person {_short_id(p.get('PersonID'))}"


def _person_orgs(p: dict, lang: str) -> dict[str, tuple[str, str]]:
    """Enhetens id → (namn, period) för en deltagare."""
    out = {}
    for o in p.get("PersonOrganizations") or []:
        oid = _s(o.get("OrganizationID"))
        if oid and oid != NULL_GUID:
            span = " – ".join(x for x in (E.date(o.get("StartDate")), E.date(o.get("EndDate"))) if x)
            out[oid] = (_org(o.get("OrganizationData"), oid, lang), span)
    oid = _s(p.get("OrganizationID"))
    if oid and oid != NULL_GUID and oid not in out:
        out[oid] = (f"enhet {_short_id(oid)}", "")
    return out


def _with_span(name: str, span: str) -> str:
    return name + (f" ({span})" if span else "")


def _participants(old: list | None, new: list | None, lang: str) -> list[Change]:
    def by_person(lst):
        return {_s(p.get("PersonID") or (p.get("Person") or {}).get("Id")): p for p in lst or []}

    a, b = by_person(old), by_person(new)
    out: list[Change] = []
    group = "Deltagare"
    for pid in sorted(b.keys() - a.keys(), key=lambda k: _person_name(b[k])):
        p = b[pid]
        role = _role(p, lang, "PersonRoleName_sc", "PersonRoleName_en")
        orgs = "; ".join(_with_span(*o) for o in _person_orgs(p, lang).values())
        out.append(Change("+", group, new=_person_name(p) + (f", {role.lower()}" if role else "")
                          + (f" – {orgs}" if orgs else ""), group=group))
    for pid in sorted(a.keys() - b.keys(), key=lambda k: _person_name(a[k])):
        out.append(Change("-", group, old=_person_name(a[pid]), group=group))
    for pid in sorted(a.keys() & b.keys(), key=lambda k: _person_name(b[k])):
        pa, pb = a[pid], b[pid]
        who = _person_name(pb)
        ra = _role(pa, lang, "PersonRoleName_sc", "PersonRoleName_en")
        rb = _role(pb, lang, "PersonRoleName_sc", "PersonRoleName_en")
        if ra != rb:
            out.append(Change("~", f"{group} {who}: roll", ra, rb, group))
        oa, ob = _person_orgs(pa, lang), _person_orgs(pb, lang)
        out += _diff_set(group, {k: _with_span(*v) for k, v in oa.items()},
                         {k: _with_span(*v) for k, v in ob.items()}, f"{group} {who}: tillhörighet")
        for oid in sorted(oa.keys() & ob.keys(), key=lambda k: ob[k][0]):
            if oa[oid][1] != ob[oid][1]:
                out.append(Change("~", f"{group} {who}: {ob[oid][0]}, period", oa[oid][1], ob[oid][1], group))
    return out


def _organizations(old: list | None, new: list | None, lang: str) -> list[Change]:
    def labels(lst):
        out = {}
        for o in lst or []:
            oid = _s(o.get("OrganizationID"))
            role = _role(o, lang, "OrganizationRoleNameSv", "OrganizationRoleNameEn")
            out[f"{oid}|{_s(o.get('OrganizationRoleID'))}"] = (
                _org(o.get("Organization"), oid, lang) + (f" ({role.lower()})" if role else ""))
        return out

    return _diff_set("Organisationer", labels(old), labels(new))


def _categories(old: list | None, new: list | None, lang: str) -> list[Change]:
    def labels(lst):
        out = {}
        for c in lst or []:
            cat = c.get("Category") or {}
            name = E.loc(cat, lang, "Name") or f"ämne {_short_id(c.get('CategoryID'))}"
            typ = E.loc(cat.get("Type"), lang, "Name")
            out[_s(c.get("CategoryID") or cat.get("Id"))] = name + (f" ({typ.lower()})" if typ else "")
        return out

    return _diff_set("Ämnen", labels(old), labels(new))


def _contract_fields(c: dict) -> dict[str, str]:
    amount = " ".join(x for x in (_s(c.get("ContractAmount")), _s(c.get("ContractCurrencyCode"))) if x)
    dmp = " ".join(x for x in (_s(c.get("DmpValue")), _s(c.get("DmpVersion"))) if x)
    fields = {"start": E.date(c.get("ContractStartDate")), "slut": E.date(c.get("ContractEndDate")),
              "belopp": amount, "finansiärens id": ", ".join(_s(f) for f in c.get("FunderID") or [] if _s(f)),
              "DMP": dmp, "källa": _s(c.get("ContractSource"))}
    return {k: v for k, v in fields.items() if v}


def _contract_idents(c: dict) -> list[str]:
    return [f"{_s(i.get('ProjectContractIdentifierDescription'))}: {_s(i.get('ProjectContractIdentifierValue'))}"
            for i in c.get("ContractIdentifiers") or []]


def _contract_key(c: dict) -> tuple:
    return tuple(sorted(_contract_fields(c).items())), tuple(sorted(_contract_idents(c)))


def _contract_label(c: dict, lang: str) -> str:
    f = _contract_fields(c)
    span = " – ".join(x for x in (f.get("start"), f.get("slut")) if x)
    rest = ", ".join(x for x in (span, f.get("belopp"), f.get("finansiärens id")) if x)
    return _org(c.get("ContractOrganization"), c.get("OrganizationID"), lang) + (f": {rest}" if rest else "")


def _contracts(old: list | None, new: list | None, lang: str) -> list[Change]:
    """Avtal per finansiär. Har en finansiär flera avtal paras de ihop i datumordning."""
    group = "Finansiering"

    def by_funder(lst):
        out: dict[str, list[dict]] = {}
        for c in sorted(lst or [], key=lambda c: (_s(c.get("ContractStartDate")), _s(c.get("ContractEndDate")))):
            out.setdefault(_s(c.get("OrganizationID")), []).append(c)
        return out

    a, b = by_funder(old), by_funder(new)
    out: list[Change] = []
    for oid in sorted(a.keys() | b.keys()):
        ca, cb = list(a.get(oid, [])), list(b.get(oid, []))
        # Oförändrade avtal först bort, så att det som är kvar paras med rätt motsvarighet
        for c in list(ca):
            match = next((d for d in cb if _contract_key(d) == _contract_key(c)), None)
            if match is not None:
                ca.remove(c)
                cb.remove(match)
        for x, y in zip(ca, cb):
            funder = _org(y.get("ContractOrganization") or x.get("ContractOrganization"), oid, lang)
            fx, fy = _contract_fields(x), _contract_fields(y)
            for k in dict.fromkeys([*fx, *fy]):
                if fx.get(k) == fy.get(k):
                    continue
                op = "~" if k in fx and k in fy else "+" if k in fy else "-"
                out.append(Change(op, f"{group} {funder}: {k}", fx.get(k, ""), fy.get(k, ""), group))
            for c in _diff_multiset(group, _contract_idents(x), _contract_idents(y)):
                c.field = f"{group} {funder}: identifierare"
                out.append(c)
        out += [Change("+", group, new=_contract_label(c, lang), group=group) for c in cb[len(ca):]]
        out += [Change("-", group, old=_contract_label(c, lang), group=group) for c in ca[len(cb):]]
    return out


def changes(old: dict, new: dict, lang: str) -> list[Change]:
    """Vad som skiljer två hela versioner av ett projekt."""
    out: list[Change] = []
    for field, name, group in TEXTS:
        a, b = _s(old.get(field)), _s(new.get(field))
        if a != b:
            op = "~" if a and b else "+" if b else "-"
            out.append(Change(op, name, a, b, group))
        elif _s(old.get(field + "Html")) != _s(new.get(field + "Html")):
            out.append(Change("~", name, new="bara formateringen (HTML) ändrad", group=group))
    for field, name in DATES:
        a, b = E.date(old.get(field)), E.date(new.get(field))
        if a != b:
            out.append(Change("~" if a and b else "+" if b else "-", name, a, b, "Datum"))
    sa, sb = old.get("PublishStatus"), new.get("PublishStatus")
    if sa != sb:
        out.append(Change("~", "Publicering", _status(sa), _status(sb), "Publicering"))
    if _s(old.get("ProjectSource")) != _s(new.get("ProjectSource")):
        out.append(Change("~", "Källa", _s(old.get("ProjectSource")), _s(new.get("ProjectSource")), "Källa"))
    out += _participants(old.get("Persons"), new.get("Persons"), lang)
    out += _organizations(old.get("Organizations"), new.get("Organizations"), lang)
    out += _contracts(old.get("Contracts"), new.get("Contracts"), lang)
    out += _categories(old.get("Categories"), new.get("Categories"), lang)
    out += _diff_multiset("Identifierare", [_ident(i) for i in old.get("Identifiers") or []],
                          [_ident(i) for i in new.get("Identifiers") or []])
    out += _diff_multiset("Nyckelord", [_keyword(k) for k in old.get("Keywords") or []],
                          [_keyword(k) for k in new.get("Keywords") or []])
    # Fält som kan tillkomma i API:t: jämförs som de är, utan id:n och tidsstämplar
    for field in sorted((set(old) | set(new)) - HANDLED):
        a, b = norm(old.get(field)), norm(new.get(field))
        if a != b:
            out.append(Change("~", field, _short(a if a is not None else "", 200),
                              _short(b if b is not None else "", 200), field))
    return out


def _status(s: Any) -> str:
    return f"{s} {PUBLISH_STATUS[s]}" if s in PUBLISH_STATUS else _s(s)


def _ident(i: dict) -> str:
    return f"{_s(i.get('ProjectIdentifierDescription'))}: {_s(i.get('ProjectIdentifierValue'))}"


def _keyword(k: Any) -> str:
    if not isinstance(k, dict):
        return _s(k)
    lang = _s(k.get("Lang"))
    return _s(k.get("Value")) + (f" ({lang})" if lang else "")


# --------------------------------------------------------------------------- hämtning

def _item(typ: str, when: Any, who: Any, old: dict | None, new: dict | None, source: Any) -> dict:
    return {"_kind": "project", "type": typ, "_time": parse_time(when), "who": _s(who),
            "_old": old, "_new": new, "_source": source if source is not None else {}}


def versions(entries: list[dict], current: dict | None, deleted: bool) -> list[dict]:
    """Historikrader (äldst först) och nuvarande version → listposter.

    entries[i]["Project"] är versionen före ändring i; efter den kommer entries[i+1]["Project"],
    eller för den sista raden projektet som det ser ut nu. Är projektet borttaget är den sista
    raden borttagningen."""
    entries = sorted(entries, key=lambda e: (_s(e.get("UpdatedDate")), e.get("ID") or 0))
    snaps = [e.get("Project") for e in entries]
    after = [*snaps[1:], None if deleted else current]
    out: list[dict] = []
    oldest = next((s for s in [*snaps, current] if s), None)
    if oldest:
        # Har den äldsta versionen ändrats redan är det den första ändringen som syns, inte skapandet.
        # Utom när ändringen kom direkt efter, i samma sparning: när ett nytt projekt får sin
        # publiceringsstatus sparas det en gång till, en sekund senare.
        made, changed = parse_time(oldest.get("CreatedDate")), parse_time(oldest.get("UpdatedDate"))
        at_once = bool(made and changed and abs((changed - made).total_seconds()) <= SAME_SAVE)
        created = oldest if not changed or at_once else None
        item = _item("create", oldest.get("CreatedDate"), oldest.get("CreatedBy"), None, created, created)
        item["settled"] = at_once
        out.append(item)
        if changed and not at_once:
            out.append(_item("update", oldest.get("UpdatedDate"), oldest.get("UpdatedBy"), None, oldest, oldest))
    for i, e in enumerate(entries):
        last = i == len(entries) - 1
        if last and deleted:
            out.append(_item("delete", e.get("UpdatedDate"), e.get("UpdatedBy"), snaps[i], None, e))
        else:
            out.append(_item("update", e.get("UpdatedDate"), e.get("UpdatedBy"), snaps[i], after[i],
                             after[i] or e))
    return out


def project_log_query(pid: Any) -> dict:
    """Loggrader från api-tjänsten som nämner projektet. Bara källor under projects/: andra tjänster
    kan nämna samma nummer i andra sammanhang."""
    q = log_query([f"project {pid}", f"project with id {pid}"])
    q["query"]["bool"]["filter"] = [{"prefix": {"Source.keyword": "projects/"}}]
    return q


def history_loader(c: ResearchClient, project: dict, lang: str) -> E.Loader:
    async def load(start: int):
        pid = project.get("ID") or project.get("Id")
        notes: list[dict] = []
        current: dict | None = None
        deleted = False
        logs_cfg = c.config.logs
        searches = [c.search(logs_cfg.log_index, project_log_query(pid))] if logs_cfg else []
        got, hist, *res = await asyncio.gather(c.get("api", f"/api/Projects/{pid}"),
                                               c.get("api", f"/api/projects/{pid}/history"),
                                               *searches, return_exceptions=True)
        if isinstance(hist, ApiError):
            hint = " (saknar api-tjänsten endpointen?)" if hist.status == 404 else ""
            raise ApiError(f"Projektets historik gick inte att hämta: {hist}{hint}")
        if isinstance(hist, BaseException):
            raise hist
        entries = [e for e in hist or [] if isinstance(e, dict)]
        if isinstance(got, ApiError) and got.status == 404:
            deleted = bool(entries)
            if not entries:
                raise ApiError(f"Projekt {pid} finns inte, och ingen historik är sparad.")
        elif isinstance(got, BaseException):
            notes.append(_note(f"Projektet som det ser ut nu gick inte att hämta: {got}. "
                               "Den senaste ändringen kan inte visas.", "Error"))
        elif isinstance(got, dict):
            current = got
        if not entries:
            notes.append(_note("Inga tidigare versioner är sparade för projektet."))
        logs: list[dict] = []
        if res and isinstance(res[0], BaseException):
            notes.append(_note(f"Loggarna gick inte att läsa: {res[0]}", "Error"))
        elif res:
            logs = log_events(res[0].get("hits", {}).get("hits", []))
            if _total(res[0]) > MAX_LOGS:
                notes.append(_note(f"Bara de {MAX_LOGS} senaste av {_total(res[0])} loggrader visas."))
        return notes + collapse(sort_events(versions(entries, current, deleted) + logs)), None

    return load


# --------------------------------------------------------------------------- visning

def edit_changes(d: dict, lang: str) -> list[Change] | None:
    """Ändringarna för en rad (cachas per språk). None när det inte finns något att jämföra med."""
    cache = d.setdefault("_changes", {})
    if lang not in cache:
        cache[lang] = changes(d["_old"], d["_new"], lang) if d["_old"] and d["_new"] else None
    return cache[lang]


def _summary(d: dict, lang: str) -> str:
    typ = d["type"]
    if typ == "create":
        return "första versionen" if d["_new"] else "(innehållet när projektet skapades finns inte sparat)"
    if typ == "delete":
        return "projektet togs bort"
    ch = edit_changes(d, lang)
    if ch is None:
        return "äldsta sparade versionen" if d["_old"] is None else "(nuvarande version saknas)"
    if not ch:
        return "inga innehållsändringar"
    return ", ".join(dict.fromkeys(c.group for c in ch))


def row(d: dict, lang: str) -> list:
    typ = d["type"]
    return [local(d["_time"]), "projekt", Text(EVENT_LABEL.get(typ, typ), style=EDIT_STYLE.get(typ, "")),
            d.get("who") or "", _summary(d, lang)]


def _overview(t: Text, p: dict, lang: str) -> None:
    E._kv(t, "Titel", E.project_title(p, lang))
    s, e = E.project_span(p)
    E._kv(t, "Period", " – ".join(x for x in (s, e) if x) or None)
    E._kv(t, "Publicering", _status(p.get("PublishStatus")) or None)
    E._kv(t, "Deltagare", "; ".join(_person_name(x) for x in p.get("Persons") or []) or None)
    E._kv(t, "Finansiering", "; ".join(_contract_label(x, lang) for x in p.get("Contracts") or []) or None)
    E._kv(t, "Organisationer", len(p.get("Organizations") or []) or None)
    E._kv(t, "Ämnen", len(p.get("Categories") or []) or None)


def render(d: dict, lang: str) -> Text:
    t = Text()
    typ = d["type"]
    t.append(f"{EVENT_LABEL.get(typ, typ).capitalize()} {local(d['_time'])}", style="bold")
    if d.get("who"):
        t.append(f" av {d['who']}", style="bold")
    t.append("\n")
    if typ == "create":
        if d["_new"]:
            E._heading(t, "Första versionen")
            if d.get("settled"):
                p = d["_new"]
                t.append(f"Sparad igen {local(parse_time(p.get('UpdatedDate')))} av {_s(p.get('UpdatedBy'))}, "
                         "direkt efter att projektet skapades (t.ex. när publiceringsstatusen sattes). "
                         "Det här är versionen efter det.\n", style="dim")
            _overview(t, d["_new"], lang)
        else:
            t.append("\nProjektet har ändrats innan den äldsta sparade versionen, så innehållet när det "
                     "skapades finns inte kvar.\n", style="dim")
            return t
        t.append("\nx visar hela projektet som det skapades.", style="italic dim")
        return t
    if typ == "delete":
        E._heading(t, "Projektet togs bort")
        t.append("Så här såg det ut före borttagningen:\n", style="dim")
        _overview(t, d["_old"] or {}, lang)
        t.append("\nx visar historikraden med hela projektet före borttagningen.", style="italic dim")
        return t
    ch = edit_changes(d, lang)
    if d["_old"] is None:
        E._heading(t, "Äldsta sparade versionen")
        t.append("Versionen före den här ändringen finns inte sparad, så det går inte att se vad som "
                 "ändrades.\n", style="dim")
        _overview(t, d["_new"] or {}, lang)
    elif ch is None:
        t.append("\nProjektet som det ser ut nu gick inte att hämta, så det går inte att se vad som "
                 "ändrades.\n", style="dim")
    elif not ch:
        t.append("\nInga ändringar i innehållet jämfört med föregående version.\n", style="dim")
    else:
        E._heading(t, f"Ändringar ({len(ch)})")
        for c in ch:
            _render_change(t, c)
    t.append("\nx visar hela projektet efter ändringen.", style="italic dim")
    return t


def primary_id(d: dict) -> str:
    p = d["_new"] or d["_old"] or {}
    return str(p.get("ID") or "")
