import os
import sys
from pathlib import Path

import httpx
import pytest

from research_tui import config as C
from research_tui.client import ResearchClient

FULL = """
user = "glob"
password = "hemlig"
web_url = "https://web.example.org/"

[services.api]
url = "https://api.example.org/"

[services.publications]
url = "https://pub.example.org"

[services.persons]
url = "https://persons.example.org"
user = "pers"
password = "annat"

[services.organizations]
url = "https://org.example.org"
"""


def write(tmp_path: Path, text: str, mode: int = 0o600) -> Path:
    p = tmp_path / "config.toml"
    p.write_text(text, encoding="utf-8")
    p.chmod(mode)
    return p


def test_load_full_file(tmp_path):
    cfg = C.load(write(tmp_path, FULL), env={})
    assert cfg.services["api"].url == "https://api.example.org"      # avslutande / tas bort
    assert cfg.web_url == "https://web.example.org"
    assert cfg.services["api"].user == "glob"                          # globala värden ärvs
    assert cfg.services["persons"].user == "pers"                      # per tjänst skriver över
    assert cfg.services["persons"].password == "annat"
    assert cfg.has_auth


def test_env_overrides_file(tmp_path):
    env = {"RESEARCH_USER": "env-user", "RESEARCH_PASS": "env-pass", "RESEARCH_API_URL": "https://override.example.org"}
    cfg = C.load(write(tmp_path, FULL), env=env)
    assert cfg.services["api"].url == "https://override.example.org"
    assert cfg.services["api"].user == "env-user"
    assert cfg.services["persons"].user == "pers"  # tjänstens egna inloggning vinner över global


def test_shorthand_and_no_auth(tmp_path):
    text = "\n".join(f'[services]\n' if i == 0 else "" for i in range(1))
    text += "\n".join(f'{n} = "https://{n}.example.org"' for n in C.SERVICES)
    cfg = C.load(write(tmp_path, text), env={})
    assert not cfg.has_auth
    assert cfg.services["persons"].url == "https://persons.example.org"


def test_missing_urls_explain_how_to_fix(tmp_path):
    with pytest.raises(C.ConfigError) as e:
        C.load(write(tmp_path, '[services.api]\nurl = "https://a.example.org"'), env={})
    assert "publications" in str(e.value) and "persons" in str(e.value)
    assert "api" not in str(e.value).split("saknas för:")[1].split("\n")[0]


def test_no_file_suggests_init(tmp_path):
    missing = tmp_path / "nope" / "config.toml"
    with pytest.raises(C.ConfigError) as e:
        C.load(missing, env={})
    assert "finns inte" in str(e.value)
    # utan explicit sökväg och utan fil: hänvisa till --init
    os.environ["RESEARCH_TUI_CONFIG"] = str(missing)
    try:
        with pytest.raises(C.ConfigError) as e:
            C.load(env={})
        assert "--init" in str(e.value)
    finally:
        del os.environ["RESEARCH_TUI_CONFIG"]


@pytest.mark.parametrize("text,needle", [
    ('foo = 1', "Okända inställningar"),
    ('[services.nope]\nurl = "https://x"', "Okänd tjänst"),
    ('[services.api]\nurll = "https://x"', "Okända inställningar"),
    ('[services.api]\nurl = "ftp://x"', "http"),
    ('user = 5', "måste vara text"),
    ('not toml [', "Kunde inte läsa"),
])
def test_bad_config_is_rejected(tmp_path, text, needle):
    with pytest.raises(C.ConfigError) as e:
        C.load(write(tmp_path, text), env={})
    assert needle in str(e.value)


def test_template_roundtrip_and_no_overwrite(tmp_path):
    p = C.write_template(tmp_path / "sub" / "config.toml")
    assert p.read_text(encoding="utf-8") == C.TEMPLATE
    with pytest.raises(C.ConfigError):
        C.write_template(p)                                  # skriver aldrig över
    with pytest.raises(C.ConfigError) as e:
        C.load(p, env={})                                    # tom mall ger tydligt fel
    assert "Adress saknas" in str(e.value)
    if os.name == "posix":
        assert (p.stat().st_mode & 0o777) == 0o600


def test_example_file_matches_template():
    example = Path(__file__).parent.parent / "config.example.toml"
    assert example.read_text(encoding="utf-8") == C.TEMPLATE


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX-rättigheter")
def test_warns_on_world_readable_password(tmp_path):
    cfg = C.load(write(tmp_path, FULL, mode=0o644), env={})
    assert any("chmod 600" in w for w in cfg.warnings)
    assert not C.load(write(tmp_path, FULL, mode=0o600), env={}).warnings


async def test_credentials_only_sent_to_their_own_service(tmp_path):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen[request.url.host] = request.headers.get("authorization")
        return httpx.Response(200, json=[])

    cfg = C.load(write(tmp_path, FULL), env={})
    client = ResearchClient(cfg, transport=httpx.MockTransport(handler))
    await client.get("api", "/x")
    await client.get("persons", "/x")
    await client.aclose()
    assert seen["api.example.org"].startswith("Basic ")
    assert seen["persons.example.org"].startswith("Basic ")
    assert seen["api.example.org"] != seen["persons.example.org"]   # olika inloggning per tjänst


async def test_no_credentials_sent_without_config(tmp_path):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=[])

    text = "\n".join(f'[services.{n}]\nurl = "https://{n}.example.org"' for n in C.SERVICES)
    client = ResearchClient(C.load(write(tmp_path, text), env={}), transport=httpx.MockTransport(handler))
    await client.get("api", "/x")
    await client.aclose()
    assert seen["auth"] is None


LOGS = FULL + """
[services.logs]
url = "https://elk.example.org:9200/"
user = "elk"
password = "elkpass"
edit_index = "events-x"
"""


def test_logs_service_is_optional(tmp_path):
    assert C.load(write(tmp_path, FULL), env={}).logs is None
    cfg = C.load(write(tmp_path, LOGS), env={})
    assert cfg.logs.url == "https://elk.example.org:9200"
    assert cfg.logs.edit_index == "events-x" and cfg.logs.log_index == C.DEFAULT_LOG_INDEX
    assert cfg.logs.user == "elk"
    env = {"RESEARCH_LOGS_URL": "https://other.example.org"}
    assert C.load(write(tmp_path, LOGS), env=env).logs.url == "https://other.example.org"


def test_logs_alone_does_not_count_as_logged_in(tmp_path):
    text = "\n".join(f'[services.{n}]\nurl = "https://{n}.example.org"' for n in C.SERVICES)
    text += '\n[services.logs]\nurl = "https://elk.example.org"\nuser = "u"\npassword = "p"\n'
    cfg = C.load(write(tmp_path, text), env={})
    assert cfg.logs.has_auth and not cfg.has_auth


@pytest.mark.parametrize("text,needle", [
    (FULL + '[services.logs]\nurl = "https://x"\nedit_index = "a/b"', "indexnamn"),
    (FULL + '[services.logs]\nurl = "https://x"\nlog_index = "Logstash-*"', "indexnamn"),
    (FULL.replace('url = "https://api.example.org/"', 'url = "https://api.example.org/"\nedit_index = "a"'),
     "Okända inställningar i [services.api]"),
])
def test_bad_logs_config_is_rejected(tmp_path, text, needle):
    with pytest.raises(C.ConfigError) as e:
        C.load(write(tmp_path, text), env={})
    assert needle in str(e.value)


async def test_search_posts_to_index_with_logs_credentials_only(tmp_path):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.host, request.url.path, request.url.params.get("ignore_unavailable"),
                     request.headers.get("authorization"), request.content))
        if request.url.path.endswith("/_search"):
            return httpx.Response(200, json={"hits": {"total": 0, "hits": []}})
        return httpx.Response(200, json=[])

    cfg = C.load(write(tmp_path, LOGS), env={})
    client = ResearchClient(cfg, transport=httpx.MockTransport(handler))
    body = {"query": {"term": {"publicationId.keyword": "abc"}}}
    await client.search("events-x", body)
    await client.search("events-x", body)                      # cachat: inget nytt anrop
    await client.get("api", "/x")
    await client.aclose()
    method, host, path, ignore, auth, content = seen[0]
    assert (method, host, path, ignore) == ("POST", "elk.example.org", "/events-x/_search", "true")
    assert b"publicationId.keyword" in content
    assert len(seen) == 2 and auth != seen[1][4]               # Research-tjänsten får inte ELK-inloggningen


async def test_es_error_reason_is_shown(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"root_cause": [{"reason": "No mapping found for [time]"}]}})

    client = ResearchClient(C.load(write(tmp_path, LOGS), env={}), transport=httpx.MockTransport(handler))
    with pytest.raises(Exception) as e:
        await client.search("events-x", {})
    await client.aclose()
    assert "No mapping found for [time]" in str(e.value)


def test_import_file_validates_copies_and_replaces(tmp_path):
    src = write(tmp_path, FULL, mode=0o644)
    dest = tmp_path / "ny" / "config.toml"
    assert C.import_file(src, dest) == dest
    assert dest.read_text(encoding="utf-8") == FULL
    if os.name == "posix":
        assert (dest.stat().st_mode & 0o777) == 0o600
    # En felaktig fil ersätter inte den fungerande.
    bad = tmp_path / "trasig.toml"
    bad.write_text('[services.api]\nurl = "https://a.example.org"', encoding="utf-8")
    with pytest.raises(C.ConfigError, match="Adress saknas"):
        C.import_file(bad, dest)
    assert dest.read_text(encoding="utf-8") == FULL
    with pytest.raises(C.ConfigError, match="finns inte"):
        C.import_file(tmp_path / "saknas.toml", dest)
