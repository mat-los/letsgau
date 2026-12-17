"""Site build stage: Jinja2 renders the static website into ``site/``.

* ``/`` redirects to the stored language (or the default language). ``404.html``, which
  GitHub Pages serves for every missing path (e.g. a day page that has passed), redirects
  to the start page in the language of that path.
* ``/<lang>/`` shows today, ``/<lang>/<YYYY-MM-DD>/`` one page per day for
  ``window.display_days`` days. Every event is complete in the HTML (no
  JavaScript needed to read it); ``static/app.js`` only adds filters, search,
  grouping and swiping.
* Links between pages are relative, so the site works on a custom domain and on
  ``<owner>.github.io/<repo>/``; canonical and hreflang URLs use ``site.base_url``.

The build aborts if placeholders are left in ``config.yaml`` or ``site.owner``
does not match ``GITHUB_REPOSITORY_OWNER`` (when that variable is set, i.e. in
GitHub Actions), so a copied configuration never goes live in a fork.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import sys
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import cached_property
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from letsgau import feeds, runlog
from letsgau.config import DEFAULT_CONFIG_PATH, Config, find_placeholders
from letsgau.models import Event, EventsFile, EventStatus, PlacesFile, RunEvent, RunsFile, State
from letsgau.util import DATA_DIR

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES_DIR = REPO_ROOT / "templates"
STATIC_DIR = REPO_ROOT / "static"
I18N_DIR = REPO_ROOT / "i18n"
SITE_DIR = Path("site")
WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class BuildError(Exception):
    """The site must not be built (placeholders, wrong owner, invalid data)."""


# --- guards -------------------------------------------------------------------------


def guard(config: Config, config_text: str, config_path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Abort on unfilled placeholders or a foreign ``site.owner``."""
    placeholders = find_placeholders(config_text)
    if placeholders:
        listed = ", ".join(f"line {line}: {token}" for line, token in placeholders)
        raise BuildError(f"{config_path} still contains placeholders ({listed}); run letsgau init")
    repo_owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "").strip()
    if repo_owner and repo_owner.casefold() != config.site.owner.casefold():
        raise BuildError(
            f"site.owner is {config.site.owner!r} but this repository belongs to "
            f"{repo_owner!r}; set your own site.owner (and the rest of instance/) first"
        )


# --- days and events ----------------------------------------------------------------


def weekdays_in(spec: str) -> set[int]:
    """``mon-fri`` -> {0..4}, ``sat,sun`` -> {5, 6}."""
    result: set[int] = set()
    for part in spec.split(","):
        if "-" in part:
            start, end = (WEEKDAY_KEYS.index(p) for p in part.split("-", 1))
            span = range(start, end + 1) if start <= end else [*range(start, 7), *range(end + 1)]
            result.update(span)
        else:
            result.add(WEEKDAY_KEYS.index(part))
    return result


def active_on(event: Event, day: date) -> bool:
    s = event.schedule
    if not s.start_date <= day <= s.last_date:
        return False
    if s.dates:
        return day in s.dates
    return True


def is_multi_day(event: Event) -> bool:
    return event.schedule.last_date > event.schedule.start_date


def runs_daily(event: Event) -> bool:
    """True for a multi-day event that takes place on every day from start to end (a
    Christmas market, an exhibition, a festival weekend). Only for these is the end date
    shown: for a series with gaps (a weekly market, a course, film screenings) the last stored
    date is often just the end of the crawl window."""
    s = event.schedule
    if not is_multi_day(event):
        return False
    return not s.dates or len(set(s.dates)) == (s.last_date - s.start_date).days + 1


MORE_DATES = 3
"""Next dates listed in the details of a series."""


def next_dates(event: Event, day: date) -> list[date]:
    """The next :data:`MORE_DATES` dates of a series after ``day`` (none for other events)."""
    s = event.schedule
    if not is_multi_day(event) or runs_daily(event) or not s.dates:
        return []
    return sorted(d for d in set(s.dates) if d > day)[:MORE_DATES]


def more_dates(t: Texts, event: Event, day: date) -> str:
    """The next dates of a series ("Weitere Termine: Fr 20.11. 20:00, ..."), else empty."""
    parts = []
    for d in next_dates(event, day):
        text = f"{t['weekdays_short'][d.weekday()]} {format_date(t, d, 'short')}"
        time = time_on(event, d)
        parts.append(f"{text} {time}" if time else text)
    return t("more_dates", dates=", ".join(parts)) if parts else ""


def is_timed(event: Event) -> bool:
    """True for a single-day event with a known start time.

    All-day, multi-day and events without a start time are "untimed" and come
    first in the day list.
    """
    s = event.schedule
    return not (s.all_day or s.start_time is None or is_multi_day(event))


def hours_today(event: Event, day: date) -> str | None:
    """Opening hours that apply on ``day`` (``16:00–20:00``), if known.

    An entry for the date wins over one for its weekday. An entry whose start and end are
    equal is a start time (a film screening, a show), not a range: it is returned as ``20:00``.
    """
    entries = event.schedule.opening_hours or []
    by_date = [h for h in entries if h.days[0].isdigit()]
    by_weekday = [h for h in entries if not h.days[0].isdigit()]
    for hours in by_date:
        if day.isoformat() in hours.days.split(","):
            return hours.from_ if hours.from_ == hours.to else f"{hours.from_}–{hours.to}"
    for hours in by_weekday:
        if day.weekday() in weekdays_in(hours.days):
            return hours.from_ if hours.from_ == hours.to else f"{hours.from_}–{hours.to}"
    return None


def time_on(event: Event, day: date) -> str | None:
    """The start time shown for ``event`` on ``day``, or None.

    Single-day events: their start time. Multi-day events: the start of that day's entry of
    ``opening_hours`` (a screening's start time, or the opening time of a market or an
    exhibition, see :func:`end_on`), or the common start time of an event on single dates
    (``dates``).
    """
    s = event.schedule
    if s.all_day:
        return None
    if not is_multi_day(event):
        return s.start_time
    hours = hours_today(event, day)
    if hours is not None:
        return hours.split("–")[0]
    return s.start_time if s.dates else None


def end_on(event: Event, day: date) -> str | None:
    """The end time on ``day``, shown below the start time: a single-day event's end time, or
    the closing time of a multi-day event's opening hours (``13:00`` for a market open
    ``07:30–13:00``); None for screenings and events without a known end."""
    s = event.schedule
    if s.all_day:
        return None
    if not is_multi_day(event):
        return s.end_time if s.start_time and s.end_time else None
    hours = hours_today(event, day)
    return hours.split("–")[1] if hours and "–" in hours else None


@dataclass
class Row:
    """One event row on a day page."""

    event: Event
    children: list[Event] = field(default_factory=list)
    parent: Event | None = None
    """Set for a program item rendered on its own (its main event is not on this day)."""
    standalone_copy_of: Event | None = None
    """Set for the hidden copy of a program item that filters can reveal."""
    time: str | None = None
    """Start time on this day (:func:`time_on`)."""
    end: str | None = None
    """Closing time on this day for opening hours (:func:`end_on`)."""

    @property
    def timed(self) -> bool:
        return self.time is not None


@dataclass
class DayView:
    day: date
    rows: list[Row]
    count: int


def sort_key(event: Event, day: date | None = None) -> tuple[bool, str, str]:
    """Day list order: untimed events first, then by start time, then by title.

    With ``day``, the start time on that day (:func:`time_on`) counts, so a film shown at
    20:00 sorts among the evening events.
    """
    time = time_on(event, day) if day else (event.schedule.start_time if is_timed(event) else None)
    return (time is not None, time or "", event.title.de.casefold())


def day_view(events: Sequence[Event], day: date) -> DayView:
    """Rows for one day: main events with their program items of that day."""
    today = [e for e in events if active_on(e, day)]
    by_id = {e.id: e for e in today}
    children: dict[str, list[Event]] = {}
    rows: list[Row] = []
    copies: list[Row] = []
    for event in sorted(today, key=lambda e: sort_key(e, day)):
        time = time_on(event, day)
        if event.parent_id and event.parent_id in by_id:
            children.setdefault(event.parent_id, []).append(event)
            copies.append(
                Row(
                    event=event,
                    standalone_copy_of=by_id[event.parent_id],
                    time=time,
                    end=end_on(event, day),
                )
            )
        else:
            rows.append(Row(event=event, time=time, end=end_on(event, day)))
    for row in rows:
        row.children = children.get(row.event.id, [])
    count = len(rows) + sum(len(r.children) for r in rows)
    return DayView(day=day, rows=rows + copies, count=count)


# --- rendering ----------------------------------------------------------------------


def load_i18n(lang: str) -> dict[str, Any]:
    return yaml.safe_load((I18N_DIR / f"{lang}.yaml").read_text(encoding="utf-8"))


class Texts(dict[str, Any]):
    """UI strings with ``t('key', name=value)`` formatting."""

    def __call__(self, key: str, **values: Any) -> str:
        text = self[key]
        return str(text).format(**values) if values else str(text)


def join_names(t: Texts, names: Sequence[str]) -> str:
    """``A``, ``A und B``, ``A, B und C`` (the word from the UI strings)."""
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} {t('and')} {names[-1]}"


def format_date(t: Texts, day: date, style: str = "long") -> str:
    return t(
        f"date_{style}",
        weekday=t["weekdays"][day.weekday()],
        day=day.day,
        month=t["months"][day.month - 1],
        month_num=day.month,
        year=day.year,
    )


@dataclass
class Site:
    """Everything the templates need besides the page itself."""

    config: Config
    events: list[Event]
    places: PlacesFile | None
    today: date
    days: list[date]
    generated_at: datetime
    content_pages: dict[str, dict[str, str]] = field(default_factory=dict)
    """lang -> path -> title of the content pages, in footer order."""
    header_pages: dict[str, dict[str, str]] = field(default_factory=dict)
    """lang -> path -> title of the pages linked in the header (about, missing event)."""
    warnings: list[str] = field(default_factory=list)
    state: State = field(default_factory=State)
    """``data/state.json``: the last runs of the jobs, shown in the footer."""
    runs: RunsFile | None = None
    """``data/runs.json``: the latest runs, shown on the "recent changes" page."""
    stored: list[Event] = field(default_factory=list)
    """All stored events, postponed ones included (the "recent changes" page)."""

    @cached_property
    def date_bar(self) -> list[tuple[date, int]]:
        """(day, number of events) for every displayed day."""
        return [(d, day_view(self.events, d).count) for d in self.days]

    def drive_time(self, place: str) -> float | None:
        if not self.places:
            return None
        for p in self.places.places:
            if place in (p.name, p.municipality):
                return p.drive_time_minutes
        return None


HEADER_PAGES = ("about", "missing-event")
"""Content pages linked in the header; the others are linked in the footer."""

NOINDEX_PAGES = ("imprint",)
"""Content pages kept out of search results (and the sitemap) even with ``site.indexing``:
the imprint carries the owner's name; the feedback page is noindex too."""


def make_env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(TEMPLATES_DIR),
        autoescape=select_autoescape(["html", "xml"]),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["tojson_compact"] = lambda v: json.dumps(
        v, ensure_ascii=False, separators=(",", ":")
    )
    return env


def web_manifest(config: Config) -> str:
    """``site.webmanifest``: name, start page and icons for "add to home screen"."""
    t = Texts(load_i18n(config.default_language))
    icons = [
        {"src": f"assets/icon-{size}.png", "sizes": f"{size}x{size}", "type": "image/png"}
        for size in (192, 512)
    ]
    icons.append({"src": "assets/icon.svg", "sizes": "any", "type": "image/svg+xml"})
    manifest = {
        "name": f"{config.site.name} - {t('title_suffix', region=config.region.label)}",
        "short_name": config.site.name,
        "start_url": f"{config.default_language}/",
        "scope": "./",
        "display": "standalone",
        "background_color": "#f7f6f1",
        "theme_color": "#22211e",
        "icons": icons,
    }
    return json.dumps(manifest, ensure_ascii=False, indent=1) + "\n"


def page_path(lang: str, day: date | None = None) -> str:
    """Site-relative path of a page, e.g. ``de/2026-11-14/``."""
    return f"{lang}/{day.isoformat()}/" if day else f"{lang}/"


def base_context(site: Site, lang: str, depth: int) -> dict[str, Any]:
    config = site.config
    t = Texts(load_i18n(lang))
    local = site.generated_at.astimezone(ZoneInfo(config.site.timezone))
    return {
        "site": site,
        "config": config,
        "lang": lang,
        "langs": config.site.languages,
        # names for the flags of the language switcher ("Deutsch", "English")
        "lang_names": {other: load_i18n(other)["lang_name"] for other in config.site.languages},
        "t": t,
        "root": "../" * depth,
        "base_url": config.site.base_url.rstrip("/") + "/",
        # "Events in Schongau und Altenstadt": the configured municipalities
        "coverage": t(
            "coverage",
            places=join_names(t, [m.label for m in config.region.municipalities]),
        ),
        "updated": f"{format_date(t, local.date(), 'short')} {local:%H:%M}",
        "updated_iso": site.generated_at.isoformat(),
        "job_runs": job_runs(t, site.state, ZoneInfo(config.site.timezone)),
        "changes_path": CHANGES_PATH.get(lang, CHANGES_PATH["en"]),
        "tag_label": {tag.id: getattr(tag, lang) for tag in config.tags},
        "fmt": lambda d, style="long": format_date(t, d, style),
        "date_bar": site.date_bar,
        "quick": {"today": site.today, "tomorrow": site.today + timedelta(days=1)},
        "current_day": None,
        "hours_today": hours_today,
        "time_on": time_on,
        "is_multi_day": is_multi_day,
        "runs_daily": runs_daily,
        "place_parts": place_parts,
        "venue_line": venue_line,
        "more_dates": lambda e, d: more_dates(t, e, d),
        "Status": EventStatus,
    }


def render_day(env: Environment, site: Site, lang: str, day: date, *, is_index: bool) -> str:
    view = day_view(site.events, day)
    ctx = base_context(site, lang, depth=1 if is_index else 2)
    t: Texts = ctx["t"]
    index = site.days.index(day)
    date_text = format_date(t, day)
    label = site.config.region.label
    if is_index:
        # the start page shows today's list under a general address: its title and its share
        # preview (WhatsApp & co. keep that for days) name no date. It is its own canonical: it
        # is the one permanent address, while a dated page is gone after its day (404)
        places = join_names(t, [m.label for m in site.config.region.municipalities])
        meta = {
            "canonical": page_path(lang),
            "title": t("index_title", label=label),
            "page_label": "",
            "description": t("index_description", label=label, places=places),
        }
    else:
        meta = {
            "canonical": page_path(lang, day),
            "title": t("day_title", label=label, date=date_text),
            "page_label": date_text,
            "description": t(
                "day_description_one" if view.count == 1 else "day_description",
                count=view.count,
                label=label,
                date=date_text,
            ),
        }
    ctx.update(
        view=view,
        day=day,
        is_index=is_index,
        **meta,
        prev_day=site.days[index - 1] if index > 0 else None,
        next_day=site.days[index + 1] if index + 1 < len(site.days) else None,
        current_day=day,
        drive_time=site.drive_time,
        ld=feeds.json_ld(
            view.rows,
            lang,
            ctx["base_url"] + page_path(lang, day),
            ZoneInfo(site.config.site.timezone),
        ),
    )
    return env.get_template("day.html").render(**ctx)


SEARCH_PATH = "data/search.{lang}.json"
"""Search index per language, fetched by static/search.js on the first search."""


def fold(text: str) -> str:
    """Lower case without accents (``Füssen`` -> ``fussen``); search.js folds the same way."""
    text = unicodedata.normalize("NFD", text.lower().replace("ß", "ss"))
    return "".join(c for c in text if not unicodedata.combining(c))


def place_parts(event: Event) -> tuple[str, str]:
    """(spot, place) for the event row: where in the place (the venue name, e.g.
    ``Marienplatz``) and the place itself. The spot is empty without a venue name; the place is
    empty when the venue name already contains it (``Eissporthalle Peiting``)."""
    v = event.venue
    spot = (v.name or "").strip()
    if not spot or spot.casefold() == v.place.casefold():
        return "", v.place
    if v.place.casefold() in spot.casefold():
        return spot, ""
    return spot, v.place


def venue_line(event: Event) -> str:
    """``name, address`` for the details of an event; empty without an address, since the
    row already shows the venue name and place (:func:`place_parts`)."""
    v = event.venue
    return ", ".join(x for x in (v.name, v.address) if x) if v.address else ""


def search_index(site: Site, lang: str) -> dict[str, Any]:
    """All events of the displayed days, each once on its first displayed day, sorted.

    Entry keys: ``d`` day, ``u`` time column (start time or empty), ``n`` title, ``o`` spot
    and ``p`` place (:func:`place_parts`),
    ``g`` tags, ``h`` link anchor, ``t`` description, ``v`` venue line, ``l`` primary source
    URL (``t``, ``v``, ``l`` for the expanded hit), ``s`` folded search text (title, place,
    venue, description, main event and the category names in every language), ``x`` status
    (only when not scheduled: cancelled, postponed). A hit that lasts beyond its
    day says so (#119): ``r`` the end badge of an event that runs every day ("bis 20.11."),
    or for a series with gaps ``c`` the number of later dates ("+3 Termine") and ``m`` the
    next ones ("Weitere Termine: ...").
    """
    t = Texts(load_i18n(lang))
    by_id = {e.id: e for e in site.events}
    # category names in every language, so "Konzert" or "concert" finds the whole category
    tag_names = {
        tag.id: " ".join(getattr(tag, code) for code in site.config.site.languages)
        for tag in site.config.tags
    }
    entries: list[tuple[date, tuple[bool, str, str], dict[str, Any]]] = []
    for event in site.events:
        day = next((d for d in site.days if active_on(event, d)), None)
        if day is None:
            continue
        parent = by_id.get(event.parent_id) if event.parent_id else None
        time = time_on(event, day)
        lasts: dict[str, Any] = {}
        if runs_daily(event):
            last = event.schedule.last_date
            lasts["r"] = (
                t("last_day")
                if last == day
                else t("until_short", date=format_date(t, last, "short"))
            )
        elif later := len({d for d in event.schedule.dates or () if d > day}):
            lasts["c"] = t("later_dates", count=later) if later > 1 else t("later_date")
            lasts["m"] = more_dates(t, event, day)
        anchor = event.id
        if parent is not None and not active_on(parent, day):
            anchor = ""  # shown as a standalone copy there, which has no anchor
        text = " ".join(
            x
            for x in (
                getattr(event.title, lang),
                event.venue.place,
                event.venue.name or "",
                getattr(event.description, lang),
                getattr(parent.title, lang) if parent else "",
                *(tag_names.get(tag, "") for tag in event.tags),
            )
            if x
        )
        spot, shown_place = place_parts(event)
        entries.append(
            (
                day,
                sort_key(event, day),
                {
                    "d": day.isoformat(),
                    "u": time or "",
                    "n": getattr(event.title, lang),
                    "o": spot,
                    "p": shown_place,
                    "g": event.tags,
                    "h": anchor,
                    "t": getattr(event.description, lang),
                    "v": venue_line(event),
                    "l": next((s.url for s in event.sources if s.primary), event.sources[0].url),
                    "s": fold(text),
                    **lasts,
                    **(
                        {"x": event.status.value}
                        if event.status is not EventStatus.SCHEDULED
                        else {}
                    ),
                },
            )
        )
    entries.sort(key=lambda e: (e[0], e[1]))
    return {
        "generated_at": site.generated_at.isoformat(),
        "events": [entry for _, _, entry in entries],
    }


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _load_events(data_dir: Path) -> list[Event]:
    """The stored events the site shows: postponed ones are left out everywhere (day pages,
    search, feeds); the event at its new date is a separate entry."""
    path = data_dir / "events.json"
    if not path.exists():
        return []
    try:
        events = EventsFile.model_validate_json(path.read_text(encoding="utf-8")).events
    except ValueError as exc:
        raise BuildError(f"{path} is invalid: {exc}") from exc
    return [e for e in events if e.status is not EventStatus.POSTPONED]


def _load_state(data_dir: Path) -> State:
    path = data_dir / "state.json"
    if not path.exists():
        return State()
    try:
        return State.model_validate_json(path.read_text(encoding="utf-8"))
    except ValueError:  # the footer line is not worth failing the build
        return State()


FOOTER_JOBS = ("events", "discovery", "geo")
"""Jobs whose last run the footer shows, next to "last updated" (the build)."""


@dataclass
class JobRun:
    """One job in the footer: its label, when it last ran, and whether that run failed."""

    label: str
    when: str
    failed: bool
    note: str
    """Tooltip: OK, or the failure and the last successful run."""


def job_runs(t: Texts, state: State, tz: ZoneInfo) -> list[JobRun]:
    """The footer's run line: per job its latest run (a failed one if that came last)."""

    def stamp(at: datetime) -> str:
        local = at.astimezone(tz)
        return f"{format_date(t, local.date(), 'short')} {local:%H:%M}"

    runs = []
    for job in FOOTER_JOBS:
        ok, failed = state.last_run.get(job), state.last_failed.get(job)
        if failed and (ok is None or failed >= ok):
            note = t("run_failed") + (f"; {t('run_last_ok')}: {stamp(ok)}" if ok else "")
            runs.append(JobRun(t(f"run_{job}"), stamp(failed), True, note))
        elif ok:
            runs.append(JobRun(t(f"run_{job}"), stamp(ok), False, t("run_ok")))
    return runs


def _load_stored(data_dir: Path) -> list[Event]:
    path = data_dir / "events.json"
    if not path.exists():
        return []
    return EventsFile.model_validate_json(path.read_text(encoding="utf-8")).events


def _load_places(data_dir: Path) -> PlacesFile | None:
    path = data_dir / "places.json"
    if not path.exists():
        return None
    return PlacesFile.model_validate_json(path.read_text(encoding="utf-8"))


def local_today(config: Config, now: datetime | None = None) -> date:
    now = now or datetime.now(UTC)
    return now.astimezone(ZoneInfo(config.site.timezone)).date()


def build(
    config: Config,
    *,
    data_dir: Path = DATA_DIR,
    site_dir: Path = SITE_DIR,
    now: datetime | None = None,
    content_dir: Path | None = None,
) -> Site:
    """Render the whole site into ``site_dir`` (replacing it)."""
    content_dir = content_dir or CONTENT_DIR
    now = (now or datetime.now(UTC)).replace(microsecond=0)
    today = local_today(config, now)
    site = Site(
        config=config,
        events=_load_events(data_dir),
        places=_load_places(data_dir),
        today=today,
        days=[today + timedelta(days=i) for i in range(config.window.display_days)],
        generated_at=now,
        state=_load_state(data_dir),
        runs=runlog.load_runs(data_dir),
        stored=_load_stored(data_dir),
    )
    env = make_env()
    pages = load_content(config, content_dir)
    nav = {
        "about": "nav_about",
        "missing-event": "nav_missing",
        "imprint": "nav_imprint",
        "privacy": "nav_privacy",
    }
    for page in pages:
        label = Texts(load_i18n(page.lang))(nav[page.name]) if page.name in nav else page.title
        target = site.header_pages if page.name in HEADER_PAGES else site.content_pages
        target.setdefault(page.lang, {})[page.path] = label
    for lang in config.site.languages:
        t = Texts(load_i18n(lang))
        site.content_pages.setdefault(lang, {})[FEEDBACK_PATH] = t("nav_feedback")
    if site_dir.exists():
        shutil.rmtree(site_dir)
    site_dir.mkdir(parents=True)
    shutil.copytree(STATIC_DIR, site_dir / "assets", ignore=shutil.ignore_patterns("*.md"))
    if config.site.share_image:
        image = REPO_ROOT / config.site.share_image
        if not image.is_file():
            raise BuildError(f"site.share_image: {config.site.share_image} not found")
        shutil.copyfile(image, site_dir / "share.png")
    write(site_dir / "site.webmanifest", web_manifest(config))

    for lang in config.site.languages:
        for day in site.days:
            write(
                site_dir / page_path(lang, day) / "index.html",
                render_day(env, site, lang, day, is_index=False),
            )
        write(
            site_dir / page_path(lang) / "index.html",
            render_day(env, site, lang, today, is_index=True),
        )
    t0 = Texts(load_i18n(config.default_language))
    write(
        site_dir / "index.html",
        env.get_template("redirect.html").render(
            langs=config.site.languages,
            default=config.default_language,
            site=site,
            title_suffix=t0("title_suffix", region=config.region.label),
            share_title=t0("index_title", label=config.region.label),
            share_description=t0(
                "index_description",
                label=config.region.label,
                places=join_names(t0, [m.label for m in config.region.municipalities]),
            ),
        ),
    )
    write(
        site_dir / "404.html",
        env.get_template("not_found.html").render(
            langs=config.site.languages,
            default=config.default_language,
            site=site,
            title_suffix=t0("title_suffix", region=config.region.label),
            base_path=urlsplit(config.site.base_url).path.rstrip("/"),
        ),
    )
    for page in pages:
        write(site_dir / page.lang / page.path / "index.html", render_content(env, site, page))
    intros = {p.lang: p for p in load_content(config, content_dir, only=("feedback",))}
    for lang in config.site.languages:
        write(
            site_dir / lang / FEEDBACK_PATH / "index.html",
            render_feedback(env, site, lang, intros.get(lang)),
        )
    for lang in config.site.languages:
        write(
            site_dir / lang / CHANGES_PATH.get(lang, CHANGES_PATH["en"]) / "index.html",
            render_changes(env, site, lang),
        )
    (site_dir / ".nojekyll").write_text("", encoding="utf-8")
    cname = custom_domain(config.site.base_url)
    if cname:
        (site_dir / "CNAME").write_text(cname + "\n", encoding="utf-8")
    coverage = {lang: base_context(site, lang, 0)["coverage"] for lang in config.site.languages}
    by_name: dict[str, dict[str, str]] = {}
    for page in pages:
        if page.name not in NOINDEX_PAGES:  # noindex pages stay out of the sitemap
            by_name.setdefault(page.name, {})[page.lang] = f"{page.path}/"
    extra = [paths for paths in by_name.values() if len(paths) == len(config.site.languages)]
    feeds.write_all(site, site_dir, coverage, extra)
    for lang in config.site.languages:
        write(
            site_dir / SEARCH_PATH.format(lang=lang),
            json.dumps(search_index(site, lang), ensure_ascii=False, separators=(",", ":")),
        )
    if not config.site.indexing:
        site.warnings.append("site.indexing is false: pages carry noindex (hidden from search)")
    for warning in site.warnings:
        print(f"warning: build: {warning}", file=sys.stderr)
    return site


# --- content pages (Phase 8) -------------------------------------------------------------

CONTENT_DIR = Path("instance/content")
CONTENT_PAGES = {  # page name -> path per language
    "about": {"de": "about", "en": "about"},
    "missing-event": {"de": "fehlt-mein-event", "en": "missing-event"},
    "imprint": {"de": "impressum", "en": "imprint"},
    "privacy": {"de": "datenschutz", "en": "privacy"},
}
FEEDBACK_PATH = "feedback"
TODO_RE = re.compile(r"\[TODO:[^\]]*\]")


@dataclass
class ContentPage:
    name: str
    lang: str
    path: str
    title: str
    html: str
    todos: list[str]


def mail_link(address: str, subject: str = "") -> str:
    """The contact address as a link that simple scrapers do not find: the HTML holds only
    the parts and "user [at] domain [dot] tld"; ``static/mail.js`` builds the mailto link."""
    if "@" not in address:
        return address
    user, domain = address.split("@", 1)
    shown = f"{user} [at] {domain.replace('.', ' [dot] ')}"
    attrs = f'class="mail" data-u="{html.escape(user)}" data-d="{html.escape(domain)}"'
    if subject:
        attrs += f' data-s="{html.escape(quote(subject))}"'
    return f"<a {attrs}>{html.escape(shown)}</a>"


def content_context(config: Config, lang: str | None = None) -> dict[str, Any]:
    """Values for the Jinja placeholders of the content pages; ``municipalities`` is
    "A, B und C" in ``lang`` (without a language: "A, B, C")."""
    repo = os.environ.get("GITHUB_REPOSITORY") or f"{config.site.owner}/letsgau"
    names = [m.label for m in config.region.municipalities]
    return {
        "site_name": config.site.name,
        # the operator's name for the imprint, from the environment (repository variable
        # IMPRINT_NAME in the workflow), so it is not in the public repository
        "imprint_name": os.environ.get("LETSGAU_IMPRINT_NAME", "").strip(),
        "region_label": config.region.label,
        "municipalities": join_names(Texts(load_i18n(lang)), names) if lang else ", ".join(names),
        "display_days": config.window.display_days,
        "contact_email": config.site.contact_email,
        "mail_link": lambda subject="": mail_link(config.site.contact_email, subject),
        "base_url": config.site.base_url.rstrip("/"),
        "repo_url": f"https://github.com/{repo}",
        "feedback_endpoint": config.site.feedback_form_endpoint,
        "instagram_posts": config.instagram.posts_per_account,
        "goatcounter": config.site.goatcounter,
    }


def render_markdown(
    text: str, config: Config, lang: str | None = None
) -> tuple[str, str, list[str]]:
    """Fill config values (Jinja) and convert to HTML; returns (title, html, todos)."""
    import markdown

    filled = Environment(undefined=StrictUndefined, autoescape=False).from_string(text)
    body = filled.render(**content_context(config, lang)).strip()
    title = ""
    if body.startswith("# "):
        first, _, body = body.partition("\n")
        title = first[2:].strip()
    html = markdown.markdown(body, extensions=["extra", "sane_lists"], output_format="html")
    return title, html, TODO_RE.findall(body)


def load_content(
    config: Config, content_dir: Path, only: Sequence[str] | None = None
) -> list[ContentPage]:
    """Content pages that exist for the configured languages."""
    names = only or list(CONTENT_PAGES)
    pages: list[ContentPage] = []
    for name in names:
        for lang in config.site.languages:
            path = content_dir / f"{name}.{lang}.md"
            if not path.exists():
                continue
            text = path.read_text(encoding="utf-8")
            title, html, todos = render_markdown(text, config, lang)
            slug = CONTENT_PAGES.get(name, {}).get(lang, name)
            pages.append(ContentPage(name, lang, slug, title or name, html, todos))
    return pages


def content_todos(config: Config, content_dir: Path = CONTENT_DIR) -> list[tuple[str, str]]:
    """``[TODO: ...]`` markers left in the rendered content pages: (file name, marker)."""
    names = [*CONTENT_PAGES, "feedback"]
    return [
        (f"{page.name}.{page.lang}.md", todo)
        for page in load_content(config, content_dir, only=names)
        for todo in page.todos
    ]


def custom_domain(base_url: str) -> str | None:
    """Host for ``CNAME``, or ``None`` for ``*.github.io`` addresses."""
    host = base_url.split("://", 1)[-1].split("/", 1)[0].lower()
    if not host or host.endswith(".github.io") or "{" in host:
        return None
    return host


def render_content(env: Environment, site: Site, page: ContentPage) -> str:
    ctx = base_context(site, page.lang, depth=2)
    if page.todos:
        site.warnings.append(
            f"{page.name}.{page.lang}.md still has {len(page.todos)} [TODO] marker(s)"
        )
    alternates = {
        lang: CONTENT_PAGES.get(page.name, {}).get(lang, page.name)
        for lang in site.config.site.languages
    }
    ctx.update(
        title=page.title,
        description=ctx["coverage"],
        canonical=f"{page.lang}/{page.path}/",
        alternates={lang: f"{lang}/{path}/" for lang, path in alternates.items()},
        content=page.html,
        noindex=page.name in NOINDEX_PAGES,
    )
    return env.get_template("page.html").render(**ctx)


FEEDBACK_KINDS = ("general", "missing", "error", "idea")


def render_feedback(env: Environment, site: Site, lang: str, intro: ContentPage | None) -> str:
    ctx = base_context(site, lang, depth=2)
    t: Texts = ctx["t"]
    ctx.update(
        title=intro.title if intro else t("nav_feedback"),
        description=ctx["coverage"],
        canonical=f"{lang}/{FEEDBACK_PATH}/",
        alternates={other: f"{other}/{FEEDBACK_PATH}/" for other in site.config.site.languages},
        intro=intro.html if intro else "",
        endpoint=site.config.site.feedback_form_endpoint,
        kinds=FEEDBACK_KINDS,
        repo_url=content_context(site.config)["repo_url"],
        noindex=True,
    )
    return env.get_template("feedback.html").render(**ctx)


# --- recent changes -------------------------------------------------------------------------

CHANGES_PATH = {"de": "neu", "en": "new"}
"""Path of the "recent changes" page per language (linked from the footer, noindex)."""
CHANGES_SHOWN = 25
"""Events listed per kind and run; the rest is counted ("and 12 more")."""


@dataclass
class ChangeItem:
    title: str
    when: str
    href: str | None
    """Link to the event on its next shown day, if it is shown."""


@dataclass
class ChangeGroup:
    heading: str
    summary: str
    lists: list[tuple[str, list[ChangeItem], int]]
    """(label, items, number not listed) per kind: new, cancelled, moved."""


def render_changes(env: Environment, site: Site, lang: str) -> str:
    """The "recent changes" page: per events run the new, cancelled and moved events
    (:func:`runlog.recent_changes`); no internals such as sources, costs or dropped items."""
    ctx = base_context(site, lang, depth=2)
    t: Texts = ctx["t"]
    tz = ZoneInfo(site.config.site.timezone)
    shown = {e.id: e for e in site.events}
    stored = {e.id: e for e in site.stored}

    def item(event: RunEvent) -> ChangeItem:
        target = shown.get(event.id)
        if target is None and event.id in stored:  # a postponed event: link its new date
            target = shown.get(stored[event.id].postponed_to or "")
        day = next((d for d in site.days if target and active_on(target, d)), None)
        href = f"{ctx['root']}{page_path(lang, day)}#{target.id}" if target and day else None
        when = f"{t['weekdays_short'][event.date.weekday()]} {format_date(t, event.date, 'short')}"
        return ChangeItem(event.title.de if lang == "de" else event.title.en, when, href)

    def listed(label: str, events: list[RunEvent]) -> tuple[str, list[ChangeItem], int]:
        ordered = sorted(events, key=lambda e: (e.date, e.title.de))
        items = [item(e) for e in ordered[:CHANGES_SHOWN]]
        return label, items, max(0, len(ordered) - CHANGES_SHOWN)

    groups = []
    runs = site.runs or RunsFile(updated_at=site.generated_at)
    for day, run, added in runlog.recent_changes(runs, site.stored, tz):
        cancelled = run.cancelled if run else []
        moved = run.postponed if run else []
        parts = [
            t(key, count=len(events))
            for key, events in (
                ("changes_new", added),
                ("changes_cancelled", cancelled),
                ("changes_moved", moved),
            )
            if events
        ]
        groups.append(
            ChangeGroup(
                heading=format_date(t, day),
                summary=" · ".join(parts) or t("changes_none"),
                lists=[
                    listed(t("changes_label_new"), added),
                    listed(t("changes_label_cancelled"), cancelled),
                    listed(t("changes_label_moved"), moved),
                ],
            )
        )
    for group in groups:  # show a kind's label only if the run has more than one kind
        group.lists = [entry for entry in group.lists if entry[1]]
    path = CHANGES_PATH.get(lang, CHANGES_PATH["en"])
    ctx.update(
        title=t("nav_changes"),
        description=t("changes_intro"),
        canonical=f"{lang}/{path}/",
        alternates={
            other: f"{other}/{CHANGES_PATH.get(other, CHANGES_PATH['en'])}/"
            for other in site.config.site.languages
        },
        groups=groups,
        noindex=True,
    )
    return env.get_template("changes.html").render(**ctx)


def run(
    config: Config,
    *,
    dry_run: bool = False,
    limit_places: int | None = None,
    config_path: Path = DEFAULT_CONFIG_PATH,
) -> Site:
    """CLI entry point for ``--job build``."""
    text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    guard(config, text, config_path)
    target = SITE_DIR if not dry_run else Path(os.environ.get("TMPDIR", "/tmp")) / "letsgau-site"
    site = build(config, site_dir=target)
    pages = len(config.site.languages) * (len(site.days) + 1)
    print(
        f"build: {pages} day pages, {len(site.events)} events, today {site.today} "
        f"({config.site.timezone}) -> {target}" + ("; dry run" if dry_run else "")
    )
    return site
