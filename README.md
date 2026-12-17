# chalmers-research-tui

Tangentbordsstyrt terminalgränssnitt (TUI) för research.chalmers.se:s API:er. Skrivskyddat.
Byggt med [Textual](https://textual.textualize.io/) (Python 3.11+).

![Skärmbild från gränssnittet](images/tui-example-publications.png)

![Skärmbild: historik för ett projekt, med ändringar och loggrader](images/tui-example-projects.png)

## Kom igång

```bash
pip install -e .          # eller: pipx install .
research-tui --init       # skapar en tom inställningsfil och visar var den ligger
# fyll i adresserna i filen, sedan:
research-tui
```

Kör i en riktig terminal: Terminal.app/iTerm2 på Mac, Windows Terminal eller PowerShell på Windows.
Git Bash i sin standardterminal (mintty) ritar inte gränssnittet.

## Windows, steg för steg

1. Installera Python 3.11 eller senare från [python.org](https://www.python.org/downloads/).
2. Öppna PowerShell eller Windows Terminal och kör:
   ```powershell
   python -m pip install https://github.com/ChalmersLibrary/chalmers-research-tui/archive/refs/heads/main.zip
   ```
3. Starta med:
   ```powershell
   python -m research_tui
   ```
   Första gången frågar programmet efter inställningsfilen du har fått. Dra in filen till
   terminalfönstret och tryck Enter. Programmet kopierar den till rätt plats och startar.
   Det går också att kopiera filen med ett kommando:
   `python -m research_tui --import-config Downloads\config.toml`.

Uppdatera till senaste versionen med samma kommando som i steg 2, med `--upgrade` tillagt.
Får du fortfarande den gamla versionen, lägg till `--force-reinstall --no-deps` också.

Kommandot `research-tui` fungerar bara om Pythons `Scripts`-mapp finns i PATH. Det gör den inte
med Python install manager, som python.org erbjuder från och med 3.14. Därför startar stegen
ovan programmet med `python -m research_tui`, som fungerar oavsett.
Får du "känns inte igen som ett kommando" redan för `python`, kör Python-installeraren igen och
se till att Python läggs till i PATH.

## Windows-installerare

För den som inte vill installera Python finns en färdig installerare för Windows 10/11,
`ResearchTUI-Setup-<version>.exe`, under Releases.

- Installerar för den egna användaren och kräver inga administratörsrättigheter.
- Under installationen väljer man inställningsfilen man har fått. Den kopieras till
  `%APPDATA%\chalmers-research-tui\config.toml`. Fältet kan lämnas tomt, så behålls en befintlig fil.
- Programmet startas från Start-menyn och öppnas i Windows Terminal.
- Installeraren är inte signerad. Windows visar därför "Windows skyddade datorn" första gången:
  klicka på **Mer information** och sedan **Kör ändå**. På datorer där IT har tagit bort den
  möjligheten (till exempel Chalmers datorer) går installeraren inte att köra. Följ då
  [stegen ovan](#windows-steg-för-steg) i stället.
- Vid avinstallation får man frågan om inställningsfilen ska tas bort.
- Tyst installation, till exempel för IT-utrullning:
  `ResearchTUI-Setup-0.1.0.exe /SILENT /CONFIG="C:\sökväg\config.toml"`

**Bygga en ny version:** höj `version` i `pyproject.toml`, checka in, och tagga med samma version:
`git tag v0.2.0 && git push --tags`. GitHub Actions ([.github/workflows/windows.yml](.github/workflows/windows.yml))
kör testerna, bygger med PyInstaller och Inno Setup ([packaging/windows/](packaging/windows/)) och lägger
installeraren som en release. Arbetsflödet kan också startas för hand under Actions; då hamnar
installeraren som en nedladdningsbar artefakt på körningens sida.

## Inställningsfil

Standardplats (kan ändras med `--config FIL` eller miljövariabeln `RESEARCH_TUI_CONFIG`):

- macOS/Linux: `~/.config/chalmers-research-tui/config.toml`
- Windows: `%APPDATA%\chalmers-research-tui\config.toml`

```toml
user = "..."                 # valfritt: Basic auth för alla tjänster
password = "..."

[services.api]
url = "https://..."
[services.publications]
url = "https://..."
[services.persons]
url = "https://..."
# user/password kan skrivas över per tjänst
[services.organizations]
url = "https://..."

[services.logs]              # valfritt: Elasticsearch för historik och loggar (tangenten h)
url = "https://...:9200"
user = "..."
password = "..."
# edit_index = "research-publications-events"   (standard)
# log_index = "logstash-*"                      (standard)
```

Se `config.example.toml` för hela mallen. Några regler:

- Adresserna är obligatoriska för de fyra Research-tjänsterna. Saknas någon avslutas programmet med ett tydligt fel.
  `[services.logs]` är valfri; utan den finns ingen historik för publikationer, och projektens
  historik visas utan loggrader.
- Inloggningen skickas bara till den tjänst den gäller, aldrig till de andra.
- Miljövariabler skriver över filen: `RESEARCH_USER`, `RESEARCH_PASS`, `RESEARCH_API_URL`,
  `RESEARCH_PUBLICATIONS_URL`, `RESEARCH_PERSONS_URL`, `RESEARCH_ORGANIZATIONS_URL`, `RESEARCH_LOGS_URL`,
  `RESEARCH_WEB_URL`.
- Filen innehåller lösenord. Den ligger utanför repot, `--init` skapar den med rättigheterna 600,
  och programmet varnar om andra kan läsa den. `config.toml` är med i `.gitignore`.
- Flera miljöer (test/prod): ha en fil per miljö och starta med `research-tui --config prod.toml`.

## Tangenter

| Tangent | Gör |
|---|---|
| `1`–`4` | Publikationer / Projekt / Personer / Enheter |
| `/` | Sök (Enter kör, Esc tillbaka till listan) |
| `j` `k` `g` `G` `Ctrl+d` `Ctrl+u` | Navigera i listan |
| `Enter` | Hämta hela posten (detaljvyn uppdateras) |
| `r` | Relaterat: publikationer, projekt, personer, enheter, finansiärer |
| `h` | Historik för en publikation eller ett projekt: ändringar och loggar |
| `Esc` / `Backspace` | Tillbaka till föregående lista |
| `v` | Byt layout: lista och detaljer sida vid sida, eller listan över hela bredden med detaljerna under |
| `x` | Visa rått JSON för vald post |
| `l` | Byt språk sv/en |
| `y` | Kopiera ID |
| `o` | Öppna i webbläsare (publikationer och projekt) |
| `?` | Hjälp |

Listor hämtar fler träffar automatiskt när du scrollar mot slutet (50 åt gången). Svar cachas i två minuter.

## Historik

`h` på en publikation (eller "Historik" i `r`-menyn) visar allt som hänt med posten, nyast först:

- **Ändringar** ur händelseindexet (`edit_index`): skapad, ändrad, validerad, borttagen, och av vem.
  Indexet sparar hela posten vid varje händelse; vad som ändrats räknas fram mot föregående version,
  fält för fält (författare med namn, identifierare, ämnen, källa …). Id:n och tidsstämplar som byts
  vid varje sparning räknas inte som ändringar. Långa texter visas som ord-diff.
- Vissa händelser innehåller bara det som ändrades (t.ex. en tidskrifts ISSN eller förlag) och visas
  så; några saknar data helt. Versioner sparade utan författare (`HasPersons=false`) tolkas inte som att
  författarna tagits bort.
- **Loggrader** ur logstash (`log_index`) som nämner publikationens GUID, pubid eller id för dess
  lagrade filer: indexeringsbegäranden, fel från storage när en fil saknas, uppslag som misslyckas.
  Samma meddelande flera gånger i rad slås ihop (×N).

`x` visar dokumentet som det ligger i Elasticsearch. Elasticsearch anropas bara med `_search`.
Publikationernas historik kräver `[services.logs]`.

`h` på ett projekt (eller "Historik" i `r`-menyn) visar projektets sparade versioner ur api-tjänsten
(`/api/projects/{id}/history`), nyast först:

- Varje historikrad är projektet som det såg ut **före** en ändring, med vem som ändrade och när.
  Vad som ändrades räknas fram mot nästa rad, och för den senaste mot projektet som det ser ut nu:
  titel, beskrivning (ord-diff; ändrad bara i HTML visas som formatering), datum, publiceringsstatus,
  deltagare (roll, enhet, period), organisationer, finansiering (fält för fält per finansiär), ämnen,
  identifierare och nyckelord.
- Kopplingsraderna får nya id vid varje sparning, så de jämförs på vad de pekar på (person, enhet,
  ämne). Att en enhet eller ett ämne bytt namn i referensdatan räknas inte som en ändring av projektet.
  Deltagarnas verifiering jämförs inte: den sparas utan historikrad och skulle hamna på fel ändring.
- Skapandet står för sig (`CreatedBy`/`CreatedDate`). Sparas projektet igen inom en minut (när
  publiceringsstatusen sätts) räknas det som skapandet. Ändrades projektet innan historiken började
  sparas syns den äldsta sparade versionen utan diff. Finns projektet inte längre är sista raden
  borttagningen.
- Med `[services.logs]` visas också loggrader från api-tjänsten (källa `projects/api`) som nämner
  projektet: skapat, ändrat, borttaget, publiceringsstatus satt, fel vid läsning.

`x` visar hela projektet efter ändringen (för borttagningen: historikraden). Api-tjänsten loggar till
logstash först från december 2026; äldre ändringar har bara historikraderna. Logstash i testmiljön sparar
ungefär fyra månader.

## Status

- **Verifierat mot riktiga svar:** sök av publikationer och projekt (mockdatan i `tests/` bygger på dem).
- **Overifierat:** personer och enheter kräver inloggning och är byggda efter Swagger-specarna och de
  fält som syns inbäddade i publikations- och projektsvaren. Fältnamn och svarsform kan behöva justeras
  i `entities.py` första gången de körs mot riktiga svar. Använd `x` (rått JSON) för att se vad som kommer.
- Skrivande anrop (POST/PUT/DELETE) finns inte med medvetet. Enda POST är sökning (`_search`) i Elasticsearch.
- Urklipp (`y`) och `o` är inte provade på alla plattformar.

## Struktur

- `research_tui/config.py` – inställningsfil, miljövariabler, validering
- `research_tui/client.py` – HTTP, cache, tydliga fel (t.ex. "kräver inloggning")
- `research_tui/entities.py` – listrader, detaljvyer, relaterade anrop per entitet (ren logik)
- `research_tui/history.py` – publikationshistorik: ändringar ur händelseindexet, diff, loggrader (ren logik)
- `research_tui/project_history.py` – projekthistorik: sparade versioner ur api-tjänsten, diff (ren logik)
- `research_tui/app.py` – Textual-gränssnittet och kommandoraden
- `tests/` – `pytest`, körs mot mockade svar

```bash
pip install pytest pytest-asyncio && pytest
```
