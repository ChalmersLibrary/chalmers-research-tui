"""Inställningar: bas-URL:er per tjänst, inloggning och webbadress.

Läses från en TOML-fil. Miljövariabler kan skriva över enskilda värden.
Inga adresser eller lösenord finns i koden.
"""
from __future__ import annotations

import os
import re
import stat
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SERVICES = ("api", "publications", "persons", "organizations")
OPTIONAL = ("logs",)  # Elasticsearch med ändringshistorik och loggar; utan den döljs historiken
DEFAULT_WEB_URL = "https://research.chalmers.se"
DEFAULT_EDIT_INDEX = "research-publications-events"
DEFAULT_LOG_INDEX = "logstash-*"
_INDEX = re.compile(r"^[a-z0-9._*,-]+$")

TEMPLATE = """\
# Inställningar för chalmers-research-tui.
# Den här filen innehåller lösenord: checka aldrig in den och dela den inte.

# Inloggning (Basic auth) som används för alla tjänster som kräver det.
# Utan inloggning fungerar bara de öppna endpoints, bland annat sökning av
# publikationer och projekt. Avkommentera och fyll i:
# user = ""
# password = ""

# Webbadress som används av "o" (öppna i webbläsaren). Standard visas nedan.
# web_url = "https://research.chalmers.se"

# Adress till respektive tjänst, utan avslutande snedstreck.
[services.api]
url = ""

[services.publications]
url = ""

[services.persons]
url = ""

[services.organizations]
url = ""

# Vill en enskild tjänst ha egen inloggning går det att skriva över per tjänst:
# [services.persons]
# url = "..."
# user = "..."
# password = "..."

# Valfritt: Elasticsearch med publikationernas ändringshistorik och loggar (tangenten h).
# Utan den här sektionen finns ingen historik för publikationer, och projektens historik
# visas utan loggrader. Indexnamnen nedan är standard.
# [services.logs]
# url = "https://...:9200"
# user = "..."
# password = "..."
# edit_index = "research-publications-events"
# log_index = "logstash-*"
"""


class ConfigError(Exception):
    """Fel i inställningarna, med ett meddelande som går att visa direkt."""


@dataclass
class ServiceConfig:
    url: str
    user: str | None = None
    password: str | None = None

    @property
    def has_auth(self) -> bool:
        return bool(self.user and self.password)


@dataclass
class LogsConfig(ServiceConfig):
    edit_index: str = DEFAULT_EDIT_INDEX
    log_index: str = DEFAULT_LOG_INDEX


@dataclass
class Config:
    services: dict[str, ServiceConfig]
    web_url: str = DEFAULT_WEB_URL
    source: Path | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def has_auth(self) -> bool:
        """Inloggad mot någon av Research-tjänsterna (Elasticsearch räknas inte)."""
        return any(s.has_auth for name, s in self.services.items() if name in SERVICES)

    @property
    def logs(self) -> LogsConfig | None:
        logs = self.services.get("logs")
        return logs if isinstance(logs, LogsConfig) else None


def default_path() -> Path:
    env = os.environ.get("RESEARCH_TUI_CONFIG")
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "chalmers-research-tui" / "config.toml"


def command() -> str:
    """Kommandot att hänvisa till i meddelanden: samma sätt som programmet startades på.

    Med `python -m research_tui` finns `research-tui` ofta inte i PATH (pip:s Scripts-mapp
    saknas där med Pythons installationshanterare på Windows).
    """
    spec = getattr(sys.modules.get("__main__"), "__spec__", None)
    if spec is not None and spec.name in ("research_tui.__main__", "research_tui.app"):
        return "python -m " + spec.name.removesuffix(".__main__")
    return "research-tui"


def _str(value: Any, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{where} måste vara text.")
    return value.strip() or None


def _url(value: str | None, where: str) -> str | None:
    if value is None:
        return None
    if not value.startswith(("http://", "https://")):
        raise ConfigError(f"{where} måste börja med http:// eller https://")
    return value.rstrip("/")


def load(path: Path | None = None, env: dict[str, str] | None = None) -> Config:
    """Läs inställningar. Fil först, sedan miljövariabler ovanpå."""
    env = os.environ if env is None else env
    explicit = path is not None
    path = (path or default_path()).expanduser()

    raw: dict[str, Any] = {}
    warnings: list[str] = []
    source: Path | None = None
    if path.exists():
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, OSError) as exc:
            raise ConfigError(f"Kunde inte läsa {path}: {exc}") from exc
        source = path
    elif explicit:
        raise ConfigError(f"Inställningsfilen finns inte: {path}")

    unknown = set(raw) - {"services", "user", "password", "web_url"}
    if unknown:
        raise ConfigError(f"Okända inställningar i {path}: {', '.join(sorted(unknown))}")

    user = env.get("RESEARCH_USER") or _str(raw.get("user"), "user")
    password = env.get("RESEARCH_PASS") or _str(raw.get("password"), "password")

    raw_services = raw.get("services") or {}
    if not isinstance(raw_services, dict):
        raise ConfigError("[services] måste vara en tabell.")
    bad = set(raw_services) - set(SERVICES) - set(OPTIONAL)
    if bad:
        raise ConfigError(
            f"Okänd tjänst i {path}: {', '.join(sorted(bad))}. Giltiga: {', '.join(SERVICES + OPTIONAL)}"
        )

    services: dict[str, ServiceConfig] = {}
    missing: list[str] = []
    for name in SERVICES + OPTIONAL:
        entry = raw_services.get(name) or {}
        if isinstance(entry, str):  # genväg: api = "https://..."
            entry = {"url": entry}
        if not isinstance(entry, dict):
            raise ConfigError(f"[services.{name}] måste vara en tabell eller en adress.")
        allowed = {"url", "user", "password"} | ({"edit_index", "log_index"} if name == "logs" else set())
        extra = set(entry) - allowed
        if extra:
            raise ConfigError(f"Okända inställningar i [services.{name}]: {', '.join(sorted(extra))}")
        url = _url(
            env.get(f"RESEARCH_{name.upper()}_URL") or _str(entry.get("url"), f"services.{name}.url"),
            f"services.{name}.url",
        )
        if url is None:
            if name in SERVICES:
                missing.append(name)
            continue
        common = dict(
            url=url,
            user=_str(entry.get("user"), f"services.{name}.user") or user,
            password=_str(entry.get("password"), f"services.{name}.password") or password,
        )
        if name == "logs":
            indices = {}
            for key, default in (("edit_index", DEFAULT_EDIT_INDEX), ("log_index", DEFAULT_LOG_INDEX)):
                value = _str(entry.get(key), f"services.logs.{key}") or default
                if not _INDEX.match(value):
                    raise ConfigError(f"services.logs.{key} är inget giltigt indexnamn: {value!r}")
                indices[key] = value
            services[name] = LogsConfig(**common, **indices)
        else:
            services[name] = ServiceConfig(**common)

    if missing:
        where = str(source or path)
        hint = "" if source else f"\nSkapa en mall med:  {command()} --init  (skapar {path})"
        raise ConfigError(
            f"Adress saknas för: {', '.join(missing)}.\nFyll i [services.<namn>] url i {where}.{hint}"
        )

    web = _url(env.get("RESEARCH_WEB_URL") or _str(raw.get("web_url"), "web_url"), "web_url")

    cfg = Config(services=services, web_url=web or DEFAULT_WEB_URL, source=source, warnings=warnings)
    if source and cfg.has_auth and os.name == "posix":
        mode = stat.S_IMODE(source.stat().st_mode)
        if mode & 0o077 and (raw.get("password") or any(
            isinstance(v, dict) and v.get("password") for v in raw_services.values()
        )):
            warnings.append(
                f"{source} innehåller lösenord men kan läsas av andra användare. Kör: chmod 600 {source}"
            )
    return cfg


def write_template(path: Path | None = None) -> Path:
    """Skapa en tom inställningsfil. Skriver aldrig över en befintlig."""
    path = (path or default_path()).expanduser()
    if path.exists():
        raise ConfigError(f"Finns redan, skriver inte över: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(TEMPLATE)
    return path


def import_file(src: Path, path: Path | None = None) -> Path:
    """Kopiera en inställningsfil man har fått till rätt plats. Kontrolleras först, så att
    en felaktig fil inte ersätter en fungerande. Skriver över en befintlig fil."""
    src = src.expanduser()
    if not src.is_file():
        raise ConfigError(f"Filen finns inte: {src}")
    load(src, env={})
    path = (path or default_path()).expanduser()
    if path.exists() and path.resolve() == src.resolve():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    data = src.read_bytes()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    if os.name == "posix":
        os.chmod(path, 0o600)  # en befintlig fil behåller annars sina gamla rättigheter
    return path
