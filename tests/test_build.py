"""Tests for the site build (Phase 4): pages, day logic, guards, no-JS content."""

from __future__ import annotations

import re
import shutil
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from letsgau import build, feeds
from letsgau.build import (
    BuildError,
    active_on,
    day_view,
    hours_today,
    is_timed,
    sort_key,
    time_on,
    weekdays_in,
)
from letsgau.cli import main
from letsgau.config import load_config
from letsgau.models import Event, EventKind, EventsFile, EventStatus, Venue

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "instance" / "config.yaml"
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "site" / "events.json"
NOW = datetime(2026, 11, 13, 20, 0, tzinfo=UTC)  # 21:00 in Berlin, Friday
SATURDAY = date(2026, 11, 14)


@pytest.fixture(scope="module")
def events() -> list[Event]:
    """The fixture events the site shows (postponed ones are hidden)."""
    stored = EventsFile.model_validate_json(FIXTURE.read_text(encoding="utf-8")).events
    return [e for e in stored if e.status is not EventStatus.POSTPONED]


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("build")
    (root / "data").mkdir()
    shutil.copy(FIXTURE, root / "data" / "events.json")
    build.build(load_config(CONFIG_PATH), data_dir=root / "data", site_dir=root / "site", now=NOW)
    return root / "site"


def page(site: Path, rel: str) -> str:
    return (site / rel / "index.html").read_text(encoding="utf-8")


def ev(**schedule: object) -> Event:
    return Event.model_validate(
        {
            "id": "2026-11-14-x",
            "title": {"de": "X", "en": "X"},
            "description": {"de": "d", "en": "d"},
            "venue": {"place": "Schongau"},
            "schedule": {"start_date": "2026-11-14", **schedule},
            "primary_tag": "concert",
            "tags": ["concert"],
            "sources": [
                {
                    "url": "https://x.example",
                    "primary": True,
                    "first_seen": "2026-11-09",
                    "last_seen": "2026-11-09",
                }
            ],
            "first_seen": "2026-11-09",
            "last_verified": "2026-11-09",
        }
    )


# --- day logic --------------------------------------------------------------------------


def test_weekday_specs() -> None:
    assert weekdays_in("mon-fri") == {0, 1, 2, 3, 4}
    assert weekdays_in("sat,sun") == {5, 6}
    assert weekdays_in("fri-mon") == {4, 5, 6, 0}
    assert weekdays_in("wed") == {2}


def test_active_on_respects_ranges_and_single_dates() -> None:
    market = ev(end_date="2026-11-20")
    assert active_on(market, date(2026, 11, 17)) and not active_on(market, date(2026, 11, 21))
    weekends = ev(end_date="2026-11-22", dates=["2026-11-14", "2026-11-15", "2026-11-22"])
    assert active_on(weekends, date(2026, 11, 15))
    assert not active_on(weekends, date(2026, 11, 18))


def test_untimed_first_then_by_start_time_and_opening_hours() -> None:
    assert is_timed(ev(start_time="09:30"))
    assert not is_timed(ev())  # no time known
    assert not is_timed(ev(start_time="10:00", end_date="2026-11-15"))  # multi-day
    evening, morning = ev(start_time="20:00"), ev(start_time="09:30")
    no_time, multi_day = ev(), ev(start_time="10:00", end_date="2026-11-15")
    order = sorted([evening, multi_day, morning, no_time], key=sort_key)
    assert order[:2] in ([no_time, multi_day], [multi_day, no_time])
    assert order[2:] == [morning, evening]
    hours = ev(
        end_date="2026-11-30",
        opening_hours=[
            {"days": "mon-fri", "from": "16:00", "to": "20:00"},
            {"days": "sat,sun", "from": "11:00", "to": "21:00"},
        ],
    )
    assert hours_today(hours, SATURDAY) == "11:00–21:00"
    assert hours_today(hours, date(2026, 11, 16)) == "16:00–20:00"
    assert hours_today(ev(), SATURDAY) is None


def test_screening_times_per_weekday() -> None:
    # a film shown on single days with a different start time per weekday
    film = ev(
        end_date="2026-11-17",
        dates=["2026-11-14", "2026-11-15", "2026-11-17"],
        opening_hours=[
            {"days": "sat", "from": "17:30", "to": "17:30"},
            {"days": "sun,tue", "from": "20:00", "to": "20:00"},
        ],
    )
    assert time_on(film, SATURDAY) == "17:30"
    assert time_on(film, date(2026, 11, 17)) == "20:00"
    assert hours_today(film, SATURDAY) == "17:30"  # a start time, not "17:30–17:30"
    # same time every listed day, no opening hours
    assert (
        time_on(
            ev(end_date="2026-11-21", dates=["2026-11-14", "2026-11-21"], start_time="19:00"),
            SATURDAY,
        )
        == "19:00"
    )
    # opening hours: opening time, closing time below; a festival's first-day time is none
    market = ev(
        end_date="2026-11-30", opening_hours=[{"days": "sat", "from": "11:00", "to": "21:00"}]
    )
    assert time_on(market, SATURDAY) == "11:00" and build.end_on(market, SATURDAY) == "21:00"
    assert build.end_on(film, SATURDAY) is None
    assert time_on(ev(start_time="10:00", end_date="2026-11-15"), SATURDAY) is None
    assert time_on(ev(start_time="10:00", all_day=True), SATURDAY) is None
    # sorted among the timed events of the day, and shown with its last day
    morning, evening = ev(start_time="09:30"), ev(start_time="20:00")
    view = day_view([evening, film, morning], SATURDAY)
    assert [r.time for r in view.rows] == ["09:30", "17:30", "20:00"]


def test_times_per_date_win_over_the_weekday() -> None:
    film = ev(
        end_date="2026-11-21",
        dates=["2026-11-14", "2026-11-21"],
        opening_hours=[
            {"days": "sat", "from": "20:00", "to": "20:00"},
            {"days": "2026-11-21,2026-11-28", "from": "17:30", "to": "17:30"},
        ],
    )
    assert time_on(film, SATURDAY) == "20:00"
    assert time_on(film, date(2026, 11, 21)) == "17:30"


def test_day_view_nests_program_items(events: list[Event]) -> None:
    view = day_view(events, SATURDAY)
    assert view.count == 102
    parent = next(r for r in view.rows if r.children)
    assert parent.event.title.de == "Basteln für Kinder #1"
    assert [c.title.de for c in parent.children] == [
        "Programmpunkt 0",
        "Programmpunkt 1",
        "Programmpunkt 2",
    ]
    copies = [r for r in view.rows if r.standalone_copy_of]
    assert len(copies) == 3 and copies[0].standalone_copy_of is parent.event
    # untimed: events without a time; multi-day events with opening hours show the opening time
    assert len([r for r in view.rows if not r.timed]) == 7


# --- pages (acceptance #14, #16, #17) ----------------------------------------------------


def test_pages_for_21_days_in_both_languages(site: Path) -> None:
    for lang in ("de", "en"):
        days = sorted(p.name for p in (site / lang).iterdir() if p.is_dir() and p.name[0] == "2")
        assert len(days) == 21
        assert days[0] == "2026-11-13" and days[-1] == "2026-12-03"
        assert (site / lang / "index.html").exists()
    assert (site / "index.html").exists()
    assert (site / "assets" / "style.css").exists() and (site / "assets" / "app.js").exists()
    assert (site / ".nojekyll").exists()


def test_day_page_has_header_elements(site: Path) -> None:
    html = page(site, "de/2026-11-14")
    assert "Events in Schongau, Altenstadt, Peiting und Hohenfurch" in html
    assert '<a href="../../de/2026-11-13/">Heute</a>' in html
    assert 'aria-current="page">Morgen</a>' in html  # Saturday is tomorrow
    assert "Wochenende" not in html  # no weekend button
    assert 'class="dates-nav prev js-only" aria-label="Frühere Tage"' in html
    assert 'class="dates-nav next js-only" aria-label="Spätere Tage"' in html
    assert len(re.findall(r'class="d( we)?"', html)) == 21  # date bar
    assert re.search(r'<span class="dn">14</span><span class="n">102</span>', html)
    assert 'class="chip t-concert" data-tag="concert"' in html
    assert 'data-group="place"' in html
    assert 'data-group="none" aria-pressed="true">Keine</button>' in html
    # categories and grouping sit in the filter panel, opened by the button in the date bar
    assert 'id="filter-btn" aria-haspopup="dialog" aria-controls="fpanel"' in html
    assert '<div id="fpanel" class="fpanel" hidden>' in html
    assert html.index('id="filter-btn"') < html.index("</header>") < html.index('id="fpanel"')
    assert '<button type="button" class="fp-show" data-close>Anzeigen</button>' in html
    # grouping comes first in the panel; no event count (it would only hold for this day)
    panel = html[html.index('id="fpanel"') :]
    assert panel.index('data-group="none"') < panel.index('data-tag="concert"')
    assert '<div id="active" class="active-filters" hidden></div>' in html
    assert "cats-toggle" not in html and "cats-closed" not in html
    assert "<h2>Vormittag</h2>" not in html and "Ganztägig" not in html
    assert 'rel="prev" href="../../de/2026-11-13/"' in html
    assert 'rel="next" href="../../de/2026-11-15/"' in html


def test_day_list_is_one_list_sorted_by_start_time(site: Path) -> None:
    html = page(site, "de/2026-11-14")
    times = re.findall(r'<details class="ev [^"]*" id="[^"]+"[^>]* data-time="([^"]*)"', html)
    assert times, "no event rows found"
    untimed = [t for t in times if not t]
    assert times[: len(untimed)] == untimed  # untimed (all-day, multi-day, no time) first
    timed = times[len(untimed) :]
    assert timed == sorted(timed) and timed
    assert html.count('<section class="sec">') == 1


def test_every_event_is_in_the_html_without_js(site: Path, events: list[Event]) -> None:
    html = page(site, "de/2026-11-14")
    for event in events:
        assert event.title.de in html
        assert f'id="{event.id}"' in html
    english = page(site, "en/2026-11-14")
    assert "Konzert der Stadtkapelle #51 (EN)" in english
    assert 'data-group="none" aria-pressed="true">None</button>' in english


def test_status_and_program_display(site: Path) -> None:
    html = page(site, "de/2026-11-14")
    assert (
        'class="ev st-cancelled' in html and '<span class="badge cancelled">Abgesagt</span>' in html
    )
    # postponed events are hidden completely; the event at its new date is shown
    assert "badge postponed" not in html and "Neuer Termin" not in html
    assert 'id="2026-11-14-ev7"' not in html
    assert "unconfirmed" not in html
    assert '<span class="prog">heute 3 Programmpunkte</span>' in html
    assert "im Rahmen von Basteln für Kinder #1" in html
    assert "noch bis 19.11. · Heute geöffnet 11:00–21:00" in html
    assert "+1 weitere Quellen" in html


def test_metadata_and_links(site: Path) -> None:
    html = page(site, "de/2026-11-14")
    title = "<title>Let&#39;s Gau - Samstag, 14. November 2026 - Events rund um Schongau</title>"
    assert title in html
    about = page(site, "en/about")
    assert re.search(r"<title>Let&#39;s Gau - [^<]+ - Events around Schongau</title>", about)
    assert "&#34;title&#34;:&#34;Let&#39;s Gau - Suche: {q} - Events rund um Schongau" in html
    assert (
        '<meta property="og:title" content="Samstag, 14. November 2026 · Eventkalender für '
        'Schongau">' in html
    )
    assert '<link rel="canonical" href="https://letsgau.de/de/2026-11-14/">' in html
    assert '<link rel="alternate" hreflang="en" href="https://letsgau.de/en/2026-11-14/">' in html
    assert '<a href="../../en/2026-11-14/" hreflang="en"' in html
    index = page(site, "de")
    assert (
        'data-index="1"' in index
        and '<link rel="canonical" href="https://letsgau.de/de/">' in index
    )
    assert '<link rel="alternate" hreflang="en" href="https://letsgau.de/en/">' in index
    assert '<meta property="og:url" content="https://letsgau.de/de/">' in index
    assert 'href="../assets/style.css"' in index
    # no date in the title and the share preview of the start page
    assert "<title>Let&#39;s Gau - Events rund um Schongau</title>" in index
    # the share preview of the start page matches the printed card
    assert '<meta property="og:title" content="Eventkalender für Schongau">' in index
    assert (
        '<meta property="og:description" content="Konzerte, Märkte, Sport und Kultur in Schongau '
        'und Umgebung. Ohne App, ohne Anmeldung, ohne Werbung.">' in index
    )
    assert '<meta property="og:url" content="https://letsgau.de/de/">' in index
    root = (site / "index.html").read_text(encoding="utf-8")
    assert '<meta property="og:title" content="Eventkalender für Schongau">' in root
    assert "2026" not in index.split("</title>")[0] and "November" not in index.split("<body")[0]
    assert "Zuletzt aktualisiert: <time" in html and "13.11. 21:00" in html


def test_missing_pages_redirect_to_the_start_page(site: Path) -> None:
    """GitHub Pages serves 404.html for a passed day page; it forwards to the start page."""
    html = (site / "404.html").read_text(encoding="utf-8")
    assert '<meta name="robots" content="noindex">' in html
    assert '<meta http-equiv="refresh" content="0; url=/de/">' in html
    assert 'var base = "", langs = ["de", "en"]' in html
    assert 'location.replace(base + "/" + lang + "/")' in html


def test_assets_are_small_and_local(site: Path) -> None:
    js = (site / "assets" / "app.js").stat().st_size
    assert js < 14_000  # raised from 10 KB (search, folding, date bar) and 12 KB (filter panel)
    html = page(site, "de/2026-11-14")
    assert "https://fonts" not in html and "cdn" not in html.lower()


def test_empty_data_builds_pages_with_notice(tmp_path: Path) -> None:
    build.build(
        load_config(CONFIG_PATH), data_dir=tmp_path / "none", site_dir=tmp_path / "site", now=NOW
    )
    assert "Für diesen Tag sind noch keine Events bekannt." in page(tmp_path / "site", "de")


# --- guards -------------------------------------------------------------------------------


def test_guard_rejects_placeholders_and_foreign_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_config(CONFIG_PATH)
    with pytest.raises(BuildError, match="placeholders"):
        build.guard(config, 'name: "{{SITE_NAME}}"')
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "someone-else")
    with pytest.raises(BuildError, match="someone-else"):
        build.guard(config, "")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "MAT-LOS")
    build.guard(config, "")  # case-insensitive match passes


def test_cli_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_REPOSITORY_OWNER", raising=False)
    (tmp_path / "data").mkdir()
    shutil.copy(FIXTURE, tmp_path / "data" / "events.json")
    assert main(["--config", str(CONFIG_PATH), "run", "--job", "build"]) == 0
    assert "build: 44 day pages" in capsys.readouterr().out
    assert (tmp_path / "site" / "de" / "index.html").exists()
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "someone-else")
    assert main(["--config", str(CONFIG_PATH), "run", "--job", "build"]) == 1
    assert "someone-else" in capsys.readouterr().err


def test_search_index_covers_all_displayed_days_sorted(site: Path, events: list[Event]) -> None:
    import json

    index = json.loads((site / "data" / "search.de.json").read_text(encoding="utf-8"))["events"]
    days = [e["d"] for e in index]
    assert days == sorted(days)  # ascending by date
    assert len(set(days)) > 1  # not only one day
    assert len({(e["n"], e["d"]) for e in index}) == len(index)
    shown = {e.id for e in events if any(active_on(e, d) for d in build_days())}
    assert len(index) == len(shown)  # every displayed event once, multi-day ones too
    first_day = [e for e in index if e["d"] == days[0]]
    timed = [e["u"] for e in first_day if re.fullmatch(r"\d\d:\d\d", e["u"])]
    assert timed == sorted(timed)
    assert all(e["s"] == build.fold(e["s"]) for e in index)
    assert build.fold("Füssen Straße") == "fussen strasse"
    by_tag = [e for e in index if "concert" in e["g"]]
    assert by_tag and all("konzert" in e["s"] and "concert" in e["s"] for e in by_tag)
    assert any("konzert" not in e["n"].lower() for e in by_tag)  # found by category alone
    status = {e.id: e.status.value for e in events}
    by_anchor = {e["h"]: e for e in index if e["h"]}
    for event_id, value in status.items():
        if event_id in by_anchor:
            assert by_anchor[event_id].get("x") == (None if value == "scheduled" else value)
    assert any(e.get("x") == "cancelled" for e in index)
    # details for the expanded hit (#67): description, venue line, primary source
    by_id = {e.id: e for e in events}
    for event_id, entry in by_anchor.items():
        event = by_id[event_id]
        assert entry["t"] == event.description.de
        assert entry["l"] == next(s.url for s in event.sources if s.primary)
        assert entry["v"] == build.venue_line(event)
        assert (entry["o"], entry["p"]) == build.place_parts(event)
    html = page(site, "de/2026-11-14")
    assert "&#34;day&#34;:&#34;Zum Tag&#34;" in html
    assert 'id="results"' in html and "assets/search.js" in html
    assert (site / "assets" / "search.js").stat().st_size < 5_500


def test_row_shows_where_in_the_place(site: Path, events: list[Event]) -> None:
    html = page(site, "de/2026-11-14")
    assert (
        '<span class="place"><span class="spot">Marienplatz</span>'
        '<span class="town">Schongau</span></span>' in html
    )
    venue = Venue(name="Eissporthalle Peiting", place="Peiting")
    event = events[0]
    assert build.place_parts(event.model_copy(update={"venue": venue})) == (
        "Eissporthalle Peiting",
        "",
    )
    venue = Venue(name=None, place="Peiting", address="Hauptplatz 4")
    assert build.place_parts(event.model_copy(update={"venue": venue})) == ("", "Peiting")
    assert build.venue_line(event.model_copy(update={"venue": venue})) == "Hauptplatz 4"
    venue = Venue(name="Löwenhof", place="Schongau")
    assert build.venue_line(event.model_copy(update={"venue": venue})) == ""


def test_search_hit_says_that_it_lasts_beyond_its_day() -> None:
    """#119: a multi-day hit is listed on its first day only, so it says it goes on."""
    daily = ev(start_time="10:00", end_date="2026-11-20")
    daily.id = "daily"
    series = ev(
        start_time="20:00", end_date="2026-11-28", dates=["2026-11-14", "2026-11-21", "2026-11-28"]
    )
    series.id = "series"
    last = ev(start_date="2026-11-12", end_date="2026-11-14")
    last.id = "last"
    single = ev(start_time="19:00")
    single.id = "single"
    days = [SATURDAY.fromordinal(SATURDAY.toordinal() + i) for i in range(21)]
    site = build.Site(
        config=load_config(CONFIG_PATH),
        events=[daily, series, last, single],
        places=None,
        today=SATURDAY,
        days=days,
        generated_at=NOW,
    )
    hits = {e["h"]: e for e in build.search_index(site, "de")["events"]}
    assert hits["daily"]["u"] == ""  # the time column shows only times
    assert hits["daily"]["r"] == "bis 20.11." and "c" not in hits["daily"]
    assert hits["last"]["r"] == "letzter Tag"
    assert hits["series"]["c"] == "+2 Termine"
    assert hits["series"]["m"] == "Weitere Termine: Sa 21.11. 20:00, Sa 28.11. 20:00"
    assert not {"r", "c", "m"} & hits["single"].keys()
    en = {e["h"]: e for e in build.search_index(site, "en")["events"]}
    assert en["series"]["c"] == "+2 dates"


def build_days() -> list[date]:
    start = NOW.date()
    return [date.fromordinal(start.toordinal() + i) for i in range(21)]


def test_time_column_shows_only_times_and_the_end_date_is_a_badge(site: Path) -> None:
    html = page(site, "de/2026-11-14")
    columns = re.findall(r'<span class="time[^"]*">(.*?)</span>', html)
    assert columns and not any("bis" in c for c in columns)
    assert re.search(r'<span class="span">bis \d+\.\d+\.</span>', html)


def test_end_time_below_the_start_time() -> None:
    assert build.end_on(ev(start_time="20:00", end_time="22:00"), SATURDAY) == "22:00"
    assert build.end_on(ev(start_time="20:00"), SATURDAY) is None
    assert build.end_on(ev(end_time="22:00"), SATURDAY) is None  # no start time


@pytest.mark.parametrize("end_time", ["04:00", "06:00"])
def test_night_until_six_belongs_to_the_evening_before(end_time: str) -> None:
    party = ev(start_time="21:00", end_time=end_time, end_date="2026-11-15")
    sunday = date(2026, 11, 15)
    assert active_on(party, SATURDAY) and not active_on(party, sunday)
    assert is_timed(party) and not build.runs_daily(party)
    assert (time_on(party, SATURDAY), build.end_on(party, SATURDAY)) == ("21:00", end_time)


def test_night_rule_leaves_real_days_alone() -> None:
    sunday = date(2026, 11, 15)
    assert active_on(ev(start_time="21:00", end_time="06:01", end_date="2026-11-15"), sunday)
    assert active_on(ev(start_time="21:00", end_date="2026-11-15"), sunday)  # end unknown
    two_nights = ev(
        start_time="21:00",
        end_time="04:00",
        end_date="2026-11-15",
        dates=["2026-11-14", "2026-11-15"],
    )
    assert active_on(two_nights, sunday)
    weekend = ev(start_time="18:00", end_time="03:00", end_date="2026-11-16")
    assert active_on(weekend, sunday) and not active_on(weekend, date(2026, 11, 16))


@pytest.mark.parametrize("end_date", [None, "2026-11-15"])
def test_feeds_end_a_night_event_on_the_next_day(end_date: str | None) -> None:
    party = ev(start_time="21:00", end_time="04:00", end_date=end_date)
    config = load_config(CONFIG_PATH)
    site = build.Site(
        config=config,
        events=[party],
        places=None,
        today=SATURDAY,
        days=[SATURDAY],
        generated_at=NOW,
    )
    text = feeds.ics(site, "de")
    assert "DTSTART:20261114T200000Z" in text and "DTEND:20261115T030000Z" in text
    data = feeds.event_ld(party, "de", "https://x.example/", ZoneInfo(config.site.timezone))
    assert data["endDate"] == "2026-11-15T04:00:00+01:00"


def test_join_names() -> None:
    t = build.Texts(build.load_i18n("de"))
    assert build.join_names(t, ["Schongau"]) == "Schongau"
    assert build.join_names(t, ["Schongau", "Altenstadt"]) == "Schongau und Altenstadt"
    assert build.join_names(t, ["A", "B", "C"]) == "A, B und C"


def test_end_date_only_for_events_that_run_every_day() -> None:
    market = ev(end_date="2026-11-20")  # continuous range: every day
    exhibition = ev(end_date="2026-11-16", dates=["2026-11-14", "2026-11-15", "2026-11-16"])
    weekly = ev(
        end_date="2026-12-05", dates=["2026-11-14", "2026-11-21", "2026-11-28", "2026-12-05"]
    )
    single = ev(start_time="20:00")
    assert build.runs_daily(market) and build.runs_daily(exhibition)
    assert not build.runs_daily(weekly) and not build.runs_daily(single)
    assert build.next_dates(market, SATURDAY) == [] and build.next_dates(single, SATURDAY) == []
    assert [d.isoformat() for d in build.next_dates(weekly, SATURDAY)] == [
        "2026-11-21",
        "2026-11-28",
        "2026-12-05",
    ]


def test_series_show_their_next_dates_instead_of_an_end(tmp_path: Path) -> None:
    from letsgau.build import Texts, load_i18n

    t = Texts(load_i18n("de"))
    films = ev(
        end_date="2026-11-20",
        dates=["2026-11-14", "2026-11-15", "2026-11-18", "2026-11-20"],
        opening_hours=[
            {"days": "2026-11-14,2026-11-15", "from": "17:30", "to": "17:30"},
            {"days": "2026-11-18,2026-11-20", "from": "20:00", "to": "20:00"},
        ],
    )
    assert build.more_dates(t, films, SATURDAY) == (
        "Weitere Termine: So 15.11. 17:30, Mi 18.11. 20:00, Fr 20.11. 20:00"
    )
    assert build.more_dates(t, films, date(2026, 11, 20)) == ""  # the last date
    assert build.more_dates(Texts(load_i18n("en")), films, SATURDAY).startswith(
        "More dates: Sun 15/11 17:30"
    )


def test_routine_entries_and_courses_are_listed_with_the_other_events() -> None:
    concert = ev(start_time="20:00").model_copy(update={"id": "2026-11-14-concert"})
    group = ev(start_time="14:00").model_copy(
        update={"id": "2026-11-14-group", "kind": EventKind.ROUTINE}
    )
    course = ev(start_time="10:00").model_copy(
        update={"id": "2026-11-14-course", "kind": EventKind.COURSE}
    )
    view = day_view([concert, group, course], SATURDAY)
    assert [r.event.id for r in view.rows] == [
        "2026-11-14-course",
        "2026-11-14-group",
        "2026-11-14-concert",
    ]
    assert view.count == 3


def test_footer_shows_the_last_run_of_each_job(tmp_path: Path) -> None:
    from letsgau.models import State

    data = tmp_path / "data"
    data.mkdir()
    events = EventsFile(updated_at=NOW, events=[ev()])
    (data / "events.json").write_text(events.model_dump_json(), encoding="utf-8")
    state = State(
        last_run={
            "events": datetime(2026, 11, 13, 5, 10, tzinfo=UTC),
            "discovery": datetime(2026, 11, 9, 5, 0, tzinfo=UTC),
        },
        last_failed={"events": datetime(2026, 11, 14, 5, 12, tzinfo=UTC)},
    )
    (data / "state.json").write_text(state.model_dump_json(), encoding="utf-8")
    build.build(load_config(CONFIG_PATH), data_dir=data, site_dir=tmp_path / "site", now=NOW)
    html = page(tmp_path / "site", "de/2026-11-14")
    runs = re.search(r'<p class="runs">(.*?)</p>', html)
    assert runs is not None
    assert runs.group(1) == (
        '<span class="run failed" title="Fehler beim letzten Lauf; zuletzt erfolgreich: '
        '13.11. 06:10">Termine 14.11. 06:12 <span role="img" aria-label="Fehler beim letzten '
        'Lauf; zuletzt erfolgreich: 13.11. 06:10">⚠</span></span> · '
        '<span class="run" title="OK">Quellensuche 9.11. 06:00 <span role="img" '
        'aria-label="OK">✓</span></span>'
    )


def test_day_description_says_one_event_in_the_singular(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    events = EventsFile(updated_at=NOW, events=[ev()])
    (data / "events.json").write_text(events.model_dump_json(), encoding="utf-8")
    build.build(load_config(CONFIG_PATH), data_dir=data, site_dir=tmp_path / "site", now=NOW)
    html = page(tmp_path / "site", "de/2026-11-14")
    assert '<meta name="description" content="1 Event. Konzerte' in html
    assert "1 event. Concerts" in page(tmp_path / "site", "en/2026-11-14")


def test_changes_page_without_run_log_lists_first_seen_days(site: Path) -> None:
    html = page(site, "de/neu")
    assert '<meta name="robots" content="noindex">' in html
    assert "<h1>Letzte Änderungen</h1>" in html
    assert "Montag, 9. November 2026" in html  # first_seen of the fixture events
    assert "100 neu" in html  # main events only; programme items are not listed
    assert "und 75 weitere" in html  # 25 listed, the rest counted
    assert 'href="../../en/new/"' in html or "en/new/" in html
    # the footer of every page links the page
    assert 'href="../../de/neu/">Letzte Änderungen</a>' in page(site, "de/2026-11-14")
    assert "<h1>Recent changes</h1>" in page(site, "en/new")


def test_changes_page_shows_logged_runs_with_links(tmp_path: Path) -> None:
    from letsgau import runlog
    from letsgau.models import RunEvent, RunLogEntry, RunsFile

    stored = EventsFile.model_validate_json(FIXTURE.read_text(encoding="utf-8")).events
    by_id = {e.id: e for e in stored}

    def ref(key: str) -> RunEvent:
        return runlog._event(by_id[key])

    run = RunLogEntry(
        job="events",
        started=datetime(2026, 11, 12, 1, 0, tzinfo=UTC),
        ok=True,
        added=[ref("2026-11-14-ev5")],
        cancelled=[ref("2026-11-14-ev5")],
        postponed=[ref("2026-11-14-ev7")],
    )
    data = tmp_path / "data"
    data.mkdir()
    shutil.copy(FIXTURE, data / "events.json")
    (data / "runs.json").write_text(
        RunsFile(updated_at=NOW, runs=[run]).model_dump_json(), encoding="utf-8"
    )
    build.build(load_config(CONFIG_PATH), data_dir=data, site_dir=tmp_path / "site", now=NOW)
    html = page(tmp_path / "site", "de/neu")
    assert "Donnerstag, 12. November 2026" in html
    assert "1 neu · 1 abgesagt · 1 verschoben" in html
    assert 'href="../../de/2026-11-14/#2026-11-14-ev5"' in html
    # the postponed event's new date is not stored in the fixture: listed without a link
    moved = by_id["2026-11-14-ev7"].title.de
    assert f"<li>{moved} <span" in html

    # with the new date stored, the moved event links to it
    stored = [
        e.model_copy(update={"postponed_to": "2026-11-14-ev70"}) if e.id == "2026-11-14-ev7" else e
        for e in stored
    ]
    (data / "events.json").write_text(
        EventsFile(updated_at=NOW, events=stored).model_dump_json(by_alias=True), encoding="utf-8"
    )
    build.build(load_config(CONFIG_PATH), data_dir=data, site_dir=tmp_path / "site", now=NOW)
    html = page(tmp_path / "site", "de/neu")
    assert f'href="../../de/2026-11-14/#2026-11-14-ev70">{moved}</a>' in html
    # older days come from first_seen, after the logged run
    assert html.index("12. November") < html.index("9. November")
