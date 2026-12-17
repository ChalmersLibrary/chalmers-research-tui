"""Textual-appen: sök, bläddra, gå vidare till relaterade poster. Allt med tangentbordet."""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path

from rich.json import JSON
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import DataTable, Footer, Header, Input, OptionList, Static
from textual.widgets.option_list import Option

from . import entities as E
from . import config as cfgmod
from .client import ApiError, ResearchClient
from .config import Config, ConfigError

_CLIPBOARD_COMMANDS = (
    ["pbcopy"],
    ["wl-copy"],
    ["xclip", "-selection", "clipboard"],
    ["xsel", "--clipboard", "--input"],
    ["clip"],
)


def _system_copy(text: str) -> bool:
    """Kopiera via operativsystemets urklippsverktyg. False om inget fanns eller det misslyckades."""
    for cmd in _CLIPBOARD_COMMANDS:
        if shutil.which(cmd[0]) is None:
            continue
        try:
            subprocess.run(cmd, input=text.encode("utf-8"), check=True, timeout=2,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
OVERLAY_DELAY = 0.15  # sekunder; snabba (cachade) svar ska inte blinka till
BUSY_STYLE = "bold yellow"  # syns mot statusradens blå bakgrund i både ljust och mörkt tema


HELP = """\
[b]Sökning[/b]
  1-4        byt mellan publikationer, projekt, personer, enheter
  /          sök (Enter kör sökningen, Esc tillbaka till listan)

[b]Navigering[/b]
  j / k      ner / upp          g / G   först / sist
  Ctrl+d/u   sida ner / upp     Enter   hämta hela posten
  r          relaterat (publikationer, projekt, personer, enheter)
  h          historik för publikationer och projekt
  Esc / Backspace   tillbaka till föregående lista

[b]Övrigt[/b]
  v          byt layout (sida vid sida / lista överst)
  x          visa rått JSON     l   byt språk (sv/en)
  y          kopiera ID         o   öppna i webbläsaren
  q          avsluta            ?   den här hjälpen
"""


@dataclass
class ViewState:
    kind: str
    title: str
    loader: E.Loader
    items: list[dict] = field(default_factory=list)
    total: int | None = None
    loaded: bool = False
    cursor: int = 0

    @property
    def has_more(self) -> bool:
        return self.total is not None and len(self.items) < self.total


class RelatedMenu(ModalScreen["E.Related | None"]):
    BINDINGS = [
        Binding("escape", "close", "Stäng"),
        Binding("j", "down", show=False),
        Binding("k", "up", show=False),
    ]
    DEFAULT_CSS = """
    RelatedMenu { align: center middle; }
    RelatedMenu > Vertical { width: 70; height: auto; max-height: 80%;
        border: round $accent; background: $surface; padding: 0 1; }
    """

    def __init__(self, options: list[E.Related]) -> None:
        super().__init__()
        self.options = options

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("[b]Gå vidare till[/b]  (Enter väljer, Esc stänger)")
            yield OptionList(*[Option(Text(o.label, style=E.CHALMERS_STYLE if o.chalmers else ""))
                               for o in self.options])

    def on_mount(self) -> None:
        self.query_one(OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self.options[event.option_index])

    def action_close(self) -> None:
        self.dismiss(None)

    def action_down(self) -> None:
        self.query_one(OptionList).action_cursor_down()

    def action_up(self) -> None:
        self.query_one(OptionList).action_cursor_up()


class HelpScreen(ModalScreen[None]):
    BINDINGS = [Binding("escape,q,question_mark", "close", "Stäng")]
    DEFAULT_CSS = """
    HelpScreen { align: center middle; }
    HelpScreen > Static { width: 68; height: auto; border: round $accent;
        background: $surface; padding: 1 2; }
    """

    def compose(self) -> ComposeResult:
        yield Static(HELP)

    def action_close(self) -> None:
        self.dismiss(None)


class ResearchApp(App):
    TITLE = "research.chalmers.se"
    CSS = """
    #tabs { height: 1; padding: 0 1; background: $boost; }
    #search { margin: 0 0; }
    #main { height: 1fr; }
    #results { width: 55%; height: 100%; }  /* fyller ytan, så att laddningsindikatorn hamnar mitt i */
    #detailbox { width: 45%; border-left: solid $primary; padding: 0 1; }
    #main.stacked { layout: vertical; }
    #main.stacked #results { width: 100%; height: 1fr; }
    #main.stacked #detailbox { width: 100%; height: 1fr; border-left: none; border-top: solid $primary; }
    #status { height: 1; padding: 0 1; background: $primary-darken-2; color: $text; }
    Footer { align-horizontal: right; }
    """
    BINDINGS = [
        Binding("1", "kind('publication')", "Publ.", show=False),
        Binding("2", "kind('project')", "Projekt", show=False),
        Binding("3", "kind('person')", "Personer", show=False),
        Binding("4", "kind('organization')", "Enheter", show=False),
        Binding("slash", "focus_search", "Sök"),
        Binding("r", "related", "Relaterat"),
        Binding("h", "history", "Historik"),
        Binding("escape", "back", "Tillbaka"),
        Binding("backspace", "back", show=False),
        Binding("v", "layout", "Layout"),
        Binding("x", "raw", "JSON"),
        Binding("l", "lang", "Språk"),
        Binding("y", "copy_id", "Kopiera ID"),
        Binding("o", "open_web", "Webb"),
        Binding("j", "down", show=False),
        Binding("k", "up", show=False),
        Binding("g", "top", show=False),
        Binding("G", "bottom", show=False),
        Binding("ctrl+d", "pagedown", show=False),
        Binding("ctrl+u", "pageup", show=False),
        Binding("question_mark", "help", "Hjälp"),
        Binding("q", "quit", "Avsluta"),
    ]

    def __init__(self, config: Config, client: ResearchClient | None = None) -> None:
        super().__init__()
        self.config = config
        self.client = client or ResearchClient(config)
        self.kind = "publication"
        self.lang = "sv"
        self.raw = False
        self.stacked = False
        self.view: ViewState = ViewState("publication", "", E.empty())
        self.history: list[ViewState] = []
        self.roots: dict[str, ViewState] = {}
        self.fulls: set[int] = set()
        self.message = ""
        # Pågående hämtningar: grupp → (token, text, starttid). Token skiljer en avbruten hämtning
        # från den som ersatt den, så att den gamla inte städar bort den nyas indikator.
        self._busy: dict[str, tuple[object, str, float]] = {}
        self._frame = 0
        self.web_base = config.web_url

    # ------------------------------------------------------------------ layout

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(id="tabs")
        yield Input(id="search")
        with Horizontal(id="main"):
            yield DataTable(id="results", cursor_type="row", zebra_stripes=True)
            with VerticalScroll(id="detailbox"):
                yield Static(id="detail")
        yield Static(id="status")
        yield Footer()

    def on_mount(self) -> None:
        self._spinner = self.set_interval(0.08, self._tick, pause=True)
        self._refresh_chrome()
        self.query_one("#detail", Static).update(Text.from_markup(HELP))
        self.query_one("#search", Input).focus()
        for w in self.config.warnings:
            self.notify(w, severity="warning", timeout=12)

    async def on_unmount(self) -> None:
        await self.client.aclose()

    # ------------------------------------------------------------------ vyer

    def _refresh_chrome(self) -> None:
        parts = []
        for i, k in enumerate(E.KINDS, 1):
            label = f"{i} {E.KIND_LABEL[k]}"
            parts.append(f"[reverse] {label} [/]" if k == self.kind else f" {label} ")
        self.query_one("#tabs", Static).update("  ".join(parts))
        self.query_one("#search", Input).placeholder = f"Sök {E.KIND_LABEL[self.kind].lower()} …  (Enter)"

        self._refresh_status()

    def _refresh_status(self) -> None:
        crumbs = " › ".join(v.title for v in [*self.history, self.view] if v.title)
        if self.view.loaded or self.view.items:
            total = self.view.total if self.view.total is not None else len(self.view.items)
            count = f"  [{len(self.view.items)}/{total}]"
        else:
            count = ""
        auth = "inloggad" if self.client.has_auth else "ej inloggad"
        msg = f"  ⚠ {self.message}" if self.message else ""
        status = Text(overflow="ellipsis", no_wrap=True)
        if self._busy:
            _, label, started = max(self._busy.values(), key=lambda b: b[2])
            secs = int(time.monotonic() - started)
            status.append(f"{SPINNER[self._frame % len(SPINNER)]} {label}", style=BUSY_STYLE)
            status.append((f" ({secs} s)" if secs >= 1 else "") + "  ", style=BUSY_STYLE)
        status.append(f"{self.lang} · {auth} · {crumbs}{count}{msg}")
        self.query_one("#status", Static).update(status)

    # ------------------------------------------------------------------ laddningsindikator

    def _tick(self) -> None:
        self._frame += 1
        self._refresh_status()

    def _busy_start(self, group: str, label: str, widget_id: str | None) -> object:
        """Visa att något hämtas: spinner i statusraden direkt, och efter en kort stund
        en laddningsindikator över listan eller detaljrutan."""
        token = object()
        self._busy[group] = (token, label, time.monotonic())
        self._spinner.resume()
        self._refresh_status()
        if widget_id:
            def overlay() -> None:
                if self._busy.get(group, (None,))[0] is token:
                    self.query_one(widget_id).loading = True
            self.set_timer(OVERLAY_DELAY, overlay)
        return token

    def _busy_stop(self, group: str, token: object, widget_id: str | None) -> None:
        if self._busy.get(group, (None,))[0] is not token:
            return  # en nyare hämtning i samma grupp har tagit över
        del self._busy[group]
        if widget_id:
            self.query_one(widget_id).loading = False
        if not self._busy:
            self._spinner.pause()
        self._refresh_status()

    @property
    def _fetching(self) -> bool:
        return "fetch" in self._busy

    def _render_table(self) -> None:
        table = self.query_one("#results", DataTable)
        table.clear(columns=True)
        kind = self.view.kind
        # Bredden räknas från fönstret, inte tabellen: efter byte av layout är tabellens mått inaktuella
        width = self.size.width if self.stacked else self.size.width * 55 // 100
        widths = E.fit_widths(kind, width)
        for label, width in zip(E.COLUMNS[kind], widths):
            table.add_column(label, width=width)
        for i, item in enumerate(self.view.items):
            table.add_row(*E.row(kind, item, self.lang, wide=self.stacked), key=str(i))
        if self.view.items:
            table.move_cursor(row=min(self.view.cursor, len(self.view.items) - 1))
        self._show_detail()
        self._refresh_chrome()

    def _current(self) -> dict | None:
        if 0 <= self.view.cursor < len(self.view.items):
            return self.view.items[self.view.cursor]
        return None

    def _show_detail(self) -> None:
        item = self._current()
        box = self.query_one("#detail", Static)
        if item is None:
            box.update("")
            return
        if self.raw:
            # Historikrader: visa dokumentet från Elasticsearch, inte det som räknats fram ur det
            raw = item.get("_source", item) if self.view.kind == "event" else item
            box.update(JSON(json.dumps(raw, ensure_ascii=False, default=str)))
        else:
            box.update(E.render_detail(self.view.kind, item, self.lang, id(item) in self.fulls, self.web_base))

    def open_view(self, view: ViewState, push: bool = True) -> None:
        if push and (self.view.items or self.view.title):
            self.history.append(self.view)
        self.view = view
        self.kind = view.kind
        self.message = ""
        self._render_table()
        if not view.loaded:
            self._fetch(view, 0)
        self.query_one("#results", DataTable).focus()

    @work(exclusive=True, group="fetch")
    async def _fetch(self, view: ViewState, start: int) -> None:
        self.message = ""
        # Första sidan: indikator över listan. Fler träffar: bara i statusraden, listan finns kvar.
        widget = "#results" if start == 0 else None
        label = f"Hämtar {view.title}" if start == 0 else f"Hämtar fler ({len(view.items)}–{len(view.items) + E.PAGE})"
        token = self._busy_start("fetch", label, widget)
        try:
            items, total = await view.loader(start)
        except ApiError as exc:
            self.message = str(exc)
            view.loaded = True
            self._busy_stop("fetch", token, widget)
            if self.view is view:
                self._render_table()
            return
        except Exception as exc:  # oväntat fel ska inte krascha gränssnittet
            self.message = f"Oväntat fel: {exc.__class__.__name__}: {exc}"
            self._busy_stop("fetch", token, widget)
            if self.view is view:
                self._refresh_chrome()
            return
        finally:  # även när hämtningen avbryts av en ny
            self._busy_stop("fetch", token, widget)
        if total is None:  # hela listan på en gång: sortera här; sidindelade sorteras av servern
            items = E.sort_items(view.kind, items)
        view.items = items if start == 0 else [*view.items, *items]
        view.total = total
        view.loaded = True
        if self.view is view:
            self._render_table()
            if not view.items:
                self.message = "Inga träffar."
                self._refresh_chrome()

    @work(exclusive=True, group="full")
    async def _fetch_full(self, view: ViewState, item: dict) -> None:
        ep = E.full_endpoint(view.kind, item)
        if ep is None:
            self.notify("Posten saknar id att hämta med.", severity="warning")
            return
        token = self._busy_start("full", "Hämtar hela posten", "#detailbox")
        try:
            full = await self.client.get(*ep)
        except ApiError as exc:
            self.notify(str(exc), severity="error", timeout=8)
            return
        finally:
            self._busy_stop("full", token, "#detailbox")
        if isinstance(full, dict):
            item.update(full)
            self.fulls.add(id(item))
        if self.view is view and self._current() is item:
            self._show_detail()

    # ------------------------------------------------------------------ händelser

    def on_input_submitted(self, event: Input.Submitted) -> None:
        q = event.value.strip()
        title = f'Sök "{q}"' if q else f"Alla {E.KIND_LABEL[self.kind].lower()}"
        view = ViewState(self.kind, title, E.search_loader(self.client, self.kind, q))
        self.history.clear()
        self.view = ViewState(self.kind, "", E.empty())  # undvik att roten läggs i historiken
        self.roots[self.kind] = view
        self.open_view(view, push=False)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key is None or event.row_key.value is None:
            return
        self.view.cursor = int(event.row_key.value)
        self._show_detail()
        if self.view.has_more and not self._fetching and self.view.cursor >= len(self.view.items) - 5:
            self._fetch(self.view, len(self.view.items))

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        item = self._current()
        if self.view.kind == "event":  # historikraden är redan hel
            return
        if item is not None and id(item) not in self.fulls:
            self._fetch_full(self.view, item)

    # ------------------------------------------------------------------ åtgärder

    def action_kind(self, kind: str) -> None:
        self.kind = kind
        self.history.clear()
        self.view = self.roots.get(kind) or ViewState(kind, "", E.empty())
        self.message = ""
        self._render_table()
        self.query_one("#search", Input).focus()

    def action_focus_search(self) -> None:
        self.query_one("#search", Input).focus()

    def action_back(self) -> None:
        if isinstance(self.focused, Input):
            self.query_one("#results", DataTable).focus()
            return
        if not self.history:
            return
        self.view = self.history.pop()
        self.kind = self.view.kind
        self.message = ""
        self._render_table()
        if not self.view.loaded:
            self._fetch(self.view, 0)

    def action_related(self) -> None:
        item = self._current()
        if item is None:
            return
        options = E.related(self.client, self.view.kind, item, self.lang)
        if not options:
            self.notify("Inget relaterat att visa för den här posten.")
            return

        def chosen(opt: E.Related | None) -> None:
            if opt is not None:
                self.open_view(ViewState(opt.kind, opt.title, opt.loader))

        self.push_screen(RelatedMenu(options), chosen)

    def action_history(self) -> None:
        item = self._current()
        if item is None:
            return
        kind = self.view.kind
        if kind not in ("publication", "project"):
            self.notify("Historik finns bara för publikationer och projekt.", severity="warning")
            return
        if kind == "publication" and self.client.config.logs is None:
            self.notify("Historik för publikationer kräver [services.logs] i inställningsfilen "
                        "(se config.example.toml).", severity="warning", timeout=8)
            return
        if not (item.get("Id") or kind == "project" and item.get("ID")):
            self.notify("Posten saknar id att söka historik med.", severity="warning")
            return
        rel = E.history_related(self.client, kind, item, self.lang)
        self.open_view(ViewState(rel.kind, rel.title, rel.loader))

    def action_layout(self) -> None:
        self.stacked = not self.stacked
        self.query_one("#main").set_class(self.stacked, "stacked")
        self._render_table()

    def on_resize(self) -> None:
        if self.is_mounted:  # kolumnbredderna följer terminalens bredd
            self._render_table()

    def action_raw(self) -> None:
        self.raw = not self.raw
        self._show_detail()

    def action_lang(self) -> None:
        self.lang = "en" if self.lang == "sv" else "sv"
        self._render_table()

    def action_copy_id(self) -> None:
        item = self._current()
        if item is None:
            return
        value = E.primary_id(self.view.kind, item)
        if not _system_copy(value):
            # OSC 52 – fungerar bara i terminaler som stöder det (inte macOS Terminal.app).
            self.copy_to_clipboard(value)
        self.notify(f"Kopierade {value}")

    def action_open_web(self) -> None:
        item = self._current()
        url = E.web_url(self.view.kind, item, self.lang, self.web_base) if item else ""
        if url:
            webbrowser.open(url)
            self.notify(f"Öppnar {url}")
        else:
            self.notify("Ingen webbadress känd för den här typen.", severity="warning")

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    def _table(self) -> DataTable:
        return self.query_one("#results", DataTable)

    def action_down(self) -> None:
        self._table().action_cursor_down()

    def action_up(self) -> None:
        self._table().action_cursor_up()

    def action_top(self) -> None:
        self._table().action_scroll_top()
        if self.view.items:
            self._table().move_cursor(row=0)

    def action_bottom(self) -> None:
        if self.view.items:
            self._table().move_cursor(row=len(self.view.items) - 1)

    def action_pagedown(self) -> None:
        self._table().action_page_down()

    def action_pageup(self) -> None:
        self._table().action_page_up()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog=cfgmod.command(), description="Terminalgränssnitt för research.chalmers.se:s API:er."
    )
    parser.add_argument("--config", metavar="FIL", type=Path, help="inställningsfil (standard visas av --init)")
    parser.add_argument("--init", action="store_true", help="skapa en tom inställningsfil och avsluta")
    parser.add_argument("--import-config", metavar="FIL", type=Path,
                        help="kopiera en inställningsfil du har fått till rätt plats och avsluta")
    args = parser.parse_args(argv)

    try:
        if args.init:
            path = cfgmod.write_template(args.config)
            print(f"Skapade {path}\nFyll i adresserna (och ev. user/password) och kör sedan {cfgmod.command()}.")
            return
        if args.import_config:
            path = cfgmod.import_file(args.import_config, args.config)
            print(f"Kopierade inställningsfilen till {path}\nStarta med: {cfgmod.command()}")
            return
        try:
            config = cfgmod.load(args.config)
        except ConfigError:
            missing = args.config is None and not cfgmod.default_path().exists()
            if not (missing and _interactive()):
                raise
            config = _ask_for_config()
            if config is None:
                sys.exit(2)
    except ConfigError as exc:
        if _FROZEN and args.config is None and not cfgmod.default_path().exists():
            # Installerad exe: "kör research-tui --init" hjälper ingen som startar från Start-menyn.
            exc = ConfigError(
                "Inställningsfilen saknas.\n"
                "Kör installationsprogrammet igen och välj filen du har fått, eller lägg den här:\n"
                f"  {cfgmod.default_path()}"
            )
        print(exc, file=sys.stderr)
        _pause_before_exit()
        sys.exit(2)
    app = ResearchApp(config)
    app.run()
    if app.return_code:
        _pause_before_exit()
        sys.exit(app.return_code)


# Paketerad exe (PyInstaller), startad från Start-menyn: konsolfönstret stängs när programmet
# avslutas, så ett felmeddelande skulle försvinna innan någon hinner läsa det.
_FROZEN = getattr(sys, "frozen", False)


def _interactive() -> bool:
    return all(s is not None and s.isatty() for s in (sys.stdin, sys.stdout))


def _dropped_path(answer: str, posix: bool | None = None) -> Path | None:
    """Sökvägen ur det som klistrades in när en fil drogs till terminalfönstret.

    Windows Terminal sätter citattecken runt sökvägar med mellanslag; Terminal.app på Mac
    skyddar mellanslag med bakstreck i stället.
    """
    text = answer.strip()
    if not text:
        return None
    if posix is None:
        posix = os.name == "posix"
    if posix:
        try:
            parts = shlex.split(text)
        except ValueError:
            parts = [text]
        text = parts[0] if len(parts) == 1 else text
    elif len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    return Path(text)


def _ask_for_config() -> Config | None:
    """Ingen inställningsfil: be om den man har fått och kopiera den till rätt plats."""
    print(
        "Inställningsfilen saknas.\n"
        "Dra in filen du har fått till det här fönstret, eller skriv sökvägen, och tryck Enter.\n"
        f"Den kopieras till {cfgmod.default_path()}\n"
        "Tom rad avbryter."
    )
    while True:
        try:
            src = _dropped_path(input("> "))
        except (EOFError, KeyboardInterrupt):
            return None
        if src is None:
            return None
        try:
            path = cfgmod.import_file(src)
            config = cfgmod.load()
        except ConfigError as exc:
            print(f"{exc}\nFörsök igen, eller tryck Enter för att avbryta.")
            continue
        print(f"Kopierade till {path}")
        return config


def _pause_before_exit() -> None:
    if _FROZEN and sys.stdin is not None and sys.stdin.isatty():
        try:
            input("\nTryck Enter för att stänga.")
        except (EOFError, KeyboardInterrupt):
            pass


if __name__ == "__main__":
    main()
